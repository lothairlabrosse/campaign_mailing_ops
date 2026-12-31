#!/usr/bin/env python3
"""Découpe un lot day_XX.csv en sous-lots à importer étalés sur la journée.

Pourquoi : le 16/12, `day_07` a rendu ~50 % de rebond. La liste n'était pas
en cause — Gmail avait classé le domaine `<domaine-pilote>` indésirable
(`550 5.7.1 … unsolicited mail`) après l'avoir rate-limité (`421 4.7.28
unusual rate of mail originating from your SPF domain`) le 11/12 et le 13/12.
Cause mesurée dans `maillog.txt` : chaque lot part en UNE rafale — 728 messages
injectés entre 08:00:02 et 08:00:45 (= day_06), 403 en 28 s (= day_05), 182 en
43 s (= day_04). Sept cents messages en 45 s depuis une IP inconnue = spam.

Ce script ne modifie pas le lot d'origine (`day_XX.csv` reste la référence et
la source de `check_lot.py` / `stats_lot.py`) : il écrit des fichiers
`batches/day_XX_pN.csv` **identiques ligne à ligne**, à importer dans
BillionMail l'un après l'autre, répartis de `--start` à `--end`
(par défaut 06:30 → 21:30 : la fenêtre de `ramp/ramp_6d.yaml`, 15 h, soit un
sous-lot toutes les 20 min au maximum — `--parts` est donc borné à 45).
L'heure imprimée est le « Send time » de la tâche à créer (champ « Send Time »
de l'écran de tâche, `email_tasks.start_time` côté base) — la créer avec
`threads` = 1 (Custom) : BillionMail envoie à threads × 20 msg/s.

USAGE :
    python3 split_batch.py day_08.csv                # 10 sous-lots, 06:30 -> 21:30
    python3 split_batch.py day_08.csv --parts 6      # 6 sous-lots
    python3 split_batch.py day_08.csv --size 50      # 50 adresses max par sous-lot
    python3 split_batch.py day_08.csv --start 09:00 --end 18:00
    python3 split_batch.py day_08.csv --clean        # efface batches/ avant
"""
from __future__ import annotations

import argparse
import csv
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUTDIR = HERE / "batches"
# En dessous, l'import manuel n'a plus de sens (et le rythme reste trop rapide).
MIN_GAP_MIN = 20
# Fenêtre d'envoi de la rampe 6 jours (ramp/ramp_6d.yaml : `window`) : 900 min,
# soit au plus 45 sous-lots sans descendre sous MIN_GAP_MIN — la rampe écrit
# `split.max_parts: 45` pour cette raison. Au-delà on refuse le découpage.
DEFAULT_START = "06:30"
DEFAULT_END = "21:30"
MAX_PARTS = 45


def hhmm_to_min(s: str) -> int:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", s.strip())
    if not m:
        raise argparse.ArgumentTypeError(f"heure attendue HH:MM, reçu {s!r}")
    h, mi = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        raise argparse.ArgumentTypeError(f"heure invalide {s!r}")
    return h * 60 + mi


def min_to_hhmm(v: int) -> str:
    return f"{v // 60:02d}:{v % 60:02d}"



