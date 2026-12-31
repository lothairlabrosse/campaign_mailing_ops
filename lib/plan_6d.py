#!/usr/bin/env python3
"""Génère le lot du jour d'un VPS (P1) à partir de `ramp/ramp_6d.yaml`.

1 VPS = 1 domaine = 1 client : le lot ne pioche que dans `pool.csv` du client
du serveur, jamais dans celui d'un autre, et jamais deux fois la même adresse
(`shared/pool/claims.csv` fait foi).

Règles appliquées, toutes relues dans la rampe (pas de chiffre en dur ici) :
  * volumes du jour : `days[day-1]` -> hors_google + gmail + fai_fr = total ;
  * Gmail plafonné à `channels.gmail.max_share` du total du jour ;
  * ordre du lot STRATIFIÉ (`split.quota`) : les adresses Gmail sont placées
    toutes les N/G lignes (p_k = floor((k + 0,5) · N/G)) pour qu'AUCUN
    sous-lot contigu ne dépasse la part du jour — c'est la rafale qui a fait
    classer le domaine du pilote, pas le volume ;
  * le lot sort au format d'import BillionMail (email, active, attributes),
    comme `generate_warmup.py` : `split_batch.py` et `schedule_day.py`
    attendent ces trois colonnes ;
  * `claims.csv` n'est écrit qu'avec `--commit` (sinon simulation) : une
    adresse réclamée par un jour ne peut plus sortir un autre jour ;
  * les verdicts du contrôle du soir (`lib/gate_evening.py`, `state/
    gates.json`) s'appliquent au jour SUIVANT : un canal `freeze`/`stop` sort
    du lot, un canal `no_growth` est plafonné au volume de la veille. Sans
    état (ou état du jour même), la rampe s'applique telle quelle.

USAGE :
    python3 lib/plan_6d.py vps01 3                 # simulation du jour 3
    python3 lib/plan_6d.py vps01 3 --commit        # lots/vps01_j3.csv + claims
    python3 lib/plan_6d.py vps02 3 --commit --force   # réécrit un lot existant
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import random
import sys
from pathlib import Path

import simple_yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RAMP = ROOT / "ramp" / "ramp_6d.yaml"
POOL = ROOT / "shared" / "pool" / "pool.csv"
CLAIMS = ROOT / "shared" / "pool" / "claims.csv"
LOTS = ROOT / "lots"
STATE = ROOT / "state" / "gates.json"      # verdicts du contrôle du soir (P5)
INVENTORY = ROOT / "inventory" / "servers.local.yaml"
INVENTORY_SAMPLE = ROOT / "inventory" / "servers.sample.yaml"

LOT_HEADER = ["email", "active", "attributes"]
CLAIM_HEADER = ["claimed_at", "server_id", "day", "email", "provider", "source"]
ACTIVE_SUBSCRIBED = 1                 # 1 = abonné (Subscribed côté BillionMail)

# Libellés d'attribut du pilote : ils servent au pilotage du débit par
# fournisseur côté BillionMail et aux templates. `channel` de pool.csv est en
# minuscules (google, microsoft, proton, autres, fai_fr) ; on rend la casse
# historique du plan de chauffe. Le canal de la RAMPE (`hors_google`) n'est
# pas un fournisseur : il ne doit jamais atterrir dans `provider`.
PROVIDER_LABEL = {
    "google": "Google", "microsoft": "Microsoft", "proton": "Proton",
    "autres": "Autres", "fai_fr": "FAI_FR",
}

# Colonnes du pool -> clés d'attributs BillionMail (cf. generate_warmup.py :
# l'importeur ne lit QUE email / active / attributes, le reste est ignoré).
ATTR_MAP = {"prenom": "first_name", "nom": "last_name", "ville": "city",
            "departement": "department", "quality_score": "quality_score"}


def rel(path: Path) -> str:
    """Chemin relatif au dépôt quand possible (lisible), sinon absolu."""
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def build_attributes(row: dict) -> str:
    """Sérialise une ligne du pool en JSON d'attributs BillionMail.

    Aucune valeur vide n'est émise : `parseJSONAttributes()` remplace `""` par
    `"` avant `json.Unmarshal`, donc un attribut vide casserait tout le JSON.
    """
    attribs: dict[str, str] = {}
    for src, dst in ATTR_MAP.items():
        val = str(row.get(src) or "").strip()
        if val:
            attribs[dst] = val
    channel = row.get("channel") or ""
    attribs["provider"] = PROVIDER_LABEL.get(channel, channel)
    return json.dumps(attribs, ensure_ascii=False, separators=(", ", ": "))


def check_ramp(ramp: dict) -> list[str]:
    """Vérifie les invariants déclarés dans la rampe ; retourne les écarts."""
    errs: list[str] = []
    keys = ("hors_google", "gmail", "fai_fr")
    max_share = float(ramp["channels"]["gmail"]["max_share"])
    ratio = float(ramp["growth"]["max_ratio_vs_prev_day"])
    prev = None
    for day in ramp["days"]:
        got = sum(int(day[k]) for k in keys)
        if got != int(day["total"]):
            errs.append(f"jour {day['day']} : total {day['total']} != "
                        f"{'+'.join(f'{k}={day[k]}' for k in keys)} = {got}")
        if day["gmail"] > max_share * day["total"] + 1e-9:
            errs.append(f"jour {day['day']} : gmail {day['gmail']} > "
                        f"{max_share:.0%} de {day['total']}")
        if prev is not None and day["total"] > prev["total"] * ratio + 1e-9:
            errs.append(f"jour {day['day']} : {day['total']} > "
                        f"{ratio:g} x {prev['total']} (jour {prev['day']})")
        prev = day
    if ramp.get("totals"):
        for key in ("total",) + keys:
            got = sum(int(d[key]) for d in ramp["days"])
            if got != int(ramp["totals"][key]):
                errs.append(f"totals.{key} = {ramp['totals'][key]} != somme "
                            f"des jours = {got}")
    return errs


def channels_of(ramp: dict) -> dict[str, tuple[str, ...]]:
    """Canaux ouverts de la rampe -> valeurs de `channel` dans pool.csv."""
    out: dict[str, tuple[str, ...]] = {}
    for name, conf in ramp["channels"].items():
        if conf.get("enabled") is False:
            continue
        out[name] = tuple(conf.get("providers") or [name])
    return out


def load_inventory() -> tuple[list[dict], Path]:
    path = INVENTORY if INVENTORY.exists() else INVENTORY_SAMPLE
    doc = simple_yaml.load(path)
    return list(doc.get("servers") or []), path


def load_pool(client: str, channels: dict[str, tuple[str, ...]]) -> dict[str, list]:
    """Adresses envoyables du client, par canal de la rampe."""
    out: dict[str, list] = {name: [] for name in channels}
    with open(POOL, newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            if row["client"] != client or row["exclusion"] == "1":
                continue
            for name, providers in channels.items():
                if row["channel"] in providers:
                    out[name].append(row)
                    break
    return out


def load_claims() -> set[str]:
    if not CLAIMS.exists():
        return set()
    with open(CLAIMS, newline="", encoding="utf-8") as handle:
        return {row["email"].strip().lower() for row in csv.DictReader(handle)}


def load_gates(server_id: str, day: int) -> dict[str, str]:
    """Verdicts du contrôle du soir (`gate_evening.py`) applicables à `day`.

    `state/gates.json` porte l'évaluation d'un jour J : elle pilote le jour
    J+1. Un état du jour même (ou plus récent) est ignoré — sinon le lot qu'on
    prépare se jugerait lui-même.
    """
    if not STATE.exists():
        return {}
    try:
        doc = json.loads(STATE.read_text(encoding="utf-8"))
    except ValueError:
        print(f"⚠ {rel(STATE)} illisible : gates ignorées", file=sys.stderr)
        return {}
    entry = (doc.get("servers") or {}).get(server_id)
    if not entry:
        return {}
    if int(entry.get("day") or 0) >= day:
        print(f"  ⚠ {rel(STATE)} : état du jour {entry.get('day')} ignoré pour "
              f"le jour {day} (il ne pilote que le lendemain)",
              file=sys.stderr)
        return {}
    return {name: str(st.get("verdict") or "ok")
            for name, st in (entry.get("channels") or {}).items()}


def apply_gates(targets: dict[str, int], gates: dict[str, str],
                days: dict[int, dict], day: int) -> list[str]:
    """Ajuste les volumes du jour aux verdicts ; retourne les motifs retenus."""
    notes: list[str] = []
    for name, verdict in gates.items():
        if name not in targets:
            continue
        if verdict in ("freeze", "stop") and targets[name]:
            notes.append(f"{name} : {verdict.upper()} -> retiré du lot "
                         f"({targets[name]} adresses)")
            targets[name] = 0
        elif verdict == "no_growth" and day > 1:
            prev = int(days[day - 1].get(name, 0))
            if targets[name] > prev:
                notes.append(f"{name} : no_growth -> plafonné à {prev} "
                             f"(veille) au lieu de {targets[name]}")
                targets[name] = prev
    return notes


def cap_shares(targets: dict[str, int], channels_conf: dict) -> list[str]:
    """Ré-applique `max_share` après réduction : sans ça, un canal gelé fait
    dépasser le plafond Gmail (160 sur 880 = 18 % au lieu de 10 %).

    g <= s·(g + A)  <=>  g <= s·A / (1 - s), A = somme des autres canaux.
    """
    notes: list[str] = []
    for name, conf in channels_conf.items():
        share = conf.get("max_share")
        if not share or name not in targets:
            continue
        others = sum(v for k, v in targets.items() if k != name)
        cap = int(float(share) * others / (1 - float(share)))
        if targets[name] > cap:
            notes.append(f"{name} : plafond {float(share):.0%} du nouveau "
                         f"total -> {cap} au lieu de {targets[name]}")
            targets[name] = cap
    return notes


def stratified(n: int, k: int) -> list[int]:
    """Positions de k éléments répartis dans n : p_i = floor((i + 0,5) · n/k)."""
    if k <= 0:
        return []
    return [int((i + 0.5) * n / k) for i in range(k)]


def draw(available: dict[str, list], targets: dict[str, int], seed: str) -> list:
    """Tire le lot du jour : (canal, ligne) en ordre stratifié."""
    rng = random.Random(seed)
    picked: dict[str, list] = {}
    for name, want in targets.items():
        rows = sorted(available[name], key=lambda r: r["email"])
        rng.shuffle(rows)
        if len(rows) < want:
            print(f"  ⚠ {name} : {want - len(rows)} adresse(s) manquante(s) "
                  f"dans le pool du client", file=sys.stderr)
        picked[name] = rows[:want]

    gmail = picked.get("gmail", [])
    fai = picked.get("fai_fr", [])
    other = picked.get("hors_google", [])
    total = len(gmail) + len(fai) + len(other)
    if not total:
        return []

    gmail_pos = stratified(total, len(gmail))
    rest = [i for i in range(total) if i not in set(gmail_pos)]
    fai_pos = {rest[j] for j in stratified(len(rest), len(fai))}

    slots: list = [None] * total
    for pos, row in zip(gmail_pos, gmail):
        slots[pos] = ("gmail", row)
    for pos, row in zip(sorted(fai_pos), fai):
        slots[pos] = ("fai_fr", row)
    feed = iter(other)
    for i, slot in enumerate(slots):
        if slot is None:
            slots[i] = ("hors_google", next(feed))
    return slots


def parts_of(total: int, split_conf: dict) -> list[int]:
    """Tailles des sous-lots (mêmes bornes que split_batch.py sur la rampe)."""
    size = int(split_conf["target_size"])
    parts = -(-total // size) if size else int(split_conf["min_parts"])
    parts = max(int(split_conf["min_parts"]), min(parts, int(split_conf["max_parts"])))
    parts = max(1, min(parts, total))
    base, extra = divmod(total, parts)
    return [base + (1 if i < extra else 0) for i in range(parts)]


def worst_part_share(slots: list, counts: list[int], channel: str) -> tuple:
    """Part maximale du canal dans un sous-lot contigu (le contrôle qui compte)."""
    worst = (0.0, 0, 0)
    pos = 0
    for count in counts:
        part = slots[pos:pos + count]
        pos += count
        hit = sum(1 for name, _ in part if name == channel)
        share = hit / count if count else 0.0
        if share > worst[0]:
            worst = (share, hit, count)
    return worst


def write_lot(path: Path, slots: list) -> None:
    """Écrit le lot au format d'import BillionMail (UTF-8 SANS BOM)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(LOT_HEADER)
        for _channel, row in slots:
            writer.writerow([row["email"], ACTIVE_SUBSCRIBED,
                             build_attributes(row)])


