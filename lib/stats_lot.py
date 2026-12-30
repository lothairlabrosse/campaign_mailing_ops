#!/usr/bin/env python3
"""Pouls d'un lot day_XX.csv : livré / en attente / rejeté, vu du maillog.

Croise le maillog Postfix rapatrié par fetch_bounces.sh (`maillog.txt`) avec
les adresses d'un lot. Pour chaque adresse, c'est la DERNIÈRE ligne du journal
qui compte : un `deferred` peut devenir `sent` quelques heures plus tard.

Un `deferred` (DSN 4.x) n'est PAS un rebond :
  - 4.0.0 chez free.fr  = Sender-Verify, accepté après ~3-4 h ;
  - 4.2.2 chez gmail    = boîte pleine, réessayé pendant 5 jours.
Ne jamais purger sur un 4.x, ne pas renvoyer : attendre et revérifier.
Les DSN 5.x, eux, se classent avec analyze_bounces.py (hard / policy / soft).

USAGE :
    python3 stats_lot.py day_05.csv
    python3 stats_lot.py day_04.csv day_05.csv
    python3 stats_lot.py --days 5            # day_01..day_05
    python3 stats_lot.py --log autre.txt day_05.csv
"""
from __future__ import annotations

import csv
import re
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOG = HERE / "maillog.txt"
# to=<destinataire>, relay=..., delay=..., dsn=X.Y.Z, status=sent|bounced|deferred
PAT = re.compile(r"to=<([^>]+)>.*?dsn=([0-9.]+).*?status=(\w+)")
# Le journal rapatrié n'est PAS chronologique : mail.log (courant) d'abord, puis
# les archives mail-YYYYMMDD.log.gz du plus ancien au plus récent. On se fie
# donc à la date de la ligne (ISO 8601, ex. 2026-12-14T00:27:14.348684+01:00).
TS = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[+-]\d{2}:\d{2})?)")
QID = re.compile(r"postfix/\w+\[\d+\]: ([0-9A-F]+):")


# Le verdict de blocage de Gmail a DEUX libelles pour la meme sanction :
#   - « unsolicited mail » (15-16/12) : reputation de l'IP ;
#   - « very low reputation of the sending domain » (29/12, sur tout Gmail) :
#     reputation du domaine. Ne chercher que le premier rendait l'alerte
#     MUETTE alors que le blocage continuait (36 lignes le 29/12, 0 detectee).
BLOCK_KW = ("nsolicited", "very low reputation")


def reputation(log: Path) -> None:
    """Alertes de réputation : 4.7.28 (rate-limit) et 5.7.1 (blocage Gmail).

    Ce sont les deux signaux qui ont précédé l'incident du 16/12 :
      11/12  421 4.7.28 « unusual rate of mail … domain [<domaine-pilote>] »
      13/12  421 4.7.28 (11 messages)
      15/12  550 5.7.1 « unsolicited mail » (1 message) -> blocage définitif
      16/12  550 5.7.1 « unsolicited mail » (391 messages) -> tout Gmail bloqué
      29/12  550 5.7.1 « very low reputation of the sending domain » (30/30
             Gmail de day_10) -> le blocage porte desormais sur le domaine
    Un 4.x est une punition temporaire : elle se soigne en ralentissant. Un
    5.7.1 « unsolicited » / « very low reputation » est la sanction : le
    domaine est classe spam.
    """
    rate: dict[str, set[str]] = {}
    block: dict[str, set[str]] = {}
    with log.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if "4.7.28" not in line and not any(kw in line for kw in BLOCK_KW):
                continue
            t = TS.match(line)
            q = QID.search(line)
            if not t or not q:
                continue
            day, qid = t.group(1)[:10], q.group(1)
            # Un même message revient plusieurs fois (reprises) : on dédoublonne
            # par identifiant de queue Postfix.
            bucket = rate if "4.7.28" in line else block
            bucket.setdefault(day, set()).add(qid)
    if not (rate or block):
        return
    print("\n=== alertes réputation ===")
    for day in sorted(set(rate) | set(block)):
        if day in rate:
            print(f"  {day}  4.7.28 rate-limit Gmail      {len(rate[day]):4d} message(s)")
        if day in block:
            print(f"  {day}  5.7.1 blocage Gmail        {len(block[day]):4d} message(s)")
    if block:
        print("  ✗ Gmail a classé le domaine indésirable : STOPPER les envois "
              "Google, ne rien réaugmenter avant plusieurs jours sans 4.7.28.")
    elif rate:
        print("  ⚠ Gmail rate-limite le domaine : espacer les envois "
              "(split_batch.py), ne plus augmenter le volume du jour.")


