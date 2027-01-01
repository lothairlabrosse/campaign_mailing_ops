#!/usr/bin/env python3
"""Tests de gate_evening.py et du bouclage vers plan_6d.py — tout en /tmp.

Lancement :  python3 lib/test_gate_evening.py   (aucun droit, aucun réseau)

Le pool est synthétique et l'inventaire est un fichier temporaire (`vps01`
sert `client01`) : le test ne lit ni `shared/pool/pool.csv` ni
`inventory/servers.local.yaml`, et n'écrit jamais dans le dépôt (`lots/`,
`state/`, `claims.csv` sont redirigés vers un dossier temporaire, supprimé à
la fin). L'inventaire n'est pas pris dans `servers.sample.yaml` : le gabarit
peut changer d'affectation (quel client a `vps01`) sans casser ce test.

Couvre :
  1. seuils lus dans `gates:` : hard > 2 % -> freeze, > 5 % -> stop
  2. ce qui ne compte pas : 4.x (deferred), 5.7.x (policy), 4.7.28 (rate-limit)
  3. 5.7.1 : coupure absolue, AVANT le `min_sample` (canari FAI_FR, 30 envois)
  4. entrées manuelles : `--complaints`, `--dnsbl listed` (tout gelé)
  5. chaîne complète : lot J3 + maillog -> state/gates.json -> plan J4
  6. plan_6d : J+1 seulement, gel total -> rc 3, no_growth, Gmail re-plafonné
  7. stats_all : compteurs historisés dans gates.json, % hard par canal
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate_evening as ge  # noqa: E402
import plan_6d  # noqa: E402
import simple_yaml  # noqa: E402
import stats_all  # noqa: E402

RAMP = Path(__file__).resolve().parent.parent / "ramp" / "ramp_6d.yaml"
DAY = "2026-12-31"
RAMP_GATES = simple_yaml.load(RAMP)["gates"]

# Volumes du pool synthétique par `channel` (pool.csv), client01.
POOL_MIX = {"microsoft": 1800, "autres": 400, "proton": 400, "google": 1500,
            "fai_fr": 800}

# Inventaire de test : `vps01` sert `client01`, comme le pool synthétique.
# (Le gabarit versionné affecte vps01 à client02 — ne pas en dépendre.)
INVENTAIRE_TEST = """\
version: 1
servers:
  - id: vps01
    client: client01
    domain: exemple-test.tld
"""


def build_pool(path: Path) -> None:
    """pool.csv minimal : mêmes colonnes utiles que shared/pool/build_pool.py."""
    with path.open("w", newline="", encoding="utf-8") as handle:
        out = csv.writer(handle)
        out.writerow(["email", "client", "exclusion", "channel", "prenom",
                      "source"])
        for channel, n in POOL_MIX.items():
            for i in range(n):
                out.writerow([f"{channel}{i:04d}@exemple-pool.tld", "client01",
                              "0", channel, "Test", "A"])
        # Un contact de l'autre client : il ne doit jamais sortir dans un lot.
        out.writerow(["autre-client@exemple-pool.tld", "client02", "0",
                      "google", "Test", "C"])


def mail(email: str, dsn: str, status: str, rest: str = "") -> str:
    """Ligne Postfix ISO 8601, au format attendu par parse_postfix_bounce."""
    return (f"{DAY}T09:00:00.123456+01:00 mx postfix/smtp[123]: ABC123: "
            f"to=<{email}>, relay=x[1.2.3.4]:25, delay=1.2, "
            f"delays=0.1/0/0/1.1, dsn={dsn}, status={status} {rest}")


def case(**kw):
    """Verdicts d'un `evaluate()` sur des canaux J3 (690 / 80 / 30 envois)."""
    hg_hard = kw.get("hg_hard", 0)
    hg_428 = kw.get("hg_428", 0)
    gm_hard = kw.get("gm_hard", 0)
    fai_571 = kw.get("fai_571", 0)
    n_hg, n_gm, n_fai = kw.get("n_hg", 690), kw.get("n_gm", 80), \
        kw.get("n_fai", 30)
    adresses: dict[str, str] = {}
    volumes: dict[str, int] = {}
    seen: dict[str, tuple[str, str, str]] = {}
    for i in range(n_hg):
        e = f"hg{i}@exemple.tld"
        adresses[e] = "hors_google"
        volumes["hors_google"] = volumes.get("hors_google", 0) + 1
        if i < hg_hard:
            seen[e] = ("bounced", "5.1.1", "550 5.1.1 User unknown")
        elif i < hg_hard + hg_428:
            seen[e] = ("deferred", "4.7.28", "421 4.7.28 unusual rate")
        elif i == n_hg - 1:                       # 1 deferred simple : 4.x
            seen[e] = ("deferred", "4.4.1", "connection timed out")
        elif i == n_hg - 2:                       # 1 refus de politique 5.7.2
            seen[e] = ("bounced", "5.7.2", "550 5.7.2 blocked")
        else:
            seen[e] = ("sent", "2.0.0", "")
    for i in range(n_gm):
        e = f"gm{i}@exemple.tld"
        adresses[e] = "gmail"
        volumes["gmail"] = volumes.get("gmail", 0) + 1
        seen[e] = (("bounced", "5.1.1", "550 5.1.1 User unknown") if i < gm_hard
                   else ("sent", "2.0.0", ""))
    for i in range(n_fai):
        e = f"fai{i}@exemple.tld"
        adresses[e] = "fai_fr"
        volumes["fai_fr"] = volumes.get("fai_fr", 0) + 1
        seen[e] = (("bounced", "5.7.1", "550 5.7.1 blocked") if i < fai_571
                   else ("sent", "2.0.0", ""))
    stats = ge.evaluate(adresses, volumes, seen, RAMP_GATES,
                        kw.get("complaints"), kw.get("dnsbl"))
    return {k: v["verdict"] for k, v in stats.items()}, stats


