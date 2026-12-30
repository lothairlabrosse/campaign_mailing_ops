#!/usr/bin/env python3
"""Retire d'un lot déjà sondé (day_XX.csv) les adresses mortes connues.

Pourquoi ce script plutôt qu'une régénération : `generate_warmup.py` retire bien
les mortes du pool, mais il **retire aussi toutes les autres adresses du lot**
(tirage aléatoire). Or une sonde vient d'être payée sur ces adresses-là : les
régénérer jette le travail. Ici on ne touche qu'aux lignes mortes — ordre,
en-tête et format d'origine sont préservés à l'octet près.

Deux sources de mortes, toutes deux au format `email,…` :
  - `rcpt_dead.csv`   : sonde RCPT TO (verify_rcpt.py), 5xx vérifié ;
  - `bounce_dead.csv` : rebonds réels (analyze_bounces.py --dead-out), verdict
    `hard` seulement — un 5.7.x de politique n'y figure jamais.
Les deux sont lues par défaut si elles existent.

Enchaînement quotidien :
    sonde (verify_rcpt.py)  ->  prune_dead.py day_XX.csv  ->  envoi

Usage :
    python3 prune_dead.py day_03.csv
    python3 prune_dead.py --dry-run day_03.csv
    python3 prune_dead.py --dead rcpt_dead.csv --dead bounce_dead.csv day_03.csv
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load_dead(path: Path) -> set[str]:
    """Adresses du fichier de mortes (colonne `email` d'un CSV)."""
    dead: set[str] = set()
    if not path.exists():
        return dead
    with path.open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            e = (row.get("email") or "").strip().lower()
            if e:
                dead.add(e)
    return dead


def email_of(line: str) -> str:
    """Premier champ CSV d'une ligne — une adresse e-mail ne contient pas de virgule."""
    return line.split(",", 1)[0].strip().strip('"').strip().lower()


def prune(path: Path, dead: set[str], dry_run: bool) -> tuple[int, int]:
    """Retourne (lignes avant, lignes retirées). Écrit sur place sauf dry-run."""
    # open()/write() plutôt que Path.read_text(newline=…) : ce script tourne aussi
    # sur le VPS, dont le python3 peut être antérieur à 3.13 (où `newline`
    # n'existe pas encore pour read_text/write_text).
    with path.open(encoding="utf-8", newline="") as fh:
        raw = fh.read()
    lines = raw.splitlines(keepends=True)
    if not lines:
        return 0, 0
    head, body = lines[0], lines[1:]
    keep = [ln for ln in body if email_of(ln) not in dead]
    removed = len(body) - len(keep)
    if removed and not dry_run:
        with path.open("w", encoding="utf-8", newline="") as fh:
            fh.write(head + "".join(keep))
    return len(body), removed


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Retire les adresses mortes d'un lot, sans le retirer au sort.")
    ap.add_argument("files", nargs="+", type=Path, help="lots à ébarber (day_03.csv…)")
    ap.add_argument("--dead", type=Path, action="append", default=None,
                    help="liste des boîtes mortes, option répétable "
                         "(défaut : rcpt_dead.csv + bounce_dead.csv s'ils existent)")
    ap.add_argument("--dry-run", action="store_true",
                    help="compte les lignes à retirer sans rien réécrire")
    args = ap.parse_args()

    dead_files = args.dead or [
        p for p in (HERE / "rcpt_dead.csv", HERE / "bounce_dead.csv") if p.exists()
    ]
    if not dead_files:
        print("Aucune liste de mortes (rcpt_dead.csv / bounce_dead.csv) — rien à faire.")
        return 0
    dead: set[str] = set()
    for p in dead_files:
        dead |= load_dead(p)
    if not dead:
        print(f"Aucune morte dans {', '.join(p.name for p in dead_files)} — rien à faire.")
        return 0
    print(f"{len(dead)} adresse(s) morte(s) dans "
          f"{', '.join(p.name for p in dead_files)}")

    total = 0
    for f in args.files:
        if not f.exists():
            print(f"  ✗ {f} introuvable")
            total += 1
            continue
        before, removed = prune(f, dead, args.dry_run)
        total += removed
        tag = "à retirer" if args.dry_run else "retirée(s)"
        state = " " if removed else "  (aucune morte dans ce lot)"
        print(f"  {'~' if args.dry_run else '✓'} {f.name:14s} {before:6d} lignes -> "
              f"{removed:3d} {tag}{state}")
    print(f"{'Total (dry-run)' if args.dry_run else 'Total'} : {total} ligne(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
