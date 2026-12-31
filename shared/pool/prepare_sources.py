#!/usr/bin/env python3
"""Normalise les listes brutes du pool en CSV à en-tête commun (P1, étape 1).

Pourquoi ce détour : les trois sources n'ont ni le même séparateur, ni le même
nombre de colonnes, ni le même en-tête — et `deuxieme_complement_SFR.txt` n'a
**aucun** en-tête. Donné tel quel à `python -m email_cleaner clean`, sa
première ligne serait prise pour l'en-tête : une adresse réelle mangée et des
colonnes nommées d'après une adresse e-mail.

Entrées (`shared/pool/data_mail_adress/`, jamais versionné) :

| id | fichier | sep | en-tête | colonnes lues |
|---|---|---|---|---|
| A | `liste_mail_campagne.csv` | `,` | oui (75 col.) | e-mail 17 · Nom 11 · Prénom 12 · CP 13 · Ville 14 |
| B | `complement_liste_chauffe_meilleurassurance.csv` | `;` | oui | e-mail 0 · nom 7 · prenom 8 · CP 10 · ville 11 |
| C | `deuxieme_complement_SFR.txt` | tab | **non** (53 champs) | e-mail 10 · PRÉNOM 9 · NOM 8 · CP 13 · Ville 12 · type 17 · statut 51 |

Sur B, `nom` / `prenom` sont pris dans l'ordre de l'en-tête (`nom` 7, `prenom`
8) : la partie locale de l'e-mail recoupe le champ 7 dans 50,6 % des cas et le
champ 8 dans 49,7 % — l'ordre n'est donc pas inversé, mais il n'est pas fiable
pour autant. `prenom` sert à la personnalisation, jamais à une décision.

Le fichier C répète le contact trois fois (blocs 0–10, 11–22, 23–33) :
*bloc 1* porte le contact, *bloc 2* le confirme (NOM/PRÉNOM identiques sur
96,8 % des lignes), *bloc 3* décrit les **travaux** — son champ 33 est bien le
même e-mail, mais ses champs 31/32 ne recoupent la partie locale que dans
0,2 % des cas, contre 58 % pour les blocs 1 et 2. Seul le bloc 1 est lu.

Sortie : `shared/pool/sources/<id>_norm.csv`

```
email,prenom,nom,cp,ville,departement,statut_source,type_source,source,ligne_source
```

Aucune ligne n'est écartée en silence : chaque rejet est compté et affiché.
`ligne_source` permet de retrouver la ligne d'origine dans le fichier brut.

Exemple :
    python3 shared/pool/prepare_sources.py            # écrit shared/pool/sources/
    python3 shared/pool/prepare_sources.py --dry-run  # compte seulement
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from pathlib import Path

# Les lignes de A portent des champs très longs (plusieurs Ko).
csv.field_size_limit(10**8)

BASE = Path(__file__).resolve().parent
RAW = BASE / "data_mail_adress"
OUT = BASE / "sources"

HEADER = (
    "email", "prenom", "nom", "cp", "ville", "departement",
    "statut_source", "type_source", "source", "ligne_source",
)

# Clé absente = colonne absente de la source (champ vide en sortie).
SOURCES: tuple[dict, ...] = (
    {
        "id": "A",
        "file": "liste_mail_campagne.csv",
        "sep": ",",
        "encoding": "utf-8-sig",
        "header": True,
        "col": {"email": 17, "nom": 11, "prenom": 12, "cp": 13, "ville": 14},
    },
    {
        "id": "B",
        "file": "complement_liste_chauffe_meilleurassurance.csv",
        "sep": ";",
        "encoding": "utf-8-sig",
        "header": True,
        "col": {"email": 0, "prenom": 8, "nom": 7, "cp": 10, "ville": 11},
    },
    {
        "id": "C",
        "file": "deuxieme_complement_SFR.txt",
        "sep": "\t",
        "encoding": "utf-8",
        "header": False,
        "col": {
            "email": 10, "nom": 8, "prenom": 9, "cp": 13, "ville": 12,
            "type": 17, "statut": 51,
        },
    },
)


# Statuts de la source à ne jamais envoyer (colonnes `statut`, source C :
# 53 028 VALIDE · 54 624 vides · 5 979 CREE · 20 SUSPENDU).
SKIP_STATUTS = frozenset({"SUSPENDU"})


def departement(code: str) -> str:
    """Département déduit du code postal (``75008`` → ``75``, ``97400`` → ``974``)."""
    clean = "".join(ch for ch in str(code) if ch.isalnum()).upper()
    if not clean:
        return ""
    if clean[:2] in ("97", "98"):        # DOM : 3 chiffres ; 2A/2B restent sur 2
        return clean[:3]
    return clean[:2]


def title(value: str) -> str:
    """``PRISCA`` / ``prisca`` → ``Prisca`` (ni crié, ni tout en minuscules).

    Un libellé déjà mixte est laissé tel quel (``McDonald``, ``Di Lisciandro``).
    """
    text = " ".join(str(value).split())
    if not text:
        return ""
    if text == text.upper() or text == text.lower():
        return text.title()
    return text


def clean_cp(value: str) -> str:
    """Code postal : les sources le donnent entre guillemets, ou ``null``."""
    text = str(value).strip().strip("'\"")
    if text.lower() in ("", "null"):
        return ""
    return text.upper()


def _opt(row: list[str], index: int | None) -> str:
    if index is None or len(row) <= index:
        return ""
    value = row[index].strip()
    return "" if value.lower() == "null" else value


def iter_rows(source: dict):
    """(numéro de ligne, champs) d'une source, ligne d'en-tête déjà consommée."""
    path = RAW / source["file"]
    with open(path, newline="", encoding=source["encoding"], errors="replace") as handle:
        if source["header"]:
            reader = csv.reader(handle, delimiter=source["sep"])
            next(reader, None)               # en-tête
            for line_no, row in enumerate(reader, start=2):
                yield line_no, row
        else:
            for line_no, line in enumerate(handle, start=1):
                yield line_no, line.rstrip("\r\n").split(source["sep"])


def normalize(source: dict, out_dir: Path | None) -> Counter:
    """Écrit ``<id>_norm.csv`` pour une source et retourne les compteurs."""
    col = source["col"]
    need = max(col.values()) + 1
    stats: Counter = Counter()
    out_path = out_dir / f"{source['id']}_norm.csv" if out_dir else None
    handle = open(out_path, "w", newline="", encoding="utf-8") if out_path else None
    writer = csv.DictWriter(handle, fieldnames=HEADER, lineterminator="\n") if handle else None
    if writer:
        writer.writeheader()

    for line_no, row in iter_rows(source):
        stats["lignes"] += 1
        if len(row) < need:
            stats["champs_courts"] += 1
            continue
        email = row[col["email"]].strip().strip('"').lower()
        if not email:
            stats["sans_email"] += 1
            continue
        if "@" not in email or " " in email:
            stats["email_invalide"] += 1
            continue
        statut = _opt(row, col.get("statut"))
        if statut.upper() in SKIP_STATUTS:
            stats["statut_exclu"] += 1
            continue
        cp = clean_cp(row[col["cp"]])
        record = {
            "email": email,
            "prenom": title(row[col["prenom"]]),
            "nom": title(row[col["nom"]]),
            "cp": cp,
            "ville": title(row[col["ville"]]),
            "departement": departement(cp),
            "statut_source": statut,
            "type_source": _opt(row, col.get("type")),
            "source": source["id"],
            "ligne_source": str(line_no),
        }
        if writer:
            writer.writerow(record)
        stats["ecrites"] += 1

    if handle:
        handle.close()
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="compter sans écrire")
    parser.add_argument("--source", action="append", choices=[s["id"] for s in SOURCES],
                        help="ne traiter qu'une source (répétable)")
    args = parser.parse_args(argv)

    chosen = [s for s in SOURCES if not args.source or s["id"] in args.source]
    missing = [s["file"] for s in chosen if not (RAW / s["file"]).exists()]
    if missing:
        print("fichier(s) brut(s) introuvable(s) : " + ", ".join(missing), file=sys.stderr)
        return 2

    out_dir = None if args.dry_run else OUT
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)

    total = Counter()
    for source in chosen:
        stats = normalize(source, out_dir)
        total.update(stats)
        detail = " ".join(
            f"{key}={stats[key]}" for key in sorted(stats)
            if key != "lignes" and stats[key]
        )
        print(f"{source['id']} {source['file']:<48} lignes={stats['lignes']:>7} "
              f"écrites={stats['ecrites']:>7}  {detail}")
        if not stats["lignes"]:
            print(f"  !! {source['file']} : aucune ligne lue", file=sys.stderr)
            return 2

    print(f"total : lignes={total['lignes']} écrites={total['ecrites']}"
          + ("  (dry-run, rien d'écrit)" if args.dry_run else f"  -> {OUT}"))
    return 0 if total["ecrites"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
