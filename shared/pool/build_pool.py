#!/usr/bin/env python3
"""Construit le pool exploitable : une ligne = une adresse, un canal, un client.

Étape 3 de P1. Entrées : `shared/pool/sources/<id>_clean.csv` (sortie de
`python -m email_cleaner clean`). Sortie : `shared/pool/pool.csv`.

Trois choses que ce script décide, et rien d'autre :

1. **Ce qui entre.** Seules les adresses `VALID` (MX confirmé par
   `email_cleaner`) entrent. `INVALID` est mort, `UNKNOWN` est un DNS qui n'a
   pas répondu : on n'envoie pas sur un doute, et le volume en jeu est
   négligeable (A : 93 UNKNOWN, B : 4, C : 21 au 31/12). Sont écartées aussi
   les adresses **jetables** (`is_disposable`) et les **comptes génériques**
   (`is_role_account` : `contact@`, `info@`…), comme sur le pilote : une
   plainte pour un compte générique ne rend jamais de signal exploitable.
2. **À qui.** L'ordre `A`, `B`, `C` donne la priorité : `A` et `B` appartiennent
   à `client01`, `C` à `client02`. La première source qui porte une adresse la
   garde — en particulier les 439 adresses de `C` déjà couvertes par `A ∪ B`
   restent au client 1. Jamais deux clients sur la même adresse.
3. **Le canal.** Le domaine décide : `google` (Gmail, quota 10 %), `microsoft`,
   `proton`, `autres` (ensemble = « hors Google »), `fai_fr` (orange.fr et
   wanadoo.fr, le canari), et trois canaux **exclus** de l'envoi : `fai_exclu`
   (Free, SFR, La Poste… : filtrage dur, pas de canari possible), `yahoo` et
   `apple` (iCloud) que la rampe ne touche pas.

Exemple :
    python3 shared/pool/build_pool.py
    python3 shared/pool/build_pool.py --out /tmp/pool_test.csv
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter, defaultdict
from pathlib import Path

csv.field_size_limit(10**8)

BASE = Path(__file__).resolve().parent
SRC = BASE / "sources"
OUT = BASE / "pool.csv"

# Ordre d'attribution : la première source qui porte une adresse la garde.
ORDER = ("A", "B", "C")
OWNER = {"A": "client01", "B": "client01", "C": "client02"}
KEEP_STATUS = frozenset({"VALID"})

# Canaux exclus de l'envoi (jamais tirés par la rampe, cf. ramp/ramp_6d.yaml).
EXCLUDED = frozenset({"fai_exclu", "yahoo", "apple"})

EXACT = {
    "google": {"gmail.com", "googlemail.com"},
    "proton": {"proton.me", "protonmail.com", "protonmail.ch", "pm.me"},
    "apple": {"icloud.com", "me.com", "mac.com"},
    "yahoo": {"yahoo.fr", "yahoo.com", "ymail.com", "rocketmail.com"},
    "fai_fr": {"orange.fr", "wanadoo.fr"},
    "fai_exclu": {
        "free.fr", "sfr.fr", "neuf.fr", "numericable.fr", "numericable.com",
        "club-internet.fr", "aliceadsl.fr", "noos.fr", "sfr.net", "cegetel.net",
        "sfr.com", "9online.fr", "nordnet.fr", "estvideo.fr", "bbox.fr",
        "laposte.net", "laposte.fr", "bouygestelecom.fr", "bouyguestelecom.fr",
        "libertysurf.fr", "online.fr", "infonie.fr", "sfrserviceclient.fr",
        "club.fr", "cegetel.fr",
    },
}
PREFIX = {
    "microsoft": ("outlook.", "hotmail.", "live.", "msn.", "windowslive.", "passport."),
    "yahoo": ("yahoo.",),
}

HEADER = (
    "email", "client", "source", "channel", "exclusion", "prenom", "nom",
    "cp", "ville", "departement", "statut_source", "type_source",
    "ligne_source", "quality_score", "validation_status",
)


def channel(domain: str) -> str:
    """Canal d'envoi d'un domaine (cf. EXACT / PREFIX en tête de fichier)."""
    for name, domains in EXACT.items():
        if domain in domains:
            return name
    for name, prefixes in PREFIX.items():
        if domain.startswith(prefixes):
            return name
    return "autres"


def read_source(source_id: str) -> tuple[list[dict], Counter]:
    """Lignes retenues d'une source nettoyée + compteurs de rejet."""
    path = SRC / f"{source_id}_clean.csv"
    stats: Counter = Counter()
    rows: list[dict] = []
    with open(path, newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            stats["lues"] += 1
            status = (row.get("validation_status") or "").upper()
            if status not in KEEP_STATUS:
                stats[f"rejet_{status.lower() or 'vide'}"] += 1
                continue
            if (row.get("is_disposable") or "").lower() == "true":
                stats["rejet_jetable"] += 1
                continue
            if (row.get("is_role_account") or "").lower() == "true":
                stats["rejet_generique"] += 1
                continue
            email = (row.get("normalized_email") or row.get("email") or "").strip().lower()
            if "@" not in email:
                stats["rejet_sans_email"] += 1
                continue
            domain = email.rsplit("@", 1)[1]
            name = channel(domain)
            rows.append({
                "email": email,
                "client": OWNER[source_id],
                "source": source_id,
                "channel": name,
                "exclusion": "1" if name in EXCLUDED else "",
                "prenom": row.get("prenom", ""),
                "nom": row.get("nom", ""),
                "cp": row.get("cp", ""),
                "ville": row.get("ville", ""),
                "departement": row.get("departement", ""),
                "statut_source": row.get("statut_source", ""),
                "type_source": row.get("type_source", ""),
                "ligne_source": row.get("ligne_source", ""),
                "quality_score": row.get("quality_score", ""),
                "validation_status": status,
            })
            stats["retenues"] += 1
    return rows, stats


def summarize(per_client: dict[str, Counter]) -> None:
    """Tableau client × canal, avec les agrégats que la rampe consomme."""
    for client in sorted(per_client):
        counts = per_client[client]
        google = counts["google"]
        hors_google = counts["microsoft"] + counts["proton"] + counts["autres"]
        fai = counts["fai_fr"]
        exclus = counts["fai_exclu"] + counts["yahoo"] + counts["apple"]
        total = google + hors_google + fai + exclus
        print(f"\n{client} : {total} adresses")
        print(f"  hors_google={hors_google} (microsoft={counts['microsoft']} "
              f"proton={counts['proton']} autres={counts['autres']})")
        print(f"  google={google}  fai_fr(canari)={fai}  exclus={exclus} "
              f"(fai_exclu={counts['fai_exclu']} yahoo={counts['yahoo']} apple={counts['apple']})")
        if total:
            print(f"  part Google : {google / total:.1%}")


def build(out: Path) -> int:
    seen: set[str] = set()
    keep: list[dict] = []
    per_client: dict[str, Counter] = defaultdict(Counter)

    for source_id in ORDER:
        if not (SRC / f"{source_id}_clean.csv").is_file():
            print(f"source manquante : {SRC / source_id}_clean.csv", file=sys.stderr)
            return 2
        rows, stats = read_source(source_id)
        detail = " ".join(
            f"{key}={value}" for key, value in sorted(stats.items())
            if key != "lues" and value
        )
        print(f"{source_id} ({OWNER[source_id]}) lues={stats['lues']:>7} "
              f"retenues={stats['retenues']:>7}  {detail}")
        dups = 0
        for row in rows:
            if row["email"] in seen:
                dups += 1
                continue
            seen.add(row["email"])
            keep.append(row)
            per_client[row["client"]][row["channel"]] += 1
        if dups:
            print(f"   {dups} doublon(s) — adresse laissée à la source qui l'a prise")

    keep.sort(key=lambda row: (row["client"], row["channel"], row["email"]))
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=HEADER, lineterminator="\n")
        writer.writeheader()
        writer.writerows(keep)

    summarize(per_client)
    print(f"\n{len(keep)} adresses -> {out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=OUT, help=f"pool (défaut : {OUT})")
    args = parser.parse_args(argv)
    return build(args.out.expanduser())


if __name__ == "__main__":
    raise SystemExit(main())
