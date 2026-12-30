#!/usr/bin/env python3
"""Contrôle de conformité d'un lot day_XX.csv AVANT son envoi.

Ne modifie rien : lit, vérifie, compte, et sort en erreur (code 1) si le lot
n'est pas importable. Reprend chaque piège déjà rencontré en production :

  - BOM UTF-8        -> BillionMail répond "required column 'email' not found" ;
  - attribut vide    -> parseJSONAttributes() rend le JSON invalide, tous les
                        attributs du contact sont perdus ;
  - doublon interne  -> deux mails au même contact le même jour ;
  - adresse d'un lot antérieur (déjà contactée) ;
  - boîte morte connue (rcpt_dead.csv = sonde RCPT, bounce_dead.csv = hard) ;
  - domaine écarté par le plan : orange/wanadoo (421 refused to talk),
    voila (5.4.6 loops back), Apple/Proton/o2 (rejets de politique),
    domaines fautifs (catch-all d'un grand fournisseur).

Les lots antérieurs sont déduits du numéro (day_05 est comparé à day_01..04) :
aucune option à retenir. Les domaines écartés sont lus directement dans
generate_warmup.py (BLOCKED_DOMAINS + TYPO_DOMAINS), donc ils ne peuvent pas
diverger du plan réellement appliqué.

USAGE :
    python3 check_lot.py day_05.csv
    python3 check_lot.py day_05.csv day_06.csv      # plusieurs lots
    python3 check_lot.py batches/day_08_p01.csv     # un sous-lot découpé
"""
from __future__ import annotations

import ast
import csv
import json
import re
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLAN = HERE / "generate_warmup.py"
DEAD_FILES = (HERE / "rcpt_dead.csv", HERE / "bounce_dead.csv")
COLS = ["email", "active", "attributes"]


def plan_domains() -> tuple[set[str], set[str]]:
    """Domaines écartés du plan, lus dans generate_warmup.py (BLOCKED / TYPO)."""
    blocked: set[str] = set()
    typo: set[str] = set()
    try:
        tree = ast.parse(PLAN.read_text(encoding="utf-8"))
    except Exception:
        return blocked, typo
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        name = getattr(node.targets[0], "id", "")
        if name not in ("BLOCKED_DOMAINS", "TYPO_DOMAINS"):
            continue
        try:
            vals = ast.literal_eval(node.value)
        except Exception:
            continue
        bucket = blocked if name == "BLOCKED_DOMAINS" else typo
        bucket.update(str(v).lower() for v in vals)
    return blocked, typo


def sent_days() -> int:
    """SENT_DAYS de generate_warmup.py : au-delà, un lot est déjà parti."""
    try:
        tree = ast.parse(PLAN.read_text(encoding="utf-8"))
    except Exception:
        return 0
    for node in tree.body:
        if (isinstance(node, ast.Assign)
                and getattr(node.targets[0], "id", "") == "SENT_DAYS"):
            try:
                return int(ast.literal_eval(node.value))
            except Exception:
                return 0
    return 0


