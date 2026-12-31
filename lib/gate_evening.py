#!/usr/bin/env python3
"""Contrôle du soir (P5) : taux par canal, verdict de gel, état pour plan_6d.

Le soir, une fois le maillog rapatrié (`fetch_bounces.sh`), on confronte le lot
envoyé aux lignes DSN du journal, **canal par canal** :

  * `hard`   = boîte inexistante (5.1.x, 5.5.0, « user unknown ») : le seul
    taux qui autorise une conclusion (cf. analyze_bounces.py) ;
  * `policy` = refus de politique/réputation (5.7.x) : il accuse NOTRE IP, pas
    la boîte. Un seul `5.7.1` = coupure du canal (`gates.block_policy: stop`) ;
  * `soft`   = 4.x (deferred, quota, rate-limit) : jamais un rebond.

Les seuils ne sont PAS ici : ils sont lus dans `ramp/ramp_6d.yaml` (`gates`).
Verdicts, du plus grave au moins grave : `stop` (arrêt du canal), `freeze`
(gel du canal), `no_growth` (plus aucune augmentation), `ok`, et `n/a`
(« non évalué ») quand le canal a moins de `gates.min_sample` envois — un taux
n'a alors pas de sens ; un 5.7.1 reste un signal absolu.

`--commit` écrit `state/gates.json` ; `lib/plan_6d.py` le relit le lendemain :
un canal `freeze`/`stop` sort du lot, un canal `no_growth` est plafonné au
volume de la veille.

USAGE :
    python3 lib/gate_evening.py vps01 3                  # simulation
    python3 lib/gate_evening.py vps01 3 --commit         # state/gates.json
    python3 lib/gate_evening.py vps01 3 --log lib/maillogs/vps01.txt
    python3 lib/gate_evening.py vps01 3 --date 2027-01-05
    python3 lib/gate_evening.py vps01 3 --complaints 2 --dnsbl listed
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import sys
from pathlib import Path

import analyze_bounces as ab
import parse_postfix_bounce as ppb
import plan_6d
import simple_yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RAMP = ROOT / "ramp" / "ramp_6d.yaml"
LOTS = ROOT / "lots"
STATE = ROOT / "state" / "gates.json"
LOGDIR = HERE / "maillogs"
DEFAULT_LOG = HERE / "maillog.txt"

OK, NO_GROWTH, FREEZE, STOP, UNKNOWN = "ok", "no_growth", "freeze", "stop", "n/a"
RANK = {OK: 0, UNKNOWN: 0, NO_GROWTH: 1, FREEZE: 2, STOP: 3}
NO_CHANNEL = "?"                      # ligne du lot sans `attributes.provider`
# Champs conservés dans `history[]` pour le cumul multi-serveurs (stats_all.py).
HISTORY_FIELDS = ("verdict", "volume", "seen", "sent", "hard", "policy",
                  "deferred", "soft", "blocked_571", "rate_428")


def channel_lookup(ramp: dict) -> dict[str, str]:
    """`provider` (tel qu'écrit dans le lot) -> canal de la rampe."""
    lookup: dict[str, str] = {}
    for name, providers in plan_6d.channels_of(ramp).items():
        for prov in providers:
            lookup[prov.lower()] = name
    # Le lot porte le libellé (`Google`, `Microsoft`…) et non la clé du pool :
    # on ajoute la même correspondance en minuscules. `fai_fr` -> `fai_fr`,
    # `google` -> `gmail`, `microsoft`/`autres`/`proton` -> `hors_google` :
    # les verdicts sont rendus PAR CANAL, comme les seuils de la rampe.
    for prov, label in plan_6d.PROVIDER_LABEL.items():
        if prov in lookup:
            lookup[label.lower()] = lookup[prov]
    return lookup


def load_lot(path: Path, lookup: dict[str, str]
             ) -> tuple[dict[str, str], dict[str, int], int]:
    """Adresse -> canal, volume par canal, et lignes sans canal identifiable."""
    adresses: dict[str, str] = {}
    volumes: dict[str, int] = {}
    unknown = 0
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            email = (row.get("email") or "").strip().lower()
            if not email:
                continue
            try:
                prov = str(json.loads(row.get("attributes") or "{}")
                           .get("provider") or "")
            except ValueError:
                prov = ""
            channel = lookup.get(prov.strip().lower(), NO_CHANNEL)
            if channel == NO_CHANNEL:
                unknown += 1
            else:
                volumes[channel] = volumes.get(channel, 0) + 1
            adresses[email] = channel
    return adresses, volumes, unknown


def scan_log(log: Path, send_date: str) -> dict[str, tuple[str, str, str]]:
    """Adresse -> (status, dsn, description) de la ligne la plus récente du jour.

    On ne garde que les lignes du jour d'envoi (`heure[:10]`) : le maillog
    rapatrié couvre plusieurs jours et un `deferred` d'hier ne doit pas peser
    sur le taux d'aujourd'hui.
    """
    records = ppb.parse_log(log.read_text(encoding="utf-8", errors="replace"),
                            dt.datetime.now(), None, None)
    best: dict[str, tuple[str, str, str, str]] = {}
    for rec in records:
        if rec["heure"][:10] != send_date:
            continue
        email = rec["recipient"].strip().lower()
        cur = best.get(email)
        if cur is None or rec["heure"] >= cur[0]:
            best[email] = (rec["heure"], rec["status"], rec["dsn"],
                           rec["description"])
    return {e: (s, d, desc) for e, (_, s, d, desc) in best.items()}


def kind_of(status: str, dsn: str, desc: str) -> str:
    """sent | deferred | hard | policy | soft | unclassified (analyze_bounces)."""
    if status == "sent":
        return "sent"
    if status == "deferred":
        return "deferred"
    return ab.classify({"dsn": dsn, "desc": desc, "status": status})


def evaluate(adresses: dict[str, str], volumes: dict[str, int],
             seen: dict[str, tuple[str, str, str]], gates: dict,
             complaints: int | None = None,
             dnsbl: str | None = None) -> dict[str, dict]:
    """Compte par canal, puis verdict — les seuils viennent de `gates:`."""
    stats: dict[str, dict] = {
        name: {"volume": n, "seen": 0, "sent": 0, "deferred": 0, "hard": 0,
               "policy": 0, "soft": 0, "unclassified": 0, "blocked_571": 0,
               "rate_428": 0}
        for name, n in volumes.items()}
    for email, channel in adresses.items():
        got = seen.get(email)
        if got is None or channel not in stats:
            continue
        status, dsn, desc = got
        bucket = stats[channel]
        bucket["seen"] += 1
        kind = kind_of(status, dsn, desc)
        key = {"sent": "sent", "deferred": "deferred", "hard": "hard",
               "policy": "policy", "soft": "soft"}.get(kind, "unclassified")
        bucket[key] += 1
        if dsn.startswith("5.7.1"):
            bucket["blocked_571"] += 1
        if dsn == "4.7.28":
            bucket["rate_428"] += 1

    min_sample = int(gates.get("min_sample", 50))
    hard_freeze = float(gates["hard_rate_freeze"])
    hard_stop = float(gates["hard_rate_stop"])
    complaint_stop = float(gates.get("complaint_rate_stop", 0.001))
    block = STOP if str(gates.get("block_policy", "stop")).lower() == "stop" \
        else FREEZE

    for st in stats.values():
        n = st["volume"]
        st["hard_rate"] = st["hard"] / n if n else 0.0
        st["sample_ok"] = n >= min_sample
        st["complaint_rate"] = (complaints / n
                                if complaints is not None and n else None)
        cands: list[tuple[str, str]] = []
        if dnsbl == "listed":
            cands.append((FREEZE, "DNSBL : serveur listé -> gel (gates.dnsbl)"))
        if st["blocked_571"]:
            cands.append((block, f"{st['blocked_571']} DSN 5.7.1 -> coupure "
                                 "du canal + sonde J+7 (gates.block_policy)"))
        if st["sample_ok"]:
            if st["hard_rate"] > hard_stop:
                cands.append((STOP, f"hard {st['hard_rate']:.1%} > "
                                    f"{hard_stop:.0%} (gates.hard_rate_stop)"))
            elif st["hard_rate"] > hard_freeze:
                cands.append((FREEZE, f"hard {st['hard_rate']:.1%} > "
                                      f"{hard_freeze:.0%} "
                                      "(gates.hard_rate_freeze)"))
            if (complaints is not None and n
                    and complaints / n > complaint_stop):
                cands.append((STOP, f"plaintes {complaints / n:.2%} > "
                                    f"{complaint_stop:.1%} "
                                    "(gates.complaint_rate_stop)"))
        if st["rate_428"]:
            cands.append((NO_GROWTH, f"{st['rate_428']} DSN 4.7.28 -> plus "
                                     "aucune augmentation"))
        verdict = max((v for v, _ in cands), key=lambda v: RANK[v], default=OK)
        st["verdict"] = (UNKNOWN if verdict == OK and not st["sample_ok"]
                         else verdict)
        st["reasons"] = [m for v, m in cands if RANK[v] == RANK[verdict]]
    return stats


def server_verdict(stats: dict[str, dict]) -> str:
    """Verdict du serveur = le plus grave de ses canaux (`ok` si aucun)."""
    return max((st["verdict"] for st in stats.values()),
               key=lambda v: RANK[v], default=OK)


def write_state(server_id: str, day: int, send_date: str, log: Path,
                stats: dict[str, dict], status: str) -> None:
    """Écrit `state/gates.json` (atomique ; historique par serveur)."""
    doc: dict = {"version": 1, "servers": {}}
    if STATE.exists():
        doc = json.loads(STATE.read_text(encoding="utf-8"))
    servers = doc.setdefault("servers", {})
    prev = servers.get(server_id) or {}
    history = [h for h in prev.get("history", []) if h.get("day") != day]
    history.append({"day": day, "send_date": send_date,
                    "verdicts": {k: v["verdict"] for k, v in stats.items()},
                    # Compteurs du jour : stats_all.py (P3) cumule le % hard
                    # par canal sur toute la flotte à partir d'ici.
                    "channels": {k: {f: v.get(f) for f in HISTORY_FIELDS}
                                 for k, v in stats.items()}})
    history.sort(key=lambda h: h["day"])
    servers[server_id] = {
        "evaluated_at": dt.datetime.now().replace(microsecond=0).isoformat(),
        "day": day, "send_date": send_date, "log": plan_6d.rel(log),
        "server_status": status, "channels": stats, "history": history,
    }
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    tmp.replace(STATE)


ICON = {OK: "✓", NO_GROWTH: "⚠", FREEZE: "⚠", STOP: "✗", UNKNOWN: "·"}


def report(server_id: str, day: int, send_date: str, log: Path,
           stats: dict[str, dict], unknown_rows: int) -> None:
    """Tableau par canal, puis motifs des verdicts non `ok`."""
    print(f"{server_id} — jour {day} — envoi du {send_date} — "
          f"journal {plan_6d.rel(log)}")
    print(f"  {'canal':<14}{'lot':>6}{'vus':>6}{'sent':>6}{'diff':>6}"
          f"{'hard':>6}{'policy':>7}{'taux hard':>11}   verdict")
    for name, st in stats.items():
        label = st["verdict"]
        if st["verdict"] == UNKNOWN:
            label = f"non évalué (< {st.get('min_sample', '?')})"
        print(f"  {name:<14}{st['volume']:>6}{st['seen']:>6}{st['sent']:>6}"
              f"{st['deferred'] + st['soft']:>6}{st['hard']:>6}"
              f"{st['policy']:>7}{st['hard_rate']:>10.2%}   "
              f"{ICON.get(st['verdict'], '·')} {label}")
    if unknown_rows:
        print(f"  ⚠ {unknown_rows} ligne(s) du lot sans canal identifiable "
              "(attribut provider absent) : hors contrôle", file=sys.stderr)
    for name, st in stats.items():
        for reason in st.get("reasons", []):
            print(f"  {ICON.get(st['verdict'], '·')} {name} "
                  f"({st['verdict'].upper()}) : {reason}")
    absent = [n for n, st in stats.items() if st["seen"] == 0]
    if absent:
        print(f"  ⚠ aucun envoi vu dans le journal pour : {', '.join(absent)} "
              "(lot pas encore parti, ou fetch à refaire)", file=sys.stderr)


def resolve_log(server_id: str, forced: Path | None) -> Path | None:
    """Journal du serveur : `--log`, sinon lib/maillogs/<vps>.txt, sinon
    lib/maillog.txt (ouverture mono-serveur du pilote)."""
    if forced:
        return forced if forced.exists() else None
    per_vps = LOGDIR / f"{server_id}.txt"
    if per_vps.exists():
        return per_vps
    return DEFAULT_LOG if DEFAULT_LOG.exists() else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Contrôle du soir : taux par canal et verdict de gel")
    parser.add_argument("server", help="identifiant du VPS (vps01…)")
    parser.add_argument("day", type=int, help="jour de la rampe (1..6)")
    parser.add_argument("--log", type=Path, default=None,
                        help="maillog Postfix (défaut : lib/maillogs/<vps>.txt,"
                             " puis lib/maillog.txt)")
    parser.add_argument("--date", default=None,
                        help="date d'envoi AAAA-MM-JJ (défaut : aujourd'hui)")
    parser.add_argument("--lot", type=Path, default=None,
                        help="lot envoyé (défaut : lots/<vps>_j<N>.csv)")
    parser.add_argument("--complaints", type=int, default=None,
                        help="plaintes reçues le jour J "
                             "(gates.complaint_rate_stop)")
    parser.add_argument("--dnsbl", choices=("clean", "listed"), default=None,
                        help="présence sur une liste noire (gates.dnsbl)")
    parser.add_argument("--commit", action="store_true",
                        help="écrit state/gates.json (sinon simulation)")
    args = parser.parse_args(argv)

    if args.day < 1:
        print("jour invalide", file=sys.stderr)
        return 2
    ramp = simple_yaml.load(RAMP)
    servers, _ = plan_6d.load_inventory()
    if not any(s.get("id") == args.server for s in servers):
        print(f"serveur inconnu : {args.server}", file=sys.stderr)
        return 2
    log = resolve_log(args.server, args.log)
    if log is None:
        print("maillog introuvable : ./lib/fetch_bounces.sh root@<ip> "
              f"maillogs/{args.server}.txt", file=sys.stderr)
        return 1
    lot = args.lot or LOTS / f"{args.server}_j{args.day}.csv"
    if not lot.exists():
        print(f"lot introuvable : {plan_6d.rel(lot)}", file=sys.stderr)
        return 1
    send_date = args.date or dt.date.today().isoformat()

    lookup = channel_lookup(ramp)
    adresses, volumes, unknown = load_lot(lot, lookup)
    if not volumes:
        print("aucun canal identifiable dans le lot", file=sys.stderr)
        return 1
    gates = ramp.get("gates") or {}
    seen = scan_log(log, send_date)
    stats = evaluate(adresses, volumes, seen, gates, args.complaints,
                     args.dnsbl)
    for st in stats.values():
        st["min_sample"] = int(gates.get("min_sample", 50))
    status = server_verdict(stats)
    report(args.server, args.day, send_date, log, stats, unknown)
    print(f"  serveur : {status}")
    if args.commit:
        write_state(args.server, args.day, send_date, log, stats, status)
        print(f"  écrit : {plan_6d.rel(STATE)} ({args.server}, jour "
              f"{args.day})")
    else:
        print("  (simulation — relancer avec --commit pour écrire "
              f"{plan_6d.rel(STATE)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
