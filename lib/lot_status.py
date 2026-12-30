"""Etat d'avancement de chaque lot de warm-up, adresse par adresse.

`analyze_bounces.py` repond a « combien de rebonds ? ». Ce script repond a
l'autre question : « et le lot parti ce matin, il en est ou ? » Postfix
reprend un echec temporaire (`4.x`) jusqu'a 5 jours : a H+4, un lot parait
propre parce que la moitie des verdicts n'est pas encore rendue. Une adresse
encore en `deferred` n'est ni vivante ni morte -- elle ne doit donc ni etre
comptee vivante dans le denominateur, ni figurer dans les boites mortes.

ENTREE : `maillog.txt` (ecrit par `fetch_bounces.sh`, archives incluses) et
les lots `day_XX.csv`.

USAGE :
    python3 lot_status.py                          # tous les day_*.csv
    python3 lot_status.py day_01.csv day_02.csv
    python3 lot_status.py --log maillog.txt --dir .

SORTIE : par lot, la repartition `sent` / `bounced` / `en attente` (avec les
codes DSN), la liste nominative des adresses en attente, et deux taux :
`verdicts rendus` (rebondis / verdicts rendus, le vrai taux du moment) et
`plancher` (rebondis / lot entier, la borne basse si tout le reste passe).
Un lot jamais vu dans le log n'a pas ete envoye.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
from pathlib import Path

from analyze_bounces import read_day
from parse_postfix_bounce import parse_log

DIR = Path(__file__).resolve().parent

# `status` Postfix : 2.x = accepte, 4.x = reprise plus tard, 5.x = definitif.
KINDS = {"sent": "sent", "deferred": "attente"}


def kind_of(status: str) -> str:
    """`sent`, `attente` (4.x, verdict non rendu) ou `bounce` (definitif)."""
    return KINDS.get(status, "bounce")


def last_verdicts(records: list[dict]) -> dict[str, dict]:
    """Dernier verdict par adresse.

    Le fichier est chronologique par construction : `fetch_bounces.sh`
    concatene les archives triees puis `mail.log`. Le dernier enregistrement
    d'une adresse est donc son etat courant, sans avoir a comparer les dates
    (ce qui echouerait sur un log syslog classique, prive d'annee).
    """
    last: dict[str, dict] = {}
    for rec in records:
        addr = rec["recipient"].strip().lower()
        if "@" in addr:
            last[addr] = rec
    return last


def report(name: str, emails: list[str], last: dict[str, dict],
           verbose: bool) -> dict:
    """Affiche l'etat d'un lot et retourne ses compteurs."""
    seen = [last[e] for e in emails if e in last]
    if not seen:
        print(f"\n{name:14s} {len(emails):3d} adresses   jamais vu dans le log "
              f"-> lot pas encore envoye")
        return {"total": len(emails), "sent": 0, "bounce": 0, "attente": 0,
                "vu": False}

    kinds = {e: kind_of(last[e]["status"]) for e in emails if e in last}
    count = Counter(kinds.values())
    stamps = sorted(r["heure"] for r in seen)
    missing = len(emails) - len(seen)

    print(f"\n{name:14s} {len(emails):3d} adresses "
          f"{count.get('sent', 0):3d} sent | "
          f"{count.get('bounce', 0):3d} bounced | "
          f"{count.get('attente', 0):3d} en attente"
          # Envoi encore en cours : ces adresses n'ont pas encore de verdict.
          + (f" | {missing:3d} pas encore vue" if missing else "")
          + f"   (du {stamps[0][:10]} au {stamps[-1][:10]})")

    bounced = Counter(last[e]["dsn"] for e, k in kinds.items() if k == "bounce")
    if bounced:
        print("   bounced     " + ", ".join(
            f"{code} x{n}" for code, n in bounced.most_common()))
    waiting = sorted((last[e] for e, k in kinds.items() if k == "attente"),
                     key=lambda r: r["heure"])
    if waiting:
        print(f"   en attente  {len(waiting)} : verdict non rendu, "
              f"ni vivante ni morte")
        if verbose:
            for rec in waiting:
                print(f"               {rec['recipient']:40s} "
                      f"dsn={rec['dsn']:6s} dernier {rec['heure']}")

    total = len(emails)
    nb = count.get("bounce", 0)
    decid = count.get("sent", 0) + nb
    line = f"   taux        plancher {nb}/{total} = {nb / total:6.2%}"
    if decid:
        line += f"  |  verdicts rendus {nb}/{decid} = {nb / decid:6.2%}"
    print(line)
    return {"total": total, "sent": count.get("sent", 0), "bounce": nb,
            "attente": count.get("attente", 0), "vu": True}


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Etat par lot de warm-up, lu dans le maillog Postfix.")
    ap.add_argument("lots", nargs="*", default=None,
                    help="lots a examiner (defaut : tous les day_*.csv)")
    ap.add_argument("--log", type=Path, default=DIR / "maillog.txt",
                    help="maillog local (defaut : maillog.txt)")
    ap.add_argument("--dir", type=Path, default=DIR, help="dossier des lots")
    ap.add_argument("-q", "--quiet", action="store_true",
                    help="sans la liste nominative des adresses en attente")
    args = ap.parse_args()

    if not args.log.exists():
        print(f"maillog introuvable : {args.log}")
        print("  -> ./fetch_bounces.sh root@<vps>"
              "  (le log ne vit que sur le serveur)")
        return 1
    records = parse_log(args.log.read_text(encoding="utf-8", errors="replace"),
                        datetime.now(), None, None)
    if not records:
        print(f"aucune ligne DSN dans {args.log} : rien a analyser")
        return 1
    last = last_verdicts(records)
    print(f"{args.log.name} : {len(records)} ligne(s) DSN, "
          f"{len(last)} adresse(s) destinataire(s)")

    paths = ([args.dir / n for n in args.lots] if args.lots
             else sorted(args.dir.glob("day_*.csv")))
    paths = [p for p in paths if "_hold" not in p.name and p.exists()]
    if not paths:
        print("aucun lot a examiner")
        return 1

    stats = []
    unseen: list[str] = []
    for path in paths:
        emails = [r["email"].strip().lower()
                  for r in read_day(path)[1] if r.get("email")]
        # En mode « tous les lots », un lot absent du log est simplement pas
        # encore envoye : inutile d'en faire un paragraphe par lot.
        if not args.lots and not any(e in last for e in emails):
            unseen.append(path.name)
            continue
        stats.append(report(path.name, emails, last, not args.quiet))

    if unseen:
        print(f"\nJamais vus dans le log ({len(unseen)} lots, pas encore "
              f"envoyes) : {', '.join(unseen)}")

    done = [s for s in stats if s["vu"]]
    if done:
        total = sum(s["total"] for s in done)
        nb = sum(s["bounce"] for s in done)
        wait = sum(s["attente"] for s in done)
        print(f"\nTotal lots envoyes : {nb}/{total} = {nb / total:.2%} "
              f"({wait} verdict(s) encore en attente)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

