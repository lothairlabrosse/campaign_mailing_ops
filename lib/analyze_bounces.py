"""Analyse des rebonds BillionMail et purge des lots de warm-up.

ENTREE : export JSON de  GET /overview/failed  (ou CSV avec une colonne
recipient/email + dsn/description). Sur le serveur BillionMail :

    curl -s "https://mail.tondomaine.tld/api/overview/failed\
?start_time=1700000000&end_time=1700086400" -H "Authorization: <token>" \
> bounce.json

USAGE :
    python analyze_bounces.py --bounces bounce.json
    python analyze_bounces.py --bounces bounce.json --dead-out bounce_dead.csv
    python analyze_bounces.py --bounces bounce.json --purge

SORTIE : taux de rebond global / par fournisseur / par domaine, split
hard / soft / policy vs unclassified. Deux taux globaux sont imprimes :
le brut (tous verdicts, gonfle par les refus d'IP) et le **HARD seul**, le
seul qui autorise a conclure ; un tableau par lot (`--sent`) donne ce hard
lot par lot, car un lot propre peut etre noye par un lot precedent. Un
`hard` = boite inexistante
(`5.1.x user unknown`, `5.5.0 mailbox unavailable`, `5.0.0 mailbox
disabled/not found`) : la seule preuve qui autorise une purge. Un `5.7.x`
est un refus de POLITIQUE (reputation de notre IP, filtre antispam) : il ne
prouve rien sur la boite et n'est jamais purge, pas plus qu'un 5xx inconnu.
Avec --dead-out : les seules boites mortes sont ecrites au format de
rcpt_dead.csv (lu par generate_warmup.py et prune_dead.py). Avec --purge :
les adresses en hard bounce sont retirees des day_XX.csv pas encore envoyes
(reecriture au format BillionMail) et le manifest est mis a jour. Un dossier
de sauvegarde est cree avant toute reecriture.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import shutil
import time
from collections import Counter
from pathlib import Path

DIR = Path(__file__).resolve().parent

HARD_KW = (
    "user unknown",
    "unknown user",
    "does not exist",
    "no such user",
    "no such recipient",
    "mailbox unavailable",
    "mailbox not found",
    "mailbox disabled",
    "mailbox is disabled",
    "invalid recipient",
    "recipient address rejected",
    "address rejected",
    "unknown recipient",
)
# Refus de politique, de réputation ou d'antispam : ils parlent de NOTRE IP
# expéditrice, jamais de la boîte du destinataire. Les purger détruirait des
# adresses valides (cas mesuré : Apple `5.7.1 [HM08] local policy`).
POLICY_KW = (
    "policy",
    "rspamd",
    "spam",
    "blocked",
    "block list",
    "blacklist",
    "reputation",
    "not authorized",
    "not permitted",
    "access denied",
    "spf",
    "dkim",
    "dmarc",
    "hm08",
)
SOFT_KW = (
    "try again",
    "deferred",
    "rate limit",
    "throttl",
    "greylist",
    "temporarily",
    "temporary",
    "quota",
    "mailbox full",
    "timed out",
    "timeout",
    "conversation limit",
    "too many",
)


def load_bounces(path: Path) -> list[dict]:
    """Lit un export JSON (liste ou {data: [...]}) ou un CSV de rebonds."""
    raw = path.read_text(encoding="utf-8-sig").strip()
    if raw[:1] in "[{":
        obj = json.loads(raw)
        if isinstance(obj, dict):
            recs = obj.get("data") or []
            if isinstance(recs, dict):
                recs = recs.get("data") or []
        else:
            recs = obj
    else:
        recs = list(csv.DictReader(io.StringIO(raw)))

    out = []
    for rec in recs:
        email = (
            rec.get("recipient") or rec.get("email") or rec.get("address") or ""
        ).strip()
        if "@" not in email:
            continue
        out.append(
            {
                "email": email,
                "dsn": str(rec.get("dsn") or "").strip(),
                "status": str(rec.get("status") or "").strip(),
                "relay": str(rec.get("relay") or "").strip(),
                "desc": str(
                    rec.get("description") or rec.get("details") or ""
                ).strip(),
            }
        )
    return out


def classify(rec: dict) -> str:
    """hard | soft | policy | unclassified.

    L'ordre est volontaire : un code DSN explicite (RFC 3463) passe avant le
    texte libre d'un serveur, et un refus de politique (`5.7.x`) n'est **jamais**
    une boîte morte — il accuse l'IP expéditrice. Seul `hard` autorise une purge
    définitive ; `soft` revit, `policy` et `unclassified` ne prouvent rien.
    """
    dsn = rec["dsn"].strip()
    desc = rec["desc"].lower()
    status = rec["status"].strip().lower()
    if status and status != "bounced":
        return "other"
    if dsn.startswith("4."):
        return "soft"
    if dsn.startswith("5.7."):
        return "policy"
    if dsn == "5.2.2" or any(kw in desc for kw in ("quota", "mailbox full")):
        return "soft"
    if dsn.startswith("5.1.") or dsn == "5.2.1":
        return "hard"
    if any(kw in desc for kw in POLICY_KW):
        return "policy"
    if any(kw in desc for kw in SOFT_KW):
        return "soft"
    if any(kw in desc for kw in HARD_KW):
        return "hard"
    return "unclassified"


def read_day(path: Path) -> tuple[list[str], list[dict]]:
    with path.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        return list(reader.fieldnames or []), list(reader)


def attrs_of(row: dict) -> dict:
    try:
        return json.loads(row.get("attributes", "").replace('""', '"'))
    except Exception:  # noqa: BLE001
        return {}


def write_day(path: Path, rows: list[dict]) -> None:
    """Reecrit un lot au format BillionMail (UTF-8 sans BOM)."""
    cols = ["email", "active", "attributes"]
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=cols, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({c: row.get(c, "") for c in cols})


def write_dead(path: Path, bounces: list[dict], verdicts: dict[str, str]) -> int:
    """Écrit les seules boîtes mortes (verdict `hard`) au format de rcpt_dead.csv.

    Ce fichier est relu par `generate_warmup.py` (pool) et `prune_dead.py`
    (lots déjà sondés) : les adresses prouvées mortes ne reviennent jamais dans
    un lot. Les verdicts `policy` / `soft` / `unclassified` en sont exclus.
    """
    morts: dict[str, dict] = {}
    for rec in bounces:
        email = rec["email"].strip().lower()
        if verdicts.get(email) == "hard":
            morts.setdefault(email, rec)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["email", "domain", "code", "message"])
        writer.writeheader()
        for email, rec in sorted(morts.items()):
            writer.writerow(
                {
                    "email": email,
                    "domain": email.split("@")[-1],
                    "code": rec["dsn"] or "550",
                    "message": " ".join(rec["desc"].split()),
                }
            )
    return len(morts)


def lot_stats(args: argparse.Namespace, verdicts: dict[str, str]) -> None:
    """Rebond par lot : un taux agrege cache toujours un lot malade.

    Le lot est la seule unite de decision (« on monte, on stagne ou on
    redescend »), et un lot propre peut etre noye par un lot precedent
    mauvais. Seul le `hard` est detaille : `policy` (notre IP) et `soft`
    (quota, greylist) ne disent rien de la liste.
    """
    names = [n.strip() for n in str(args.sent).split(",") if n.strip()]
    print("\n-- Rebond par lot (hard) --")
    for name in names:
        path = args.dir / name
        if not path.exists():
            continue
        emails = [r["email"].strip().lower() for r in read_day(path)[1]]
        kinds = Counter(verdicts[e] for e in emails if e in verdicts)
        hard = kinds.get("hard", 0)
        total = len(emails) or 1
        print(f"  {name:12s} {len(emails):4d} adr | hard {hard:2d} | "
              f"policy {kinds.get('policy', 0):2d} | soft {kinds.get('soft', 0):2d} "
              f"| unclass {kinds.get('unclassified', 0):2d} -> hard {hard / total:.2%}")


def domain_stats(bounces: list[dict], verdicts: dict[str, str]) -> None:
    """Taux de rebond par domaine : revele les cibles structurellement mortes."""
    per_dom: Counter[str] = Counter()
    for rec in bounces:
        per_dom[rec["email"].split("@")[-1].lower()] += 1
    print("\n-- Top domaines en rebond --")
    for dom, n in per_dom.most_common(10):
        kinds = Counter(verdicts[rec["email"].lower()] for rec in bounces
                        if rec["email"].split("@")[-1].lower() == dom)
        print(f"  {dom:28s} {n:3d}  {dict(kinds)}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Analyse / purge des rebonds BillionMail")
    ap.add_argument("--bounces", required=True, type=Path, help="export JSON/CSV")
    ap.add_argument("--sent", default="day_01.csv,day_02.csv",
                    help="lots deja envoyes, separes par des virgules")
    ap.add_argument("--purge", action="store_true", help="retire les hard bounces")
    ap.add_argument("--purge-soft", action="store_true", help="retire aussi les soft")
    ap.add_argument("--dead-out", type=Path, default=None,
                    help="ecrit les boites mortes (hard) dans ce CSV, au format "
                         "rcpt_dead.csv, pour generate_warmup.py / prune_dead.py")
    ap.add_argument("--dir", default=str(DIR), type=Path, help="dossier des lots")
    args = ap.parse_args()

    bounces = load_bounces(args.bounces)
    verdicts = {rec["email"].lower(): classify(rec) for rec in bounces}
    kinds = Counter(verdicts.values())

    print(f"Rebonds lus : {len(bounces)}  ->  {dict(kinds)}")
    for rec in bounces:
        kind = verdicts[rec["email"].lower()]
        print(f"  [{kind:8s}] {rec['email']:42s} "
              f"dsn={rec['dsn']:6s} {rec['desc'][:60]}")

    # Denominateur : les adresses reellement sollicitees.
    sent_rows: list[dict] = []
    for name in str(args.sent).split(","):
        p = args.dir / name.strip()
        if p.exists():
            sent_rows.extend(read_day(p)[1])
    sent_map = {r["email"].strip().lower(): attrs_of(r).get("provider", "?")
                for r in sent_rows}
    bounced = set(verdicts)

    if sent_map:
        # Deux taux, jamais un seul : le brut compte *tous* les verdicts (un
        # refus de politique accuse notre IP, un soft revit) et sert de
        # diagnostic ; le hard est la seule preuve de boite morte, donc le seul
        # chiffre qui autorise a conclure sur la sante du lot.
        hit = sorted(bounced & set(sent_map))
        hard_only = {e for e in hit if verdicts.get(e) == "hard"}
        rate = len(hit) / len(sent_map)
        print(f"\nTaux de rebond brut : {len(hit)}/{len(sent_map)}"
              f" = {rate:.2%}  (hard + soft + policy : indicatif, gonfle par "
              f"les refus d'IP)")
        print(f"Taux de rebond HARD : {len(hard_only)}/{len(sent_map)}"
              f" = {len(hard_only) / len(sent_map):.2%}  <- le seul chiffre qui "
              f"decide (seuil de securite : 2-3 %)")
        per_prov: Counter[str] = Counter(sent_map.values())
        hit_prov: Counter[str] = Counter(sent_map[e] for e in bounced if e in sent_map)
        hard_prov: Counter[str] = Counter(sent_map[e] for e in hard_only)
        print("\n-- Rebond par fournisseur --")
        for prov, total in per_prov.most_common():
            n_hit = hit_prov.get(prov, 0)
            n_hard = hard_prov.get(prov, 0)
            print(f"  {prov:12s} {n_hit:3d}/{total:3d} = {n_hit / total:6.2%}"
                  f"   dont hard {n_hard:2d} = {n_hard / total:6.2%}")
        lot_stats(args, verdicts)
    domain_stats(bounces, verdicts)

    if args.dead_out:
        n = write_dead(args.dead_out, bounces, verdicts)
        print(f"\nBoîtes mortes prouvées (hard) : {n} -> {args.dead_out}")

    if not args.purge:
        print(f"\n(Analyse seule. Rejouer avec --purge pour nettoyer les lots.)")
        return 0

    # Seul `hard` est une preuve de boîte morte. `unclassified` (5xx inconnu),
    # `policy` (5.7.x, notre IP) et `other` (statut ≠ bounced) ne prouvent rien :
    # les purger reviendrait à jeter des adresses valides.
    drop_kinds = {"hard"} | ({"soft"} if args.purge_soft else set())
    drop = {e for e, v in verdicts.items() if v in drop_kinds}
    sent_names = {n.strip() for n in str(args.sent).split(",")}
    backup = args.dir / f"backup_purge_{time.strftime('%Y%m%d_%H%M%S')}"
    backup.mkdir(exist_ok=True)
    print(f"\nPurge de {len(drop)} adresse(s) -> sauvegarde dans {backup.name}/")

    totals = 0
    for path in sorted(args.dir.glob("day_*.csv")):
        if path.name in sent_names:
            continue
        cols, rows = read_day(path)
        keep = [r for r in rows if r["email"].strip().lower() not in drop]
        if len(keep) != len(rows):
            shutil.copy2(path, backup / path.name)
            write_day(path, keep)
            print(f"  {path.name}: {len(rows)} -> {len(keep)}")
            totals += len(rows) - len(keep)
    print(f"Total retire des lots restants : {totals}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