def partition(n: int, parts: int | None, size: int | None) -> list[int]:
    """Répartition la plus égale possible (les premiers lots prennent le reste)."""
    if parts is None:
        parts = -(-n // size) if size else 10
    if size:
        parts = min(parts, -(-n // size))
    parts = max(1, min(parts or 1, n))
    base, extra = divmod(n, parts)
    return [base + (1 if i < extra else 0) for i in range(parts)]


def schedule(parts: int, start: int, end: int) -> list[int]:
    """Minutes de départ des sous-lots, réparties de `start` à `end`."""
    if parts <= 1:
        return [start]
    gap = (end - start) / parts
    return [start + int(round(gap * i)) for i in range(parts)]


def split(path: Path, parts: int | None, size: int | None,
          start: int, end: int, clean: bool) -> int:
    if not path.exists():
        print(f"{path} introuvable", file=sys.stderr)
        return 1
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        print("⚠ le lot porte un BOM UTF-8 : le corriger d'abord "
              "(il n'est pas importable de toute façon)", file=sys.stderr)
        return 1

    # Découpage sur les lignes brutes : les sous-lots sont des copies exactes
    # (même en-tête, mêmes octets, LF conservé). On vérifie qu'aucun champ ne
    # contient de saut de ligne — sinon le compte de lignes ne coïncide plus.
    lines = raw.decode("utf-8").splitlines(keepends=True)
    with path.open(encoding="utf-8-sig", newline="") as fh:
        n_rows = sum(1 for _ in csv.DictReader(fh))
    if n_rows != len(lines) - 1:
        print("⚠ champs multi-lignes : découpage CSV impossible en l'état",
              file=sys.stderr)
        return 2

    header, body = lines[0], lines[1:]
    n = len(body)
    if n == 0:
        print("lot vide")
        return 1
    counts = partition(n, parts, size)
    parts = len(counts)
    if parts > MAX_PARTS:
        print(f"⚠ {parts} sous-lots > {MAX_PARTS} : la fenêtre de la rampe "
              f"({DEFAULT_START} → {DEFAULT_END}) ne laisse plus "
              f"{MIN_GAP_MIN} min entre deux sous-lots — réduire --parts "
              f"ou augmenter --size", file=sys.stderr)
        return 2

    span = end - start
    if span <= 0:
        print("--end doit être après --start", file=sys.stderr)
        return 2
    gap = span / parts if parts > 1 else 0
    if gap and gap < MIN_GAP_MIN:
        print(f"⚠ {parts} sous-lots sur {span} min = un import toutes les "
              f"{gap:.0f} min : réduire le nombre de sous-lots", file=sys.stderr)
    hours = schedule(parts, start, end)

    if clean and OUTDIR.exists():
        shutil.rmtree(OUTDIR)
    OUTDIR.mkdir(exist_ok=True)
    for old in OUTDIR.glob(f"{path.stem}_p*.csv"):   # pas de vieux restes
        old.unlink()

    print(f"{path.name} : {n} adresses -> {parts} sous-lot(s) dans "
          f"{OUTDIR.name}/ (1 sous-lot = 1 import = 1 tâche)")
    print(f"{'fichier':22s} {'adresses':>8s} {'cumul':>6s}  Send time")
    pos = cum = 0
    for i, k in enumerate(counts, start=1):
        chunk = body[pos:pos + k]
        pos += k
        cum += k
        out = OUTDIR / f"{path.stem}_p{i:02d}.csv"
        out.write_bytes((header + "".join(chunk)).encode("utf-8"))
        h = hours[i - 1]
        print(f"{out.name:22s} {k:8d} {cum:6d}  {min_to_hhmm(h)}")
    print("\n1 sous-lot = 1 import = 1 groupe BillionMail, « Subscribed / "
          "Confirmed », Overwrite = No.")
    print("Puis 1 tâche par sous-lot : Send time = l'heure ci-dessus, "
          "threads = 1 (Custom). Jamais deux sous-lots au même instant : "
          "BillionMail envoie à threads × 20 msg/s (Auto = 1 000/min).")
    print("Après chaque envoi, contrôler le maillog (aucun 4.7.28 ni 5.7.1 "
          f"unsolicited) : python3 stats_lot.py batches/{path.stem}_p01.csv")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("lot", help="day_XX.csv (le lot du jour, non modifié)")
    ap.add_argument("--parts", type=int, default=None,
                    help="nombre de sous-lots (défaut 10)")
    ap.add_argument("--size", type=int, default=None,
                    help="adresses max par sous-lot (borne --parts)")
    ap.add_argument("--start", type=hhmm_to_min,
                    default=hhmm_to_min(DEFAULT_START),
                    help=f"première importation (HH:MM, défaut {DEFAULT_START})")
    ap.add_argument("--end", type=hhmm_to_min,
                    default=hhmm_to_min(DEFAULT_END),
                    help=f"dernière importation (HH:MM, défaut {DEFAULT_END})")
    ap.add_argument("--clean", action="store_true",
                    help="efface batches/ avant d'écrire")
    a = ap.parse_args()
    p = Path(a.lot) if Path(a.lot).is_absolute() else HERE / a.lot
    return split(p, a.parts, a.size, int(a.start), int(a.end), a.clean)


if __name__ == "__main__":
    raise SystemExit(main())