def quiet(func, argv: list[str]) -> tuple[int, str, str]:
    """Lance une CLI en capturant stdout/stderr -> (code retour, out, err)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = func(argv)
    return rc, out.getvalue(), err.getvalue()


def main() -> int:
    ko = 0

    def check(label: str, cond: bool, detail: object = "") -> None:
        nonlocal ko
        print(f"  {'OK ' if cond else 'KO '} {label}"
              + (f"  [{detail}]" if detail != "" and not cond else ""))
        if not cond:
            ko += 1

    tmp = Path(tempfile.mkdtemp(prefix="gate_test_"))
    # Tout est redirigé vers le dossier temporaire : le dépôt n'est pas touché.
    plan_6d.LOTS = tmp / "lots"
    plan_6d.CLAIMS = tmp / "claims.csv"
    plan_6d.STATE = tmp / "state" / "gates.json"
    plan_6d.POOL = tmp / "pool.csv"
    plan_6d.INVENTORY = tmp / "servers.local.yaml"
    plan_6d.INVENTORY.write_text(INVENTAIRE_TEST, encoding="utf-8")
    ge.LOTS = plan_6d.LOTS
    ge.STATE = plan_6d.STATE
    build_pool(plan_6d.POOL)

    print("1. seuils de `gates:` — hard > 2 % gelé, > 5 % arrêté")
    v, st = case(hg_hard=20)                     # 20/690 = 2,9 %
    check("hard 20/690 = 2,9 % -> freeze", v["hors_google"] == "freeze", v)
    check("taux = hard / volume du canal",
          st["hors_google"]["hard_rate"] == 20 / 690, st["hors_google"])
    v, _ = case(hg_hard=13)                      # 13/690 = 1,9 %
    check("hard 13/690 = 1,9 % -> ok (sous le seuil)",
          v["hors_google"] == "ok", v)
    v, _ = case(hg_hard=40)                      # 40/690 = 5,8 %
    check("hard 40/690 = 5,8 % -> stop", v["hors_google"] == "stop", v)
    v, _ = case(gm_hard=2)                       # 2/80 = 2,5 %
    check("hard 2/80 = 2,5 % -> freeze (canal gmail)", v["gmail"] == "freeze",
          v)

    print("\n2. ce qui ne compte pas dans le taux")
    _, st = case()
    hg = st["hors_google"]
    check("4.x deferred : hors du taux", hg["deferred"] == 1 and hg["hard"] == 0,
          hg)
    check("5.7.2 (policy) : hors du taux", hg["policy"] == 1, hg)
    v, _ = case(hg_hard=20, hg_428=3)
    check("freeze l'emporte sur no_growth", v["hors_google"] == "freeze", v)
    v, st = case(hg_428=3)
    check("4.7.28 -> no_growth", v["hors_google"] == "no_growth", st)

    print("\n3. 5.7.1 — coupure absolue, avant le `min_sample`")
    v, st = case(fai_571=1)                      # canari : 30 envois < 50
    check("1 x 5.7.1 sur 30 envois -> stop", v["fai_fr"] == "stop", st)
    v, st = case()                               # 30 envois, aucun signal
    check("canari sans signal -> n/a (moins de 50 envois)",
          v["fai_fr"] == "n/a", st)
    check("aucun motif ne compte pour n/a", st["fai_fr"]["reasons"] == [],
          st["fai_fr"])

    print("\n4. entrées manuelles — plaintes et DNSBL")
    v, _ = case(complaints=1)                    # 1/690 = 0,14 % > 0,1 %
    check("1 plainte sur 690 -> stop", v["hors_google"] == "stop", v)
    v, _ = case(complaints=0)
    check("0 plainte -> ok", v["hors_google"] == "ok", v)
    v, _ = case(dnsbl="listed")
    check("dnsbl listed -> tous les canaux gelés",
          set(v.values()) == {"freeze"}, v)
    v, _ = case(dnsbl="clean")
    check("dnsbl clean -> tout sain",
          v == {"hors_google": "ok", "gmail": "ok", "fai_fr": "n/a"}, v)

    try:
        _chain(plan_6d, ge, tmp, check)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\nRÉSULTAT :", "TOUS LES TESTS PASSENT" if ko == 0
          else f"{ko} ÉCHEC(S)")
    return 1 if ko else 0


def _chain(plan, ge, tmp: Path, check) -> None:
    """Sections 5 et 6 : lot J3 + maillog -> gates.json -> plan J4."""
    print("\n5. chaîne complète — lot J3, maillog, contrôle du soir")
    rc, out, err = quiet(plan.main, ["vps01", "3", "--commit"])
    check("plan J3 --commit : rc 0", rc == 0, err)
    lot = plan.LOTS / "vps01_j3.csv"
    rows = list(csv.DictReader(lot.open(encoding="utf-8")))
    check("lot J3 : 800 lignes", len(rows) == 800, len(rows))
    by: dict[str, list[str]] = {}
    for row in rows:
        prov = json.loads(row["attributes"])["provider"]
        by.setdefault(prov, []).append(row["email"])
    gmail = by.get("Google", [])
    hg = by.get("Microsoft", []) + by.get("Proton", []) + by.get("Autres", [])
    fai = by.get("FAI_FR", [])
    check("lot J3 : 690 hors Google, 80 Gmail, 30 FAI_FR",
          (len(hg), len(gmail), len(fai)) == (690, 80, 30),
          (len(hg), len(gmail), len(fai)))
    check("aucune adresse de l'autre client dans le lot",
          "autre-client@exemple-pool.tld" not in {r["email"] for r in rows})
    claims = list(csv.DictReader(plan.CLAIMS.open(encoding="utf-8")))
    check("claims.csv : 800 réclamations", len(claims) == 800, len(claims))

    lines: list[str] = []
    for e in hg[5:]:
        lines.append(mail(e, "2.0.0", "sent", "(250 2.0.0 OK)"))
    for e in hg[:5]:                             # 5/690 = 0,7 % -> ok
        lines.append(mail(e, "5.1.1", "bounced",
                          "(host x said: 550 5.1.1 User unknown)"))
    for e in gmail[6:]:
        lines.append(mail(e, "2.0.0", "sent", "(250 2.0.0 OK)"))
    for e in gmail[:4]:                          # 4/80 = 5 % -> stop
        lines.append(mail(e, "5.1.1", "bounced",
                          "(host x said: 550 5.1.1 User unknown)"))
    lines.append(mail(gmail[4], "5.7.1", "bounced",
                      "(host x said: 550 5.7.1 [DM6] unsolicited mail)"))
    lines.append(mail(gmail[5], "4.4.1", "deferred", "(connection timed out)"))
    for e in fai:
        lines.append(mail(e, "2.0.0", "sent", "(250 2.0.0 OK)"))
    log = tmp / "maillogs" / "vps01.txt"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")

    rc, out, err = quiet(ge.main, ["vps01", "3", "--date", DAY,
                                   "--log", str(log)])
    check("contrôle du soir en simulation : rc 0", rc == 0, err)
    check("la simulation n'écrit pas state/gates.json",
          not plan.STATE.exists())
    check("le rapport nomme les canaux",
          "hors_google" in out and "gmail" in out and "fai_fr" in out, out)

    rc, out, err = quiet(ge.main, ["vps01", "3", "--date", DAY,
                                   "--log", str(log), "--commit"])
    check("contrôle du soir --commit : rc 0", rc == 0, err)
    doc = json.loads(plan.STATE.read_text(encoding="utf-8"))
    entry = doc["servers"]["vps01"]
    ch = entry["channels"]
    check("gmail : 4 hard + 1 x 5.7.1 -> stop", ch["gmail"]["verdict"] == "stop",
          ch["gmail"])
    check("gmail : 5.7.1 compté en policy, pas en hard",
          (ch["gmail"]["hard"], ch["gmail"]["policy"], ch["gmail"]["deferred"])
          == (4, 1, 1), ch["gmail"])
    check("hors_google : 5/690 = 0,7 % -> ok",
          ch["hors_google"]["verdict"] == "ok", ch["hors_google"])
    check("fai_fr : 30 envois < min_sample -> n/a",
          ch["fai_fr"]["verdict"] == "n/a", ch["fai_fr"])
    check("serveur : verdict le plus grave des canaux",
          entry["server_status"] == "stop", entry["server_status"])
    check("serveur : jour et date d'envoi enregistrés",
          (entry["day"], entry["send_date"]) == (3, DAY), entry)

    rc, out, err = quiet(plan.main, ["vps01", "4"])
    check("plan J4 : rc 0", rc == 0, err)
    check("J4 : gmail retiré du lot (1440 adresses, gmail=0)",
          "jour 4 : 1440 adresses" in out and "gmail=0" in out, out)
    check("J4 : le motif du gate est rappelé", "STOP" in out, out)

    rc, out, err = quiet(plan.main, ["vps01", "3"])
    check("J3 relancé : rc 0", rc == 0, err)
    check("J3 : l'état du jour 3 est ignoré (J+1 seulement)",
          "jour 3 : 800 adresses" in out, out)
    check("l'avertissement le dit sur stderr", "ignoré" in err, err)

    print("\n6. plan_6d — gel total, no_growth, Gmail re-plafonné")
    frozen = {k: {"verdict": "freeze"}
              for k in ("hors_google", "gmail", "fai_fr")}
    ge.write_state("vps01", 3, DAY, log, frozen, "freeze")
    rc, out, err = quiet(plan.main, ["vps01", "4"])
    check("tous les canaux gelés -> rc 3, rien n'est généré", rc == 3, rc)
    check("le message renvoie vers gate_evening.py", "gelés" in err, err)

    ge.write_state("vps01", 3, DAY, log,
                   {"hors_google": {"verdict": "no_growth"},
                    "gmail": {"verdict": "ok"},
                    "fai_fr": {"verdict": "ok"}}, "no_growth")
    rc, out, err = quiet(plan.main, ["vps01", "4"])
    check("no_growth : rc 0", rc == 0, err)
    check("hors_google plafonné au volume de la veille (690)",
          "hors_google=690" in out, out)
    check("Gmail re-plafonné à 10 % du nouveau total (80, pas 160)",
          "gmail=80" in out, out)
    check("total 690 + 80 + 30 = 800", "jour 4 : 800 adresses" in out, out)
    doc = json.loads(plan.STATE.read_text(encoding="utf-8"))
    hist = doc["servers"]["vps01"]["history"]
    check("historique : un seul enregistrement par jour",
          [h["day"] for h in hist] == [3], [h["day"] for h in hist])

    print("\n7. stats_all — % hard par canal, cumulé sur la flotte")
    rc, out, err = quiet(ge.main, ["vps01", "3", "--date", DAY,
                                   "--log", str(log), "--commit"])
    check("état réécrit avec les compteurs du jour", rc == 0, err)
    doc = json.loads(plan.STATE.read_text(encoding="utf-8"))
    hist = doc["servers"]["vps01"]["history"]
    check("history[] porte les compteurs (volume, hard, policy)",
          hist[0]["channels"]["gmail"]["hard"] == 4
          and hist[0]["channels"]["gmail"]["volume"] == 80
          and hist[0]["channels"]["gmail"]["policy"] == 1,
          hist[0]["channels"])
    rc, out, err = quiet(stats_all.main, ["--state", str(plan.STATE)])
    check("stats_all : rc 0", rc == 0, err)
    check("cumul flotte : gmail 4/80 = 5,00 %, hors_google 5/690 = 0,72 %",
          "5.00%" in out and "0.72%" in out, out)
    check("le classement met gmail en tête",
          out.index("gmail") < out.index("hors_google"), out)
    check("le jour et le verdict du serveur sont rappelés",
          "dernier jour J3" in out and "stop" in out, out)
    rc, out, err = quiet(stats_all.main, ["--state", str(plan.STATE),
                                          "--server", "vps99"])
    check("serveur inconnu -> rc 1", rc == 1, rc)
    rc, out, err = quiet(stats_all.main, ["--state", str(tmp / "absent.json")])
    check("état absent -> rc 1 et message clair", rc == 1
          and "gate_evening.py" in err, err)


if __name__ == "__main__":
    sys.exit(main())
