#!/usr/bin/env python3
"""Stats multi-serveurs : % hard par canal, lus dans state/gates.json.

Chaque soir, `gate_evening.py --commit` inscrit dans `state/gates.json` les
compteurs du jour, canal par canal (`history[]`). Cette vue les cumule pour la
flotte — aucun journal n'est relu ici, tout vient de l'état du soir :

  - en tête, le classement des canaux par % hard cumulé (toutes journées, tous
    serveurs confondus) : c'est lui qui dit quel canal coûte le plus cher ;
  - puis, serveur par serveur : dernier jour évalué, verdict du serveur, et
    par canal le volume cumulé, le hard cumulé, le % hard et le dernier
    verdict.

Convention de calcul (celle de gate_evening.py) : % hard = hard (5.1.x) /
volume du canal. Un 4.x n'est jamais un rebond, un 5.7.x est du `policy` (il
accuse l'IP expéditrice, pas la boîte) et ne pèse donc pas sur le taux.

USAGE :
    python3 stats_all.py                    # tous les serveurs de l'état
    python3 stats_all.py --server vps01
    python3 stats_all.py --state autre.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import gate_evening
import plan_6d

STATE = gate_evening.STATE
ICON = gate_evening.ICON


def num(value: object) -> int:
    """Compteur éventuellement absent (`{"verdict": "freeze"}`) -> 0."""
    return int(value or 0)


def rate(hard: int, volume: int) -> float:
    return hard / volume if volume else 0.0


def channel_totals(entry: dict) -> dict[str, dict]:
    """Cumul par canal d'un serveur, d'après `history[]`."""
    out: dict[str, dict] = {}
    for day in entry.get("history") or []:
        for name, ch in (day.get("channels") or {}).items():
            acc = out.setdefault(name, {"days": 0, "volume": 0, "hard": 0,
                                        "policy": 0, "last_day": 0,
                                        "last_verdict": "?"})
            acc["days"] += 1
            for field in ("volume", "hard", "policy"):
                acc[field] += num(ch.get(field))
            day_no = int(day.get("day") or 0)
            if day_no >= acc["last_day"]:
                acc["last_day"] = day_no
                acc["last_verdict"] = str(ch.get("verdict") or "?")
    return out


def fleet_totals(servers: dict[str, dict]) -> dict[str, dict]:
    """Cumul par canal sur tous les serveurs (`servers` = ceux qui l'ont vu)."""
    out: dict[str, dict] = {}
    for server_id, entry in servers.items():
        for name, acc in channel_totals(entry).items():
            row = out.setdefault(name, {"volume": 0, "hard": 0, "policy": 0,
                                        "servers": set()})
            row["volume"] += acc["volume"]
            row["hard"] += acc["hard"]
            row["policy"] += acc["policy"]
            row["servers"].add(server_id)
    return out


def print_fleet(fleet: dict[str, dict]) -> None:
    print("canaux — cumul flotte")
    print(f"  {'canal':<14}{'hard':>7}{'volume':>9}{'% hard':>9}"
          f"{'policy':>8}{'serveurs':>10}")
    for name, row in sorted(
            fleet.items(),
            key=lambda kv: (-rate(kv[1]["hard"], kv[1]["volume"]),
                            -kv[1]["hard"], kv[0])):
        print(f"  {name:<14}{row['hard']:>7}{row['volume']:>9}"
              f"{rate(row['hard'], row['volume']):>9.2%}"
              f"{row['policy']:>8}{len(row['servers']):>10}")


def print_server(server_id: str, entry: dict) -> None:
    views = len(entry.get("history") or [])
    status = str(entry.get("server_status") or "?")
    print(f"\n{server_id} — dernier jour J{entry.get('day')} "
          f"(envoi du {entry.get('send_date', '?')}), serveur : "
          f"{ICON.get(status, '·')} {status} ({views} évaluation(s))")
    totals = channel_totals(entry)
    if not totals:
        print("  aucun compteur historisé (état écrit avant P3 : relancer "
              "gate_evening.py --commit)")
        return
    print(f"  {'canal':<14}{'jours':>6}{'volume':>8}{'hard':>7}{'% hard':>9}"
          f"{'policy':>8}   dernier")
    for name, acc in sorted(totals.items(),
                            key=lambda kv: (-rate(kv[1]["hard"],
                                                  kv[1]["volume"]), kv[0])):
        print(f"  {name:<14}{acc['days']:>6}{acc['volume']:>8}{acc['hard']:>7}"
              f"{rate(acc['hard'], acc['volume']):>9.2%}"
              f"{acc['policy']:>8}   "
              f"{ICON.get(acc['last_verdict'], '·')} {acc['last_verdict']} "
              f"(J{acc['last_day']})")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--state", type=Path, default=STATE,
                    help="verdicts du contrôle du soir "
                         f"(défaut : {plan_6d.rel(STATE)})")
    ap.add_argument("--server", default="",
                    help="restreindre à un serveur (vps01…)")
    args = ap.parse_args(argv)

    if not args.state.exists():
        print(f"{args.state} absent : lancer d'abord "
              "lib/gate_evening.py <vps> <jour> --commit", file=sys.stderr)
        return 1
    try:
        doc = json.loads(args.state.read_text(encoding="utf-8"))
    except ValueError:
        print(f"{args.state} illisible (JSON invalide)", file=sys.stderr)
        return 1
    servers = dict(doc.get("servers") or {})
    if args.server:
        servers = {k: v for k, v in servers.items() if k == args.server}
    if not servers:
        print("aucun serveur " + (f"{args.server!r} " if args.server else "")
              + f"dans {args.state.name} : lancer d'abord "
              "lib/gate_evening.py <vps> <jour> --commit", file=sys.stderr)
        return 1

    views = sum(len(e.get("history") or []) for e in servers.values())
    print(f"{plan_6d.rel(args.state)} — {len(servers)} serveur(s), "
          f"{views} évaluation(s)\n")
    print_fleet(fleet_totals(servers))
    for server_id, entry in sorted(servers.items()):
        print_server(server_id, entry)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
