"""Extrait les rebonds DSN d'un journal Postfix (maillog BillionMail).

C'est la source de verite : la base BillionMail ne contient *aucune* table de
rebonds (verifie sur 4.9.1 : `recipient_info` / `mailstat_*` ne portent pas le
DSN), alors que chaque echec SMTP laisse une ligne complete dans le maillog :

    Dec  8 08:45:10 mx postfix/smtp[2871]: 4XyZ: to=<a@sfr.fr>,
      relay=smtp-in.sfr.fr[93.17.128.123]:25, delay=1.2, delays=...,
      dsn=5.1.1, status=bounced (host ... said: 550 5.1.1 ... User unknown)

Sortie : un CSV a six colonnes, exactement le format des bounce.csv deja
analyses (recipient,dsn,status,relay,description,heure), directement lisible
par analyze_bounces.py.

Le maillog n'ecrit pas l'annee : elle est deduite de la date du jour (un
`Dec 31` lu en janvier bascule sur l'annee precedente), et l'heure est suffixee
d'un decalage fixe (`+01`, surchargeable par `--tz`) comme dans les exports
precedents — `analyze_bounces.py` ne lit pas `heure`.

`status=deferred` (DSN 4.x) est exclu par defaut : ce n'est pas une boite morte,
et l'inclure gonflerait le taux de rebond a tort (`--with-deferred` pour voir).

USAGE :
    python3 parse_postfix_bounce.py maillog.txt bounce.csv
    python3 parse_postfix_bounce.py maillog.txt bounce.csv --merge
    python3 parse_postfix_bounce.py maillog.txt bounce.csv --with-deferred --year 2026
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

TARGET = ["recipient", "dsn", "status", "relay", "description", "heure"]

# Un log BillionMail est ecrit par rsyslog en **ISO 8601** :
#   2026-12-10T08:00:03.631372+01:00 postfix postfix/smtp[22057]: 7630: to=<a@b>,
#       relay=..., dsn=5.0.0, status=bounced (host ... said: 550 ...)
# mais un postfix stock (rsyslog.traditional) ecrit `Dec 10 08:00:03 host ...`.
# Les deux sont acceptes ; le second n'a ni annee ni decalage (deduits).
LINE = re.compile(
    r"^(?:(?P<iso>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.\d+)?"
    r"(?P<off>[+-]\d{2}:?\d{2})?"
    r"|(?P<mon>[A-Z][a-z]{2})\s+(?P<day>\d{1,2})\s+(?P<time>\d{2}:\d{2}:\d{2}))"
    r"\s+\S+\s+postfix/(?P<svc>[\w-]+)\[\d+\]:\s+"
    r"(?P<qid>[0-9A-Za-z]+):\s+to=<(?P<to>[^>]*)>,\s+"
    r"(?:orig_to=<[^>]*>,\s+)?relay=(?P<relay>[^,]*),.*?"
    r"dsn=(?P<dsn>\d+(?:\.\d+)*),\s+status=(?P<status>[a-z]+)"
    # Tout le reste = diagnostic. Il n'est pas ferme par `)` de facon garantie
    # (une ligne tres longue peut etre tronquee par rsyslog) : on le nettoie.
    r"(?P<rest>.*)$"
)


def tz_offset(forced: str | None) -> str:
    """Suffixe d'heure (`+01`) : fixe par defaut, jamais dependant de la machine.

    Le maillog n'ecrit ni annee ni decalage. Le decalage est donc **parametre**
    (`--tz`) et non deduit de la machine qui lance le script : le VPS et le Mac
    ne sont pas forcement dans le meme fuseau, et une heure juste a 1 h pres ne
    sert qu'a l'affichage (`analyze_bounces.py` n'utilise pas `heure`).
    """
    return forced or "+01"


def short_offset(off: str) -> str:
    """`+01:00` -> `+01` (format des exports precedents) ; `+05:30` inchange."""
    return off[:3] if off.endswith(":00") else off.replace(":", "")


def clean_desc(rest: str) -> str:
    """Nettoie le diagnostic : `(host ... said: 550 ...)`, sans `, stat=…`."""
    desc = re.sub(r",?\s*stat=\w+.*$", "", rest or "").strip()
    if desc.startswith("("):
        desc = desc[1:]
        if desc.endswith(")"):
            desc = desc[:-1]
    return " ".join(desc.split())


def infer_year(mon: str, day: str, ref: datetime, forced: int | None) -> int:
    """Annee la plus plausible : la plus recente qui ne soit pas dans le futur."""
    if forced:
        return forced
    for year in (ref.year, ref.year - 1):
        try:
            dt = datetime.strptime(f"{year} {mon} {day}", "%Y %b %d")
        except ValueError:
            continue
        if dt <= ref + timedelta(days=1):
            return year
    return ref.year


def parse_log(text: str, ref: datetime, forced_year: int | None,
              tz: str | None = None) -> list[dict]:
    out: list[dict] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if "dsn=" not in line or " to=<" not in line:
            continue
        m = LINE.match(line)
        if not m:
            continue
        email = m.group("to").strip()
        if "@" not in email:
            continue
        if m.group("iso"):
            # ISO 8601 : annee *et* decalage sont dans la ligne, on les garde.
            naive = datetime.strptime(m.group("iso"), "%Y-%m-%dT%H:%M:%S")
            suffix = short_offset(m.group("off")) if m.group("off") else tz_offset(tz)
        else:
            year = infer_year(m.group("mon"), m.group("day"), ref, forced_year)
            try:
                naive = datetime.strptime(
                    f"{year} {m.group('mon')} {m.group('day')} {m.group('time')}",
                    "%Y %b %d %H:%M:%S",
                )
            except ValueError:
                continue
            suffix = tz_offset(tz)
        out.append(
            {
                "recipient": email,
                "dsn": m.group("dsn"),
                "status": m.group("status"),
                "relay": m.group("relay").strip(),
                # Un diagnostic tient parfois sur plusieurs lignes logiques :
                # on l'aplatit (analyze_bounces.py cherche des mots-cles).
                "description": clean_desc(m.group("rest")),
                "heure": f"{naive:%Y-%m-%d %H:%M:%S}{suffix}",
            }
        )
    return out


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return [
            {col: (row.get(col) or "").strip() for col in TARGET}
            for row in csv.DictReader(fh)
            if "@" in (row.get("recipient") or "")
        ]


def write_csv(path: Path, rows: list[dict]) -> None:
    """Ecriture atomique (utf-8, LF) : jamais de CSV tronque."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=TARGET, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({col: row.get(col, "") for col in TARGET})
    tmp.replace(path)


def main() -> int:
    ap = argparse.ArgumentParser(description="Rebonds DSN d'un maillog Postfix")
    ap.add_argument("log", type=Path, help="journal Postfix brut (gzip deja decompresse)")
    ap.add_argument("out", type=Path, help="CSV de sortie")
    ap.add_argument("--merge", action="store_true",
                    help="fusionne avec le CSV deja present (union, sans doublon)")
    ap.add_argument("--with-deferred", action="store_true",
                    help="garde aussi les 4.x (status=deferred), exclus par defaut")
    ap.add_argument("--year", type=int, default=None,
                    help="annee des lignes de log (par defaut : deduite)")
    ap.add_argument("--tz", default=None,
                    help="decalage horaire des lignes, ex. +01 (defaut) / +02")
    args = ap.parse_args()

    if not args.log.exists():
        print(f"introuvable : {args.log}", file=sys.stderr)
        return 1

    rows = parse_log(args.log.read_text(encoding="utf-8", errors="replace"),
                     datetime.now(), args.year, args.tz)
    statuts: dict[str, int] = {}
    for row in rows:
        statuts[row["status"]] = statuts.get(row["status"], 0) + 1

    # Un `status=deferred` est un soft bounce : il ne prouve rien sur la boite
    # et ferait remonter le taux a tort s'il etait compte comme un rebond.
    keep = [r for r in rows if args.with_deferred or r["status"] == "bounced"]
    merged = {tuple(r[c] for c in TARGET): r
              for r in (read_csv(args.out) if args.merge else [])}
    avant = len(merged)
    for row in keep:
        merged.setdefault(tuple(row[c] for c in TARGET), row)
    final = sorted(merged.values(), key=lambda r: (r["heure"], r["recipient"]))
    write_csv(args.out, final)

    detail = ", ".join(f"{k}={v}" for k, v in sorted(statuts.items())) or "aucun DSN"
    print(f"maillog : {len(rows)} ligne(s) DSN ({detail})")
    print(f"retenu : {len(keep)} rebond(s) | {args.out.name} : "
          f"{avant} deja present(s) + {len(final) - avant} nouveau(x) "
          f"= {len(final)}")
    if not keep:
        print("aucun rebond : verifier que le maillog couvre bien les envois "
              "(rotation / RETENTION_DAYS).", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
