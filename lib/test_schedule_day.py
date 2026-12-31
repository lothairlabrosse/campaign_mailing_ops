#!/usr/bin/env python3
"""Tests de `schedule_day.py --server` (P4) — sans réseau, sans le dépôt.

Lancement :  python3 lib/test_schedule_day.py

Un inventaire temporaire remplace `inventory/servers.local.yaml`, les
sous-lots sont écrits dans un dossier temporaire : rien n'est créé dans le
dépôt et aucun panneau n'est contacté (le seul `--apply` testé est refusé
avant toute connexion parce qu'il pointe sur 127.0.0.1, et le login du
dernier cas est simulé).

Couvre :
  1. `server_defaults()` : lecture de l'inventaire, gabarit refusé, id inconnu
  2. simulation : `--server` affiche le domaine et le panneau, rien n'est créé
  3. lot d'un autre VPS -> refus (rc 2) : chaque VPS a son domaine
  4. `--apply` avec l'API de l'inventaire -> même garde-fou localhost (rc 5)
  5. mot de passe : lu dans la variable nommée par `api.password_env`
"""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plan_6d  # noqa: E402
import schedule_day as sd  # noqa: E402
import split_batch  # noqa: E402

INVENTORY = """\
version: 1
servers:
  - id: vps01
    client: client01
    domain: exemple-01.tld
    api:
      base: https://127.0.0.1:8443
      safepath: /panneau-secret
      user: admin
      password_env: BM_PASSWORD_VPS01
  - id: vps02
    client: client01
    domain: exemple-02.tld
    api:
      base: https://mail.exemple-02.tld
      safepath: /<safepath>
      user: admin
      password_env: BM_PASSWORD_VPS02
"""

LOT_HEADER = "email,active,attributes\n"
LOT_ROW = 'a{}@exemple.tld,1,"{{""provider"": ""Google""}}"\n'


def write_lot(path: Path, n: int = 10) -> None:
    path.write_text(LOT_HEADER + "".join(LOT_ROW.format(i) for i in range(n)),
                    encoding="utf-8")


def quiet(argv: list[str]) -> tuple[int, str, str]:
    """Lance `schedule_day.main()` avec `argv`, en capturant les sorties."""
    old = sys.argv
    sys.argv = ["schedule_day.py"] + argv
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = sd.main()
    finally:
        sys.argv = old
    return rc, out.getvalue(), err.getvalue()


def main() -> int:
    ko = 0

    def check(label: str, cond: bool, detail: object = "") -> None:
        nonlocal ko
        print(f"  {'OK ' if cond else 'KO '} {label}"
              + (f"  [{detail}]" if detail != "" and not cond else ""))
        if not cond:
            ko += 1

    tmp = Path(tempfile.mkdtemp(prefix="sched_test_"))
    inv = tmp / "servers.local.yaml"
    inv.write_text(INVENTORY, encoding="utf-8")
    plan_6d.INVENTORY = inv
    sd.OUTDIR = tmp / "batches"
    split_batch.OUTDIR = sd.OUTDIR
    lot = tmp / "vps01_j3.csv"
    other = tmp / "vps02_j3.csv"
    write_lot(lot)
    write_lot(other)

    try:
        print("1. server_defaults() — inventaire, gabarit, id inconnu")
        srv = sd.server_defaults("vps01")
        check("api = base + safepath",
              srv["api"] == "https://127.0.0.1:8443/panneau-secret", srv)
        check("user / password_env lus",
              (srv["user"], srv["password_env"])
              == ("admin", "BM_PASSWORD_VPS01"), srv)
        check("domaine lu pour l'affichage",
              srv["domain"] == "exemple-01.tld", srv)
        for label, sid in (("safepath laissé au gabarit", "vps02"),
                           ("id inconnu", "vps99")):
            try:
                sd.server_defaults(sid)
                check(f"{label} -> refus", False, "aucune erreur levée")
            except SystemExit as exc:
                check(f"{label} -> refus",
                      "safepath" in str(exc) or "absent" in str(exc), str(exc))

        print("\n2. simulation — --server affiche le VPS, rien n'est créé")
        rc, out, err = quiet([str(lot), "--server", "vps01"])
        check("simulation : rc 0", rc == 0, err)
        check("le VPS et son panneau sont rappelés",
              "VPS vps01 (exemple-01.tld)" in out
              and "127.0.0.1:8443/panneau-secret" in out, out)
        check("simulation : mention explicite", "simulation" in out, out)
        check("aucun sous-lot écrit dans lib/batches",
              not (Path(split_batch.__file__).parent / "batches"
                   / f"{lot.stem}_p01.csv").exists())

        print("\n3. lot d'un autre VPS -> refus")
        rc, out, err = quiet([str(other), "--server", "vps01"])
        check("vps02_j3.csv sur vps01 : rc 2", rc == 2, rc)
        check("le motif est dit", "n'est pas un lot de vps01" in err, err)

        print("\n4. --apply : l'API de l'inventaire passe le même garde-fou")
        rc, out, err = quiet([str(lot), "--server", "vps01", "--apply"])
        check("panneau 127.0.0.1 -> rc 5 (rien de réel n'en sortirait)",
              rc == 5, f"{rc} {err}")
        check("le refus nomme l'hôte", "127.0.0.1:8443" in err, err)

        print("\n5. mot de passe — variable nommée par api.password_env")
        os.environ.pop("BM_PASSWORD", None)
        os.environ["BM_PASSWORD_VPS01"] = "secret-de-test"
        captured: dict[str, str] = {}

        def fake_login(self, user, password):
            captured.update(user=user, password=password)
            raise sd.ApiError("arrêt du test avant toute écriture")

        old_login = sd.Api.login
        sd.Api.login = fake_login
        try:
            # --allow-local pour dépasser le garde-fou de l'étape 4 ; le login
            # est simulé, donc aucun paquet ne part réellement.
            rc, out, err = quiet([str(lot), "--server", "vps01", "--apply",
                                  "--allow-local"])
        finally:
            sd.Api.login = old_login
            os.environ.pop("BM_PASSWORD_VPS01", None)
        check("login tenté avec l'utilisateur de l'inventaire",
              captured.get("user") == "admin", captured)
        check("mot de passe pris dans BM_PASSWORD_VPS01",
              captured.get("password") == "secret-de-test",
              captured.get("password"))
        check("l'échec de login est bien traité (rc 4)", rc == 4, (rc, err))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\nRÉSULTAT :", "TOUS LES TESTS PASSENT" if ko == 0
          else f"{ko} ÉCHEC(S)")
    return 1 if ko else 0


if __name__ == "__main__":
    sys.exit(main())
