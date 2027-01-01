#!/usr/bin/env python3
"""Tests de `check_inventory.py` (P2, contrôle hors réseau) — sans le dépôt.

Lancement :  python3 lib/test_check_inventory.py

Un inventaire temporaire et un pool synthétique remplacent ceux du dépôt :
rien n'est lu ni écrit dans `inventory/`, aucun accès réseau n'est tenté.

Couvre :
  1. inventaire complet -> rc 0, aucune erreur ni avertissement
  2. valeurs restées au gabarit (`<safepath>`) -> rc 1, motif dit
  3. incohérences : spf sans l'IP, hostname hors domaine, ip invalide,
     status inconnu, warming sans started_at, rampe inconnue
  4. stock du client insuffisant pour la rampe -> rc 1 (dépassement dit)
  5. `--server inconnu` -> rc 1, `--server` connu -> une seule ligne serveur
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_inventory as ci  # noqa: E402

INVENTAIRE_BON = """\
version: 1
servers:
  - id: vps01
    client: client01
    domain: client01.tld
    ip: 198.51.100.7
    hostname: mail.client01.tld
    ssh_host: 198.51.100.7
    api:
      base: https://mail.client01.tld
      safepath: /panneau-secret
      user: admin
      password_env: BM_PASSWORD_VPS01
    dns:
      spf: "v=spf1 ip4:198.51.100.7 -all"
      dmarc: "v=DMARC1; p=none; rua=mailto:dmarc@client01.tld"
      dkim_selector: "bmail"
    ramp: ramp_6d
    status: preflight
    started_at: null
"""

INVENTAIRE_GABARIT = INVENTAIRE_BON.replace("/panneau-secret", "/<safepath>")

INVENTAIRE_CASSE = """\
version: 1
servers:
  - id: vps01
    client: client01
    domain: client01.tld
    ip: 198.51.100.999
    hostname: mail.autre-domaine.tld
    ssh_host: 198.51.100.7
    api:
      base: http://mail.client01.tld
      safepath: /panneau-secret
      user: admin
      password_env: BM_PASSWORD_VPS01
    dns:
      spf: "v=spf1 ip4:203.0.113.1 ~all"
      dmarc: "v=DMARC1; p=none"
      dkim_selector: ""
    ramp: ramp_inexistante
    status: en_cours
    started_at: "hier"
"""


def write_pool(path: Path, client: str, n: int) -> None:
    """Pool synthétique : n adresses hors Google pour `client`."""
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write("email,client,source,channel,exclusion\n")
        for i in range(n):
            handle.write(f"a{i}@exemple-pool.tld,{client},A,microsoft,0\n")


def run(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = ci.main(argv)
    return rc, out.getvalue(), err.getvalue()


def main() -> int:
    ko = 0

    def check(label: str, cond: bool, detail: object = "") -> None:
        nonlocal ko
        print(f"  {'OK ' if cond else 'KO '} {label}"
              + (f"  [{detail}]" if detail != "" and not cond else ""))
        if not cond:
            ko += 1

    tmp = Path(tempfile.mkdtemp(prefix="inv_test_"))
    bon = tmp / "bon.yaml"
    bon.write_text(INVENTAIRE_BON, encoding="utf-8")
    gabarit = tmp / "gabarit.yaml"
    gabarit.write_text(INVENTAIRE_GABARIT, encoding="utf-8")
    casse = tmp / "casse.yaml"
    casse.write_text(INVENTAIRE_CASSE, encoding="utf-8")
    pool_ok = tmp / "pool_ok.csv"
    write_pool(pool_ok, "client01", 12_500)
    pool_court = tmp / "pool_court.csv"
    write_pool(pool_court, "client01", 100)
    os.environ["BM_PASSWORD_VPS01"] = "secret-de-test"

    print("1. inventaire complet — rc 0, rien à signaler")
    rc, out, err = run(["--inventory", str(bon), "--pool", str(pool_ok)])
    check("rc 0", rc == 0, err)
    check("aucune erreur", "✗" not in out, out)
    check("aucun avertissement", "⚠" not in out, out)
    check("serveur déclaré complet", "✓ complet" in out, out)
    check("stock du client affiché",
          "besoin 11190 hors Google" in out and "(90%)" in out, out)

    print("\n2. valeurs restées au gabarit — rc 1")
    rc, out, err = run(["--inventory", str(gabarit), "--pool", str(pool_ok)])
    check("rc 1", rc == 1, rc)
    check("safepath au gabarit dit", "api.safepath" in out, out)

    print("\n3. incohérences")
    rc, out, err = run(["--inventory", str(casse), "--pool", str(pool_ok)])
    for label, needle in (("ip invalide", "ip invalide"),
                          ("hostname hors domaine", "n'est pas sous le domaine"),
                          ("api.base non https", "URL https"),
                          ("spf sans l'IP", "ip4:198.51.100.999"),
                          ("spf pas -all", "ne finit pas par -all"),
                          ("dmarc sans rua", "rua=mailto"),
                          ("dkim vide", "dkim_selector vide"),
                          ("rampe inconnue", "ramp_inexistante"),
                          ("status inconnu", "status inconnu"),
                          ("started_at non ISO", "date ISO")):
        check(label, needle in out, out)
    check("rc 1", rc == 1, rc)

    print("\n4. stock du client insuffisant -> rc 1")
    rc, out, err = run(["--inventory", str(bon), "--pool", str(pool_court)])
    check("rc 1", rc == 1, rc)
    check("dépassement dit", "✗ client01" in out, out)
    check("part calculée", "11190%" in out, out)

    print("\n5. --server")
    rc, out, err = run(["--inventory", str(bon), "--pool", str(pool_ok),
                        "--server", "vps99"])
    check("id inconnu -> rc 1", rc == 1, rc)
    rc, out, err = run(["--inventory", str(bon), "--pool", str(pool_ok),
                        "--server", "vps01"])
    check("id connu -> rc 0", rc == 0, err)
    check("un seul serveur décrit", "1 serveur(s)" in out, out)

    print("\n" + ("OK — tous les cas passent" if ko == 0
                  else f"KO — {ko} cas en échec"))
    return 1 if ko else 0


if __name__ == "__main__":
    raise SystemExit(main())
