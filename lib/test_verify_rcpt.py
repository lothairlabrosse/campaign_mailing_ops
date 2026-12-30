#!/usr/bin/env python3
"""Tests de verify_rcpt.py — serveurs SMTP factices sur 127.0.0.1, aucun envoi réel.

Lancement :  python3 test_verify_rcpt.py      (aucun droit particulier, pas de port 25)

Couvre :
  1. classify()  : 5xx politique (5.7.x, mail.com) -> POLICY et jamais DEAD
  2. is_ms_mx()  : détection des MX Microsoft
  3. verdicts    : OK / DEAD / TEMP / CATCHALL / POLICY de bout en bout
  4. Microsoft   : 452 4.5.3 « multiple regions » évité grâce au RSET par RCPT
  5. journal     : déduplication (dernier verdict) + rcpt_dead.csv sans POLICY
"""

from __future__ import annotations

import argparse
import csv
import socketserver
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_rcpt as vr  # noqa: E402

VALID = {"ok1@a.test", "ok2@a.test", "ok3@a.test", "ok9@b.test"}
DEAD = {"mort1@a.test", "mort2@a.test"}
GREY = {"gris@temp.test"}
POLICY = {"bloque@mail.test"}
CATCHALL_SUFFIX = "@catchall.test"
MAILCOM_MSG = ("Requested action not taken: mailbox unavailable For explanation visit "
               "https://postmaster.mail.com/en/case?c=r1601&i=ip&v=<ip-pilote>&r=1MOlsX")

MS_MX = "eur.olc.protection.outlook.com"


class Handler(socketserver.StreamRequestHandler):
    """Faux MX générique."""

    def rep(self, s: str) -> None:
        self.wfile.write((s + "\r\n").encode())
        self.wfile.flush()

    def handle(self) -> None:
        self.rep("220 fake.local ESMTP")
        while True:
            line = self.rfile.readline()
            if not line:
                return
            cmd = line.decode("utf-8", "replace").strip()
            up = cmd.upper()
            if up.startswith(("EHLO", "HELO")):
                self.rep("250-fake.local")
                self.rep("250-SIZE 10240000")
                self.rep("250 HELP")
            elif up.startswith("MAIL FROM"):
                self.rep("250 2.1.0 Ok")
            elif up.startswith("RCPT TO"):
                addr = cmd.split(":", 1)[1].strip().strip("<>").lower()
                if addr in POLICY:
                    self.rep("550 " + MAILCOM_MSG)
                elif addr in VALID or addr.endswith(CATCHALL_SUFFIX):
                    self.rep("250 2.1.5 Ok")
                elif addr in GREY:
                    self.rep("450 4.7.1 Greylisted, try again later")
                else:
                    self.rep("550 5.1.1 User unknown")
            elif up.startswith("RSET"):
                self.rep("250 2.0.0 Ok")
            elif up.startswith("QUIT"):
                self.rep("221 2.0.0 Bye")
                return
            else:
                self.rep("500 5.5.1 Command unrecognized")


class MsHandler(socketserver.StreamRequestHandler):
    """Imite Microsoft : refuse un 2e RCPT dans la même transaction (452 4.5.3)."""

    def rep(self, s: str) -> None:
        self.wfile.write((s + "\r\n").encode())
        self.wfile.flush()

    def handle(self) -> None:
        self.rep("220 mx.outlook ESMTP")
        tx = 0
        while True:
            line = self.rfile.readline()
            if not line:
                return
            up = line.decode("utf-8", "replace").strip().upper()
            if up.startswith(("EHLO", "HELO")):
                self.rep("250-mx.outlook")
                self.rep("250 HELP")
            elif up.startswith("MAIL FROM"):
                tx = 0
                self.rep("250 2.1.0 Ok")
            elif up.startswith("RCPT TO"):
                tx += 1
                if tx > 1:
                    self.rep("452 4.5.3 Recipients belong to multiple regions ATTR3")
                else:
                    self.rep("250 2.1.5 Recipient OK")
            elif up.startswith("RSET"):
                tx = 0
                self.rep("250 2.0.0 Ok")
            elif up.startswith("QUIT"):
                self.rep("221 2.0.0 Bye")
                return
            else:
                self.rep("500 5.5.1 Command unrecognized")


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True


def serve(port: int, handler) -> None:
    threading.Thread(target=Server(("127.0.0.1", port), handler).serve_forever,
                     daemon=True).start()


def mkargs(tmp: Path, port: int, **over):
    base = dict(sender="contact@<domaine-pilote>",
                helo="mail.<domaine-pilote>", port=port, batch=2,
                timeout=5, catchall_min=2, rate=0.0, workers=1, rset_ms=True,
                out=tmp / "results.csv", dead=tmp / "dead.csv",
                summary=tmp / "summary.txt")
    base.update(over)
    return argparse.Namespace(**base)


def collect(path: Path) -> dict[str, tuple[str, str]]:
    got = {}
    with path.open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            got[row["email"]] = (row["verdict"], row["code"])
    return got


def main() -> int:
    ko = 0

    def check(label: str, cond: bool, detail: str = "") -> None:
        nonlocal ko
        print(f"  {'OK ' if cond else 'KO '} {label}"
              + (f"  [{detail}]" if detail and not cond else ""))
        if not cond:
            ko += 1

    print("1. classify() — un refus de politique n'est jamais une boîte morte")
    cases = [
        ((250, ""), "OK"),
        ((550, "5.1.1 User unknown"), "DEAD"),
        ((550, "5.1.1 user unknown (UserSearch)"), "DEAD"),
        ((550, "Requested action not taken: mailbox unavailable"), "DEAD"),
        ((450, "4.7.1 Greylisted, try again later"), "TEMP"),
        ((451, "4.7.1 Try again later"), "TEMP"),
        ((550, MAILCOM_MSG), "POLICY"),
        ((554, "5.7.1 [HM08] Message rejected due to local policy"), "POLICY"),
        ((554, "5.7.1 rejected by rspamd filter"), "POLICY"),
        ((550, "5.7.1 Access denied — client host blocked"), "POLICY"),
    ]
    for (code, msg), exp in cases:
        gotc = vr.classify(code, msg)
        check(f"{code} « {msg[:40] or '(vide)'} » -> {exp}", gotc == exp, f"obtenu {gotc}")

    print("\n2. is_ms_mx() — détection des MX Microsoft")
    check("eur.olc.protection.outlook.com", vr.is_ms_mx(MS_MX))
    check("hotmail-com.olc.protection.outlook.com",
          vr.is_ms_mx("hotmail-com.olc.protection.outlook.com"))
    check("mx1.free.fr ignoré", not vr.is_ms_mx("mx1.free.fr"))
    check("smtp-in.sfr.fr ignoré", not vr.is_ms_mx("smtp-in.sfr.fr"))
    check("provider(hotmail.fr) = Microsoft", vr.provider("hotmail.fr") == "Microsoft")
    check("provider(live.fr) = Microsoft", vr.provider("live.fr") == "Microsoft")
    check("provider(free.fr) = FAI_FR", vr.provider("free.fr") == "FAI_FR")

    tmp = Path("/tmp/rcpt_test")
    tmp.mkdir(exist_ok=True)
    for f in tmp.glob("*.csv"):
        f.unlink()
    (tmp / "summary.txt").unlink(missing_ok=True)

    print("\n3. Verdicts de bout en bout (faux MX sur 127.0.0.1:2525)")
    serve(2525, Handler)
    vr.resolve_mx = lambda d: ("127.0.0.1", "")
    args = mkargs(tmp, 2525)
    sink = vr.Sink(args.out)
    ctx = vr.Ctx(args, vr.Rate(0), sink)
    plan = {
        "a.test": ["ok1@a.test", "ok2@a.test", "mort1@a.test",
                   "ok3@a.test", "mort2@a.test"],
        "catchall.test": ["x1@catchall.test", "x2@catchall.test", "x3@catchall.test"],
        "temp.test": ["gris@temp.test"],
        "b.test": ["ok9@b.test"],
        "mail.test": ["bloque@mail.test"],
    }
    for dom, mails in plan.items():
        vr.process_domain("127.0.0.1", dom, mails, ctx)
    sink.close()
    got = collect(args.out)
    attendu = {
        "ok1@a.test": "OK", "ok2@a.test": "OK", "ok3@a.test": "OK",
        "mort1@a.test": "DEAD", "mort2@a.test": "DEAD",
        "x1@catchall.test": "CATCHALL", "x2@catchall.test": "CATCHALL",
        "x3@catchall.test": "CATCHALL",
        "gris@temp.test": "TEMP",
        "ok9@b.test": "OK",
        "bloque@mail.test": "POLICY",
    }
    for email, exp in attendu.items():
        real = got.get(email, ("ABSENT", "-"))
        check(f"{email:22s} {exp}", real[0] == exp, f"obtenu {real[0]} code {real[1]}")
    fuites = [e for e in got if "zz-no-such-user" in e]
    check("aucune fuite d'adresse de test catch-all", not fuites, str(fuites))

    print("\n4. Microsoft — RSET entre destinataires (évite 452 4.5.3 multiple regions)")
    serve(2526, MsHandler)
    import socket
    _gai = socket.getaddrinfo

    def _fake_gai(host, port, *a, **k):
        if host and "outlook.com" in str(host):
            host = "127.0.0.1"
        return _gai(host, port, *a, **k)

    socket.getaddrinfo = _fake_gai
    mails = [f"u{i}@ms.test" for i in range(5)]
    for label, rset, exp_ok in (("avec RSET (défaut)", True, 5),
                                ("sans RSET (--no-rset-ms)", False, None)):
        a = mkargs(tmp, 2526, batch=20, catchall_min=99, rset_ms=rset,
                   out=tmp / f"ms_{int(rset)}.csv")
        s = vr.Sink(a.out)
        vr.process_domain(MS_MX, "ms.test", mails, vr.Ctx(a, vr.Rate(0), s))
        s.close()
        v = {e: vv for e, (vv, _c) in collect(a.out).items()}
        n_ok = sum(1 for vv in v.values() if vv == "OK")
        n_tmp = sum(1 for vv in v.values() if vv == "TEMP")
        if exp_ok is not None:
            check(f"{label} : 5/5 en OK", n_ok == 5, str(v))
        else:
            # sans RSET le faux serveur refuse dès le 2e RCPT de la transaction
            check(f"{label} : le cumul dégrade en 452/TEMP (d'où le RSET)",
                  n_ok < 5 and n_tmp >= 3, str(v))
    socket.getaddrinfo = _gai

    print("\n5. Journal cumulatif — déduplication et rcpt_dead.csv")
    j = tmp / "journal.csv"
    with j.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["email", "domain", "mx", "verdict", "code", "message", "ts"])
        w.writerows([
            ["a@x.test", "x.test", "mx", "DEAD", "550", "5.1.1 unknown", "t1"],
            ["b@x.test", "x.test", "mx", "DEAD", "550", "5.1.1 unknown", "t1"],
            ["bloque@mail.test", "mail.test", "mx", "POLICY", "550", MAILCOM_MSG, "t1"],
            ["a@x.test", "x.test", "mx", "OK", "250", "2.1.5 ok", "t2"],
        ])
    last = vr.journal_last(j)
    check("4 lignes -> 3 adresses", len(last) == 3, str(sorted(last)))
    check("dernier verdict retenu (OK et non DEAD)", last["a@x.test"]["verdict"] == "OK")
    n = vr.write_dead(tmp / "dead2.csv", last)
    with (tmp / "dead2.csv").open(encoding="utf-8", newline="") as fh:
        morts = {r["email"] for r in csv.DictReader(fh)}
    check("rcpt_dead.csv contient 1 seule morte", n == 1 and morts == {"b@x.test"},
          str(sorted(morts)))
    check("POLICY absente de rcpt_dead.csv", "bloque@mail.test" not in morts)
    check("adresse repassée OK absente de rcpt_dead.csv", "a@x.test" not in morts)

    print("\n6. Synthèse — les non-tranchées restent visibles")
    txt = vr.write_summary(tmp / "summary.txt", [
        {"verdict": "OK", "domain": "free.fr"},
        {"verdict": "DEAD", "domain": "sfr.fr"},
        {"verdict": "TEMP", "domain": "hotmail.fr"},
        {"verdict": "POLICY", "domain": "mail.com"},
        {"verdict": "CATCHALL", "domain": "pmg1.procd.net"},
    ], 12.0)
    check("colonne « en attente » présente", "en attente" in txt)
    check("alerte sur les non tranchées", "non tranch" in txt)
    check("taux sur tranchées seules (1 morte / 2 = 50.0%)", "50.0%" in txt)

    print("\n" + txt)
    print("RÉSULTAT :", "TOUS LES TESTS PASSENT" if ko == 0 else f"{ko} ÉCHEC(S)")
    return 1 if ko else 0


if __name__ == "__main__":
    sys.exit(main())