def scan_log(log: Path) -> dict[str, tuple[str, str]]:
    """adresse -> (status, dsn) de la ligne la plus récente dans le temps."""
    best: dict[str, tuple[str, str, str]] = {}
    with log.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            m = PAT.search(line)
            if not m:
                continue
            t = TS.match(line)
            ts = t.group(1) if t else ""
            addr = m.group(1).lower()
            cur = best.get(addr)
            if cur is None or ts >= cur[0]:
                best[addr] = (ts, m.group(3), m.group(2))
    return {a: (status, dsn) for a, (_, status, dsn) in best.items()}


def stats(path: Path, last: dict[str, tuple[str, str]]) -> int:
    with path.open(encoding="utf-8-sig", newline="") as fh:
        lot = [(r.get("email") or "").strip().lower()
               for r in csv.DictReader(fh)]
    lot = [e for e in lot if e]
    seen = {e: last[e] for e in lot if e in last}
    c = Counter(v[0] for v in seen.values())

    print(f"\n=== {path.name} : {len(lot)} adresses ===")
    print(f"  vues dans le log : {len(seen)} | sans aucune ligne : {len(lot) - len(seen)}")
    if not seen:
        print("  ⚠ lot absent du journal : envoi trop récent ou fetch à refaire")
        return 1
    for k, n in c.most_common():
        print(f"  {k:10s} {n:4d}  ({100 * n / max(len(lot), 1):.1f}%)")

    pending = [(e, d) for e, (s, d) in seen.items() if s == "deferred"]
    rejected = [(e, d) for e, (s, d) in seen.items() if s == "bounced"]
    if pending:
        par_dom = Counter(e.split("@")[-1] for e, _ in pending)
        print(f"  en attente (4.x, pas un rebond) : "
              f"{dict(par_dom.most_common(4))} "
              f"| DSN {dict(Counter(d for _, d in pending))}")
    for e, d in sorted(rejected, key=lambda x: (x[1], x[0])):
        print(f"    ! {e:40s} dsn={d}")
    return 0


def main() -> int:
    args = sys.argv[1:]
    log = LOG
    if "--log" in args:
        i = args.index("--log")
        log = Path(args[i + 1])
        del args[i:i + 2]
    days = 0
    if "--days" in args:
        i = args.index("--days")
        days = int(args[i + 1])
        del args[i:i + 2]
    files = [Path(a) if Path(a).is_absolute() else HERE / a for a in args]
    if days:
        files = [HERE / f"day_{d:02d}.csv" for d in range(1, days + 1)]
    if not files:
        print(__doc__.strip().split("USAGE :", 1)[1].strip())
        return 2
    if not log.exists():
        print(f"{log} absent : lancer ./fetch_bounces.sh root@<ip> d'abord",
              file=sys.stderr)
        return 1

    last = scan_log(log)
    print(f"journal : {log.name} ({len(last)} destinataires)")
    reputation(log)
    rc = 0
    for f in files:
        if not f.exists():
            print(f"\n=== {f.name} : introuvable ===", file=sys.stderr)
            rc = 1
            continue
        rc |= stats(f, last)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())