#!/usr/bin/env python3
"""Contrôle de l'inventaire (`inventory/servers.local.yaml`) — P2, hors réseau.

À lancer après avoir collé les infos d'un VPS : il dit ce qui manque, ce qui
est resté au gabarit, et ce qui ne colle pas entre les champs. Rien n'est
contacté (ni SSH, ni panneau, ni DNS) : seul le fichier est lu.

Contrôles par serveur :
  - champs obligatoires présents et non vides, sans chevrons `<…>` (gabarit) ;
  - `ip` est une IPv4, `hostname` est sous le domaine (`mail.domaine.tld`),
    `ssh_host` est renseigné ;
  - `api.base` est une URL https, `api.safepath` non vide, `api.user` non vide,
    `api.password_env` nomme une variable d'environnement (avertissement si
    elle n'est pas exportée dans la session courante) ;
  - `dns.spf` contient bien `ip4:<ip>` et finit par `-all` (règle 7 : bridé,
    mais durci côté SPF), `dns.dmarc` porte un `rua=mailto:…` ;
  - `ramp` désigne un fichier existant de `ramp/`, `status` est connu,
    `started_at` est nul ou une date ISO ;
  - le stock du client suffit pour la rampe : `total_per_server * n_vps` du
    client ≤ adresses hors Google envoyables de `pool.csv` (sinon la rampe ne
    tient pas, cf. README).

USAGE :
    python3 lib/check_inventory.py                  # tout l'inventaire
    python3 lib/check_inventory.py --server vps01   # un seul VPS
    python3 lib/check_inventory.py --inventory autre.yaml
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import ipaddress
import os
import re
import sys
from collections import Counter
from pathlib import Path

import plan_6d
import simple_yaml

STATUSES = ("draft", "preflight", "warming", "active", "held")
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
CHANNEL_HORS_GOOGLE = ("microsoft", "autres", "proton")

# Champs à ne jamais laisser au gabarit (chevrons) ni vides.
REQUIRED = ("id", "client", "domain", "ip", "hostname", "ssh_host")


def is_gabarit(value: object) -> bool:
    return "<" in str(value or "")


def stock_by_client(pool: Path) -> Counter:
    """Adresses hors Google envoyables par client, lues dans `pool.csv`."""
    counts: Counter = Counter()
    if not pool.exists():
        return counts
    with open(pool, newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            if row.get("exclusion") == "1":
                continue
            if row.get("channel") in CHANNEL_HORS_GOOGLE:
                counts[row.get("client") or ""] += 1
    return counts


def check_server(srv: dict, ramps: set[str]) -> tuple[list[str], list[str]]:
    """(erreurs, avertissements) pour un serveur de l'inventaire."""
    errs: list[str] = []
    warns: list[str] = []
    sid = str(srv.get("id") or "?")
    for field in REQUIRED:
        value = str(srv.get(field) or "").strip()
        if not value or is_gabarit(value):
            errs.append(f"{field} manquant" if not value
                        else f"{field} resté au gabarit ({value})")
    ip = str(srv.get("ip") or "")
    try:
        ipaddress.IPv4Address(ip)
    except ValueError:
        errs.append(f"ip invalide ({ip!r})")
    domain = str(srv.get("domain") or "")
    host = str(srv.get("hostname") or "")
    if domain and host and not host.endswith(domain):
        errs.append(f"hostname {host} n'est pas sous le domaine {domain}")
    api = srv.get("api") or {}
    base = str(api.get("base") or "")
    safepath = str(api.get("safepath") or "")
    if not base.startswith("https://"):
        errs.append(f"api.base doit être une URL https ({base!r})")
    if not safepath or is_gabarit(safepath):
        errs.append("api.safepath manquant (chemin secret du panneau)")
    if not str(api.get("user") or "").strip():
        errs.append("api.user manquant")
    env = str(api.get("password_env") or "")
    if not env:
        errs.append("api.password_env manquant (nom de la variable)")
    elif not ENV_NAME.match(env):
        errs.append(f"api.password_env n'est pas un nom de variable ({env!r})")
    elif not os.environ.get(env):
        warns.append(f"${env} absent de cette session : "
                     f"`export {env}=…` (ou Keychain) avant --apply")
    dns = srv.get("dns") or {}
    spf = str(dns.get("spf") or "")
    if ip and f"ip4:{ip}" not in spf:
        errs.append(f"dns.spf ne contient pas ip4:{ip}")
    if spf and not spf.rstrip().endswith("-all"):
        warns.append("dns.spf ne finit pas par -all")
    if "rua=mailto:" not in str(dns.get("dmarc") or ""):
        warns.append("dns.dmarc sans adresse de rapport (rua=mailto:…)")
    if not str(dns.get("dkim_selector") or "").strip():
        warns.append("dns.dkim_selector vide (à relever à l'installation)")
    ramp = str(srv.get("ramp") or "ramp_6d")
    if ramp not in ramps:
        errs.append(f"ramp {ramp!r} inconnue (ramp/ ne la contient pas)")
    status = str(srv.get("status") or "draft")
    if status not in STATUSES:
        errs.append(f"status inconnu ({status!r}, attendu : "
                    + ", ".join(STATUSES) + ")")
    started = srv.get("started_at")
    if started:
        try:
            dt.date.fromisoformat(str(started))
        except ValueError:
            errs.append(f"started_at n'est pas une date ISO ({started!r})")
    if status == "warming" and not started:
        errs.append("status warming sans started_at (jour 1 de la rampe)")
    return errs, warns


def ramp_need(ramp_name: str) -> int | None:
    """Adresses hors Google d'une rampe complète, pour UN serveur."""
    path = plan_6d.RAMP.parent / f"{ramp_name}.yaml"
    if not path.exists():
        return None
    ramp = simple_yaml.load(path)
    days = ramp.get("days") or []
    if not days:
        return None
    return sum(int(d.get("hors_google") or 0) for d in days)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--inventory", type=Path, default=None,
                    help="inventaire à contrôler "
                         f"(défaut : {plan_6d.rel(plan_6d.INVENTORY)})")
    ap.add_argument("--server", default="", help="ne contrôler qu'un VPS")
    ap.add_argument("--pool", type=Path, default=plan_6d.POOL,
                    help="pool.csv (stock par client)")
    args = ap.parse_args(argv)

    path = args.inventory or (plan_6d.INVENTORY if plan_6d.INVENTORY.exists()
                              else plan_6d.INVENTORY_SAMPLE)
    if not path.exists():
        print(f"{path} introuvable", file=sys.stderr)
        return 1
    doc = simple_yaml.load(path)
    servers = list(doc.get("servers") or [])
    if not servers:
        print(f"{path} : aucun serveur", file=sys.stderr)
        return 1
    if args.server:
        servers = [s for s in servers if str(s.get("id")) == args.server]
        if not servers:
            print(f"--server {args.server} absent de {path.name}", file=sys.stderr)
            return 1
    ramps = {p.stem for p in plan_6d.RAMP.parent.glob("*.yaml")}

    print(f"{path} — {len(servers)} serveur(s) "
          f"({'gabarit' if path == plan_6d.INVENTORY_SAMPLE else 'local'}, "
          f"aucun accès réseau)\n")
    total_err = total_warn = 0
    for srv in servers:
        errs, warns = check_server(srv, ramps)
        total_err += len(errs)
        total_warn += len(warns)
        print(f"{srv.get('id')} ({srv.get('client')}, {srv.get('domain')}) "
              f"— {srv.get('status') or 'draft'}")
        for msg in errs:
            print(f"  ✗ {msg}")
        for msg in warns:
            print(f"  ⚠ {msg}")
        if not errs and not warns:
            print("  ✓ complet")

    stock = stock_by_client(args.pool)
    per_client: Counter = Counter(str(s.get("client") or "") for s in servers)
    if per_client:
        print("\nrampe complète par client (adresses hors Google)")
        for client, n_vps in sorted(per_client.items()):
            need = ramp_need("ramp_6d")
            avail = stock.get(client, 0)
            if need is None or not avail:
                print(f"  {client} : {n_vps} VPS — stock inconnu "
                      f"({args.pool.name} : {avail} adresses)")
                continue
            need_total = need * n_vps
            share = need_total / avail
            flag = "✓" if share <= 1 else "✗"
            print(f"  {flag} {client} : {n_vps} VPS → besoin {need_total} hors "
                  f"Google, stock {avail} ({share:.0%})")
            if share > 1:
                total_err += 1

    print(f"\n{len(servers)} serveur(s) : {total_err} erreur(s), "
          f"{total_warn} avertissement(s)")
    if total_err:
        print("→ corriger ci-dessus avant tout plan_6d.py / schedule_day.py "
              "--apply", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