def record_claims(slots: list, server_id: str, day: int) -> None:
    """Ajoute le lot à claims.csv, en remplaçant les lignes du même jour."""
    kept: list[dict] = []
    if CLAIMS.exists():
        with open(CLAIMS, newline="", encoding="utf-8") as handle:
            kept = [r for r in csv.DictReader(handle)
                    if not (r["server_id"] == server_id and r["day"] == str(day))]
    now = dt.datetime.now().replace(microsecond=0).isoformat()
    fresh = [{"claimed_at": now, "server_id": server_id, "day": day,
              "email": row["email"], "provider": row["channel"],
              "source": row["source"]}
             for _channel, row in slots]
    with open(CLAIMS, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CLAIM_HEADER,
                                lineterminator="\n")
        writer.writeheader()
        writer.writerows(kept + fresh)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("server", help="id du VPS (inventory/servers.local.yaml)")
    ap.add_argument("day", type=int, help="jour de la rampe (1 = premier jour)")
    ap.add_argument("--ramp", type=Path, default=RAMP,
                    help=f"rampe de référence (défaut : {rel(RAMP)})")
    ap.add_argument("--commit", action="store_true",
                    help="écrit lots/<vps>_j<N>.csv et shared/pool/claims.csv")
    ap.add_argument("--force", action="store_true",
                    help="réécrit un lot existant (remplace ses réclamations)")
    args = ap.parse_args(argv)

    ramp = simple_yaml.load(args.ramp)
    errs = check_ramp(ramp)
    if errs:
        print("rampe incohérente :\n  " + "\n  ".join(errs), file=sys.stderr)
        return 2

    servers, inv_path = load_inventory()
    server = next((s for s in servers if s.get("id") == args.server), None)
    if server is None:
        print(f"serveur {args.server!r} absent de {inv_path.name} "
              f"(connus : {', '.join(str(s.get('id')) for s in servers)})",
              file=sys.stderr)
        return 2
    client = server.get("client")

    days = {int(d["day"]): d for d in ramp["days"]}
    if args.day not in days:
        print(f"jour {args.day} hors rampe (1..{max(days)})", file=sys.stderr)
        return 2
    target = days[args.day]

    channels = channels_of(ramp)
    pool = load_pool(client, channels)
    claims = load_claims()
    for name in channels:
        pool[name] = [r for r in pool[name] if r["email"].lower() not in claims]

    targets = {name: int(target[name]) for name in channels}
    notes = apply_gates(targets, load_gates(args.server, args.day),
                        days, args.day)
    # `cap_shares` même sans gate : la rampe est déjà à 10 % pile, il ne doit
    # donc rien changer tant qu'aucun canal n'est réduit.
    notes += cap_shares(targets, ramp["channels"])
    if notes:
        print(f"gates du soir ({rel(STATE)}) :")
        for note in notes:
            print(f"  {note}")
    if not any(targets.values()):
        print("tous les canaux sont gelés ou arrêtés par les gates du soir : "
              "rien à envoyer (contrôle : lib/gate_evening.py)", file=sys.stderr)
        return 3
    slots = draw(pool, targets, seed=f"{args.server}-j{args.day}")
    if not slots:
        print(f"pool vide pour {client} : rien à tirer", file=sys.stderr)
        return 1

    total = len(slots)
    by = {name: sum(1 for n, _ in slots if n == name) for name in channels}
    counts = parts_of(total, ramp["split"])
    max_share = float(ramp["channels"]["gmail"]["max_share"])
    share, hit, part = worst_part_share(slots, counts, "gmail")
    # La stratification garantit s·G/N ± 1 adresse par bloc contigu : le
    # plafond réel d'un sous-lot est donc max_share + 1 adresse, pas moins.
    limit = max_share + 1.0 / min(counts)

    print(f"{args.server} ({client}) — jour {args.day} : {total} adresses  "
          + " · ".join(f"{k}={v}" for k, v in by.items()))
    print(f"  pool restant : "
          + " · ".join(f"{k}={len(pool[k])}" for k in channels))
    print(f"  sous-lots : {len(counts)} de {min(counts)} à {max(counts)} "
          f"adresses (cible {ramp['split']['target_size']})")
    if by["gmail"]:
        print(f"  Gmail : {by['gmail']} = {by['gmail'] / total:.1%} du jour "
              f"(plafond {max_share:.0%}) — pire sous-lot : {hit}/{part} = "
              f"{share:.1%} (limite {limit:.1%})")
        if share > limit + 1e-9:
            print(f"  ⚠ un sous-lot dépasse le plafond Gmail de "
                  f"{(share - max_share):.1%} : tailler plus fin "
                  f"(--size {ramp['split']['target_size']})", file=sys.stderr)
    else:
        print("  Gmail : 0 adresse ce jour (canal retiré par les gates ou "
              "absent de la rampe)")

    out = LOTS / f"{args.server}_j{args.day}.csv"
    print(f"  découpage : python3 lib/split_batch.py {rel(out)} "
          f"--parts {len(counts)}")
    if args.commit:
        if out.exists() and not args.force:
            print(f"{rel(out)} existe déjà : --force pour le "
                  "réécrire (ses réclamations seront remplacées)",
                  file=sys.stderr)
            return 2
        write_lot(out, slots)
        record_claims(slots, args.server, args.day)
        print(f"  écrit : {rel(out)} "
              f"(+ {len(slots)} réclamations dans {CLAIMS.name})")
    else:
        print("  (simulation : rien n'a été écrit — ajouter --commit)")

    if ramp["channels"]["gmail"].get("probe_required") and by["gmail"]:
        print("  rappel : la rampe demande une sonde RCPT Gmail avant "
              "l'envoi (channels.gmail.probe_required)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