def dead_emails() -> set[str]:
    dead: set[str] = set()
    for f in DEAD_FILES:
        if not f.exists():
            continue
        with f.open(encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                e = (row.get("email") or "").strip().lower()
                if e:
                    dead.add(e)
    return dead


def day_number(path: Path) -> int:
    """Numéro du lot : day_08.csv -> 8 ; sous-lot batches/day_08_p03.csv -> 8."""
    m = re.search(r"day_(\d+)(?:_p\d+)?\.csv$", path.name)
    return int(m.group(1)) if m else 0


def emails_of(path: Path) -> set[str]:
    if not path.exists():
        return set()
    with path.open(encoding="utf-8", newline="") as fh:
        return {
            (r.get("email") or "").strip().lower()
            for r in csv.DictReader(fh)
            if (r.get("email") or "").strip()
        }


def check(path: Path, dead: set[str], blocked: set[str],
          typo: set[str], pinned: int = 0) -> tuple[list[str], list[str], dict]:
    """Retourne (anomalies bloquantes, avertissements, statistiques).

    Pour un lot DÉJÀ envoyé (numéro <= SENT_DAYS), une boîte morte ou un
    domaine écarté découvert après coup est normal : c'est un avertissement,
    pas une anomalie — le lot n'a plus à être corrigé, il informe le pool.
    """
    problems: list[str] = []
    warnings: list[str] = []
    info: dict = {}

    if not path.exists():
        return [f"{path.name} : fichier introuvable"], warnings, info

    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        problems.append("BOM UTF-8 en tête (l'en-tête devient \\ufeffemail "
                        "-> « required column 'email' not found »)")
    if b"\r\n" in raw:
        n_crlf = raw.count(b"\r\n")
        problems.append(f"{n_crlf} fin(s) de ligne CRLF "
                        "(les autres lots sont en LF)")

    # utf-8-sig : un BOM éventuel est absorbé pour que l'en-tête reste lisible
    # (l'anomalie BOM a déjà été signalée sur les octets bruts).
    with path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        header = reader.fieldnames or []
        rows = list(reader)
    if header != COLS:
        problems.append(f"en-tête {header} au lieu de {COLS}")
    if not rows:
        return problems + ["lot vide"], warnings, info

    emails = [(r.get("email") or "").strip().lower() for r in rows]
    for e in emails:
        if not e or "@" not in e:
            problems.append(f"adresse invalide : {e!r}")
            break
    if any((r.get("active") or "").strip() != "1" for r in rows):
        problems.append("colonne active : valeur autre que 1 (contact non abonné)")

    dups = [e for e, n in Counter(emails).items() if n > 1]
    if dups:
        problems.append(f"doublon(s) interne(s) : {dups[:5]}")

    empty_attr = []
    for r in rows:
        try:
            obj = json.loads(r.get("attributes") or "{}")
        except Exception:
            empty_attr.append((r.get("email"), "JSON illisible"))
            continue
        if not isinstance(obj, dict) or not obj:
            empty_attr.append((r.get("email"), "attributs absents"))
        elif any(v == "" for v in obj.values()):
            empty_attr.append((r.get("email"), "valeur vide"))
    if empty_attr:
        problems.append(f"attributs inutilisables : {empty_attr[:5]}")

    n = day_number(path)
    already_sent = 0 < n <= pinned
    uniq = set(emails)
    info["envoye"] = already_sent
    flag = warnings.append if already_sent else problems.append
    if dead & uniq:
        flag(f"boîte(s) morte(s) connue(s) : {sorted(dead & uniq)[:5]}")
    doms = {e.split("@")[-1] for e in uniq}
    hit = sorted(d for d in doms
                 if d in blocked or any(d.endswith("." + b) for b in blocked))
    if hit:
        flag(f"domaine(s) écarté(s) par le plan : {hit}")
    if typo & {e.split("@")[-1] for e in uniq}:
        hit = sorted(typo & {e.split("@")[-1] for e in uniq})
        flag(f"domaine(s) fautif(s) (catch-all) : {hit}")

    # Débit : un lot non découpé part en une rafale -> Gmail rate-limite
    # (4.7.28 dès 87 messages le 11/12) puis classe le domaine (5.7.1 le 15/12).
    if not already_sent and not re.search(r"_p\d+\.csv$", path.name) and len(rows) > 80:
        warnings.append(
            f"{len(rows)} adresses en un seul import : étaler sur la journée "
            f"avec `python3 split_batch.py {path.name}`")

    # Chevauchement avec un lot antérieur : erreur même sur un lot envoyé.
    earlier: set[str] = set()
    for d in range(1, n):
        earlier |= emails_of(HERE / f"day_{d:02d}.csv")
    if earlier & uniq:
        both = sorted(earlier & uniq)
        problems.append(f"{len(both)} adresse(s) déjà contactée(s) "
                        f"(day_01..day_{n - 1:02d}) : {both[:5]}")

    prov, dom = Counter(), Counter()
    for r in rows:
        try:
            prov[json.loads(r.get("attributes") or "{}").get("provider", "?")] += 1
        except Exception:
            prov["?"] += 1
        dom[r["email"].split("@")[-1].lower()] += 1
    info["lignes"] = len(rows)
    info["providers"] = dict(prov)
    info["top_domaines"] = dom.most_common(6)
    return problems, warnings, info


def main() -> int:
    import sys

    if len(sys.argv) < 2:
        print(__doc__.strip().split("USAGE :", 1)[1].strip())
        return 2

    dead = dead_emails()
    blocked, typo = plan_domains()
    pinned = sent_days()
    print(f"référentiels : {len(blocked)} domaines écartés, {len(typo)} fautifs, "
          f"{len(dead)} boîtes mortes | SENT_DAYS = {pinned}")

    rc = 0
    for arg in sys.argv[1:]:
        path = Path(arg) if Path(arg).is_absolute() else HERE / arg
        problems, warnings, info = check(path, dead, blocked, typo, pinned)
        print(f"\n=== {path.name} ===")
        if info:
            print(f"  {info['lignes']} adresses | {info['providers']}")
            print(f"  domaines : {info['top_domaines']}")
        for w in warnings:
            tail = "  (lot déjà envoyé : informatif)" if info.get("envoye") else ""
            print(f"  ⚠ {w}{tail}")
        if problems:
            rc = 1
            for p in problems:
                print(f"  ✗ {p}")
        elif not warnings:
            print("  ✓ conforme : importable et prêt pour la sonde / l'envoi")
        elif info.get("envoye"):
            print("  ✓ format conforme (les ⚠ ne concernent plus ce lot)")
        else:
            print("  ✓ format conforme, mais traiter les ⚠ avant l'envoi")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
