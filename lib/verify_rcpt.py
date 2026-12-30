#!/usr/bin/env python3
"""Vérifie un pool d'adresses par sonde SMTP RCPT TO — À LANCER SUR LE SERVEUR.

Pourquoi sur le serveur : la sonde exige le port 25 sortant, bloqué chez la
plupart des FAI (constaté sur le Mac de l'opérateur). Le VPS RackNerd l'a
ouvert, c'est donc lui qui parle aux MX.

Ce que la sonde DÉTECTE (validé sur le lot du jour 1) :
  - sfr.fr      -> 550 5.1.1 User unknown   (rejet après RCPT TO)
  - hotmail.com -> 550 5.5.0 mailbox unavailable (rejet après RCPT TO)

Ce qu'elle NE détecte PAS (à savoir avant de lire le rapport) :
  - Yahoo  : accepte le RCPT puis rejette en fin de DATA (5.0.0 mailbox
             disabled). Une sonde RCPT les déclarerait donc VALIDES à tort.
             D'où le segment Yahoo laissé en stand-by dans le plan de chauffe.
  - catch-all : un domaine qui accepte n'importe quelle adresse ne révèle rien
             -> verdict CATCHALL (ni mort, ni valide). Testé une fois par
             domaine avant de gaspiller des sondes : `--catchall-min`.
  - Apple/Proton/o2.pl : rejets de POLITIQUE (5.7.1 HM08 / rspamd / blocage
             d'IP), pas des boîtes mortes. Ils sont blacklistés dans
             generate_warmup.py, inutile de les sonder.

Principe : 1 session SMTP par domaine, 1 MAIL FROM puis N RCPT TO (pas de RSET
entre chaque, sinon 3 commandes par adresse au lieu d'1). Débit global limité
par `--rate` (sonde/s) pour ne pas abîmer la réputation de l'IP en chauffe.

Sorties (reprise possible : relancer la même commande reprend où on s'est
arrêté, les verdicts définitifs sont sautés) :
  - rcpt_results.csv : une ligne par adresse sondée (verdict + code SMTP)
  - rcpt_dead.csv    : uniquement les boîtes mortes (5xx) -> lu par
                       generate_warmup.py pour les exclure du plan
  - rcpt_summary.txt : synthèse par fournisseur / domaine / code

Exemples :
  python3 verify_rcpt.py --emails day_02.csv day_03.csv --rate 1.0
  python3 verify_rcpt.py --emails day_04.csv --skip-google --rate 1.5
  python3 verify_rcpt.py --emails pool.csv --limit 500 --dry-run
"""

from __future__ import annotations

import argparse
import csv
import random
import re
import smtplib
import string
import subprocess
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent

# Verdicts définitifs : une adresse qui en a un n'est plus sondée aux runs suivants.
# POLICY = le serveur a refusé à cause de NOTRE IP (réputation, filtre), pas de la
# boîte : rien à conclure, mais inutile de réessayer dans la même journée.
FINAL = {"OK", "DEAD", "CATCHALL", "NOMX", "POLICY"}

# Un 5xx qui parle de l'IP ou d'une politique, jamais du destinataire. Cas vécu :
# mail.com répond 550 « mailbox unavailable ... case?c=r1601&i=ip&v=<notre ip> »
# à une IP sans réputation -> ce n'est PAS une boîte morte.
POLICY_PAT = re.compile(
    r"5\.7\.\d|postmaster\.(?:mail|gmx)\.|case\?c=|blocked|block ?list|black ?list|"
    r"spamhaus|spamcop|barracuda|reputation|not permitted|access denied|"
    r"client host|host rejected|rspamd|spam filter", re.I)

# MX Microsoft : ils cumulent les RCPT d'une même transaction et renvoient
# 452 4.5.3 « Recipients belong to multiple regions » dès que le lot mélange
# plusieurs régions -> il faut un RSET entre chaque destinataire.
def is_ms_mx(mx: str) -> bool:
    m = (mx or "").lower()
    return "protection.outlook.com" in m or m.startswith(("hotmail.", "live."))


def provider(domain: str) -> str:
    """Même classification que generate_warmup.py (pour des stats comparables)."""
    d = domain.lower()
    if d in ("gmail.com", "googlemail.com"):
        return "Google"
    if any(k in d for k in ("hotmail", "outlook", "live.", "msn.com")):
        return "Microsoft"
    if "yahoo" in d or "ymail" in d or "rocketmail" in d:
        return "Yahoo"
    if d in ("icloud.com", "me.com", "mac.com"):
        return "Apple"
    if any(
        k in d
        for k in (
            "free.fr", "orange.fr", "wanadoo.fr", "sfr.fr", "laposte.net",
            "neuf.fr", "aliceadsl", "bouyguestelecom", "bbox.fr",
            "numericable", "club-internet",
        )
    ):
        return "FAI_FR"
    return "Autres"


def dig(argslist: list[str], keep: int = 0) -> list[str]:
    """Petit wrapper `dig` (le serveur n'a pas dnspython : stdlib only)."""
    try:
        out = subprocess.run(
            ["dig", "+short", "+time=3", "+tries=2", *argslist],
            capture_output=True, text=True, timeout=15,
        ).stdout
    except Exception:
        return []
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    return lines[:keep] if keep else lines


def resolve_mx(domain: str) -> tuple[str, str]:
    """Retourne (hôte MX, verdict). verdict='' si un MX exploitable existe.

    RFC 5321 §5.1 : sans enregistrement MX, le A du domaine fait office de MX
    implicite. Aucun des deux -> domaine non joignable = boîte morte.
    """
    recs = []
    for ln in dig(["MX", domain]):
        parts = ln.rstrip(".").split()
        if len(parts) == 2 and parts[0].isdigit():
            recs.append((int(parts[0]), parts[1].lower()))
    if recs:
        return sorted(recs)[0][1], ""
    if dig(["A", domain], keep=1):
        return domain, ""          # MX implicite
    return "", "NOMX"


class Rate:
    """Limiteur global (token bucket) : cadence de commandes SMTP par seconde."""

    def __init__(self, per_sec: float) -> None:
        self.step = 1.0 / per_sec if per_sec > 0 else 0.0
        self.next_t = 0.0
        self.lock = threading.Lock()

    def wait(self) -> None:
        if not self.step:
            return
        with self.lock:
            now = time.monotonic()
            delay = max(0.0, self.next_t - now)
            self.next_t = max(now, self.next_t) + self.step
        if delay:
            time.sleep(delay)


class Sink:
    """Écriture CSV incrémentale et thread-safe (reprise après coupure)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        new = not path.exists() or path.stat().st_size == 0
        self.fh = path.open("a", encoding="utf-8", newline="")
        self.w = csv.writer(self.fh)
        self.lock = threading.Lock()
        if new:
            self.w.writerow(["email", "domain", "mx", "verdict", "code", "message", "ts"])

    def write(self, email, domain, mx, verdict, code, message) -> None:
        msg = " ".join(str(message).split())[:160]
        with self.lock:
            self.w.writerow([email, domain, mx, verdict, code, msg,
                             time.strftime("%Y-%m-%dT%H:%M:%S")])
            self.fh.flush()

    def close(self) -> None:
        self.fh.close()


def classify(code: int, msg: str = "") -> str:
    """Code SMTP -> verdict.

    2xx accepté, 5xx boîte morte SAUF si le refus vise notre IP ou une politique
    (5.7.x, réputation, filtre anti-spam) : dans ce cas POLICY, jamais DEAD —
    sinon on supprimerait des adresses valides du plan de chauffe.
    """
    if 200 <= code < 300:
        return "OK"
    if 400 <= code < 500:
        return "TEMP"
    if 500 <= code < 600:
        if POLICY_PAT.search(msg or ""):
            return "POLICY"
        return "DEAD"
    return "ERROR"


def random_address(domain: str) -> str:
    """Adresse aléatoire quasi certaine d'être inexistante (test catch-all)."""
    tag = "".join(random.choices(string.ascii_lowercase + string.digits, k=20))
    return f"zz-no-such-user-{tag}@{domain}"


def _txt(msg) -> str:
    if isinstance(msg, bytes):
        msg = msg.decode("utf-8", "replace")
    return " ".join(str(msg).split())


class Ctx:
    """État partagé entre threads (débit, stats, écriture des résultats)."""

    def __init__(self, args, rate: Rate, sink: Sink) -> None:
        self.args = args
        self.rate = rate
        self.sink = sink
        self.stats: Counter = Counter()
        self.lock = threading.Lock()
        self.t0 = time.monotonic()

    def bump(self, key: str, n: int = 1) -> None:
        with self.lock:
            self.stats[key] += n
            done = self.stats["probes"]
        if done and done % 100 == 0:
            el = time.monotonic() - self.t0
            print(f"  … {done} sondes | {done/el:.2f}/s | {self.stats['DEAD']} mortes "
                  f"| {el/60:.1f} min", flush=True)


def run_batch(mx: str, targets: list[str], ctx: Ctx) -> dict | None:
    """Une session SMTP : EHLO, 1 MAIL FROM, puis un RCPT par adresse.

    Aucun RSET entre les RCPT : le serveur garde la transaction ouverte et
    accepte plusieurs destinataires, ce qui divise le coût en commandes par 3.
    Retourne None si la session n'a pas pu s'établir (les adresses sont alors
    marquées ERROR et seront re-sondées au prochain run).
    """
    args = ctx.args
    try:
        smtp = smtplib.SMTP(timeout=args.timeout, local_hostname=args.helo)
        smtp.connect(mx, args.port)
    except Exception as exc:
        ctx.bump("connect_err")
        for e in targets:
            ctx.sink.write(e, e.rsplit("@", 1)[-1].lower(), mx, "ERROR", 0,
                           f"connect: {exc}")
        return None

    results: dict[str, tuple[str, int, str]] = {}
    rset = bool(getattr(args, "rset_ms", True)) and is_ms_mx(mx)
    try:
        ctx.rate.wait()
        try:
            code, msg = smtp.ehlo()
            if code >= 400:
                ctx.rate.wait()
                code, msg = smtp.helo()
        except smtplib.SMTPResponseException as exc:
            code, msg = exc.smtp_code, exc.smtp_error
        except smtplib.SMTPServerDisconnected as exc:
            for e in targets:
                ctx.sink.write(e, e.rsplit("@", 1)[-1].lower(), mx, "ERROR", 0,
                               f"EHLO: {exc}")
            return None

        ctx.rate.wait()
        try:
            code, msg = smtp.mail(args.sender)
        except smtplib.SMTPResponseException as exc:
            code, msg = exc.smtp_code, exc.smtp_error
        if not 200 <= code < 300:
            # Expéditeur refusé (IP bloquée, greylist, SPF…) : rien à conclure
            # sur les adresses -> ERROR, on repassera plus tard.
            for e in targets:
                ctx.sink.write(e, e.rsplit("@", 1)[-1].lower(), mx, "ERROR", code,
                               f"MAIL FROM: {_txt(msg)}")
            return None

        for email in targets:
            ctx.rate.wait()
            try:
                code, msg = smtp.rcpt(email)
            except smtplib.SMTPServerDisconnected as exc:
                results[email] = ("ERROR", 0, f"deconnexion: {exc}")
                continue
            except smtplib.SMTPResponseException as exc:
                code, msg = exc.smtp_code, exc.smtp_error
            except smtplib.SMTPRecipientsRefused as exc:
                # Certaines versions/implémentations lèvent au lieu de retourner.
                info = exc.recipients.get(email) or next(iter(exc.recipients.values()))
                code, msg = info
            except Exception as exc:
                results[email] = ("ERROR", 0, f"rcpt: {exc}")
                continue
            if code == 503:  # transaction perdue -> re-émettre MAIL FROM
                ctx.rate.wait()
                try:
                    smtp.mail(args.sender)
                except Exception:
                    pass
                ctx.rate.wait()
                try:
                    code, msg = smtp.rcpt(email)
                except Exception as exc:
                    results[email] = ("ERROR", 0, f"rcpt(503): {exc}")
                    continue
            verdict = classify(code, _txt(msg))
            results[email] = (verdict, code, _txt(msg))
            ctx.bump(verdict)
            if rset:
                # Transaction propre par destinataire chez Microsoft : sinon le
                # cumul des RCPT déclenche « 452 4.5.3 multiple regions ».
                try:
                    smtp.rset()
                    smtp.mail(args.sender)
                except Exception:
                    pass
    finally:
        try:
            smtp.quit()
        except Exception:
            try:
                smtp.close()
            except Exception:
                pass
    return results


def process_domain(mx: str, domain: str, emails: list[str], ctx: Ctx) -> None:
    """Sonde un domaine, avec test catch-all unique si le lot est assez gros."""
    args = ctx.args
    pending = list(emails)
    need_catchall = len(pending) >= args.catchall_min
    idx = 0
    while idx < len(pending):
        chunk = pending[idx: idx + args.batch]
        if need_catchall:
            chunk = chunk[: max(1, args.batch - 1)]  # garde une place pour le test
        idx += len(chunk)
        targets = ([random_address(domain)] if need_catchall else []) + list(chunk)
        results = run_batch(mx, targets, ctx)
        if results is None:
            continue  # déjà tracé en ERROR ; le domaine suivant reprendra
        if need_catchall:
            v, code, msg = results.pop(targets[0], ("ERROR", 0, ""))
            need_catchall = False
            if v == "OK":
                # Domaine « accepte-tout » : ses adresses ne sont pas mortes,
                # mais on ne peut pas prouver qu'elles vivent -> CATCHALL.
                ctx.bump("catchall_domains")
                for e in pending[idx - len(chunk):]:
                    ctx.sink.write(e, domain, mx, "CATCHALL", code,
                                   "catch-all: " + msg)
                return
        for e in chunk:
            v, code, msg = results.get(e, ("ERROR", 0, "pas de reponse"))
            ctx.sink.write(e, domain, mx, v, code, msg)


def load_emails(paths: list[Path]) -> list[str]:
    """Charge des e-mails depuis des CSV BillionMail (colonne `email`) ou du texte."""
    out: list[str] = []
    for p in paths:
        if not p.exists():
            sys.exit(f"fichier introuvable : {p}")
        with p.open(encoding="utf-8-sig", newline="") as fh:
            head = fh.readline()
            fh.seek(0)
            if "email" in head.lower():
                for row in csv.DictReader(fh):
                    v = (row.get("email") or "").strip()
                    if "@" in v:
                        out.append(v.lower())
            else:
                for ln in fh:
                    v = ln.strip().strip(",").lower()
                    if "@" in v and not v.startswith("#"):
                        out.append(v)
    return out


def load_done(path: Path) -> set[str]:
    """Adresses déjà tranchées (verdict définitif) lors d'un run précédent."""
    done: set[str] = set()
    if not path.exists():
        return done
    with path.open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            if row.get("verdict") in FINAL:
                done.add(row["email"].lower())
    return done


def journal_last(path: Path) -> dict[str, dict]:
    """Dernier verdict par adresse : le journal est cumulatif (append)."""
    last: dict[str, dict] = {}
    if not path.exists():
        return last
    with path.open(encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            last[r["email"].lower()] = r
    return last


def write_dead(path: Path, last: dict[str, dict]) -> int:
    """Écrit rcpt_dead.csv : uniquement les verdicts DEAD (jamais POLICY/TEMP)."""
    morts = {e: r for e, r in last.items() if r["verdict"] == "DEAD"}
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["email", "domain", "code", "message"])
        w.writeheader()
        for _, r in sorted(morts.items()):
            w.writerow({k: r[k] for k in ("email", "domain", "code", "message")})
    return len(morts)


def write_summary(path: Path, rows: list[dict], elapsed: float) -> str:
    """Synthèse lisible : verdicts, taux de morts par fournisseur, top domaines."""
    verd = Counter(r["verdict"] for r in rows)
    per = defaultdict(lambda: [0, 0, 0])      # provider -> [tranchées, mortes, en attente]
    dead_dom = Counter()
    for r in rows:
        p = provider(r["domain"])
        if r["verdict"] == "DEAD":
            per[p][0] += 1
            per[p][1] += 1
            dead_dom[r["domain"]] += 1
        elif r["verdict"] == "OK":
            per[p][0] += 1
        elif r["verdict"] in ("TEMP", "ERROR", "POLICY"):
            per[p][2] += 1
    pending = verd["TEMP"] + verd["ERROR"] + verd["POLICY"]
    lines = [
        "=== Sonde RCPT TO — synthèse ===",
        f"Durée            : {elapsed/60:.1f} min",
        f"Adresses sondées : {len(rows)}",
        "",
        "Verdicts :",
        *[f"  {k:9s} {v:7d}" for k, v in verd.most_common()],
        "",
        "Taux de boîtes mortes par fournisseur :",
        f"  {'fournisseur':12s} {'tranchées':>9s} {'mortes':>7s} {'taux':>7s} {'en attente':>11s}",
    ]
    for p, (n, d, w) in sorted(per.items(), key=lambda kv: (-kv[1][1], -kv[1][2])):
        if n or w:
            rate = f"{d/n:7.1%}" if n else "      -"
            lines.append(f"  {p:12s} {n:9d} {d:7d} {rate} {w:11d}")
    if pending:
        lines += ["",
                  f"⚠ {pending} adresse(s) non tranchée(s) : TEMP (greylist) et ERROR "
                  f"(session refusée) sont rejouées au prochain run,",
                  "  POLICY = refus lié à l'IP du sondeur (réputation) : adresse laissée "
                  "dans le plan."]
    lines += ["", "Top 20 domaines pourvoyeurs de boîtes mortes :"]
    lines += [f"  {d:32s} {n:6d}" for d, n in dead_dom.most_common(20)]
    txt = "\n".join(lines) + "\n"
    path.write_text(txt, encoding="utf-8")
    return txt


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Sonde SMTP RCPT TO sur un pool d'adresses (à lancer sur le serveur).")
    ap.add_argument("--emails", nargs="+", type=Path, required=True,
                    help="CSV BillionMail (colonne email) ou fichier texte, un e-mail par ligne")
    ap.add_argument("--out", type=Path, default=HERE / "rcpt_results.csv",
                    help="journal complet, repris automatiquement au run suivant")
    ap.add_argument("--dead", type=Path, default=HERE / "rcpt_dead.csv",
                    help="sortie des boîtes mortes, lue par generate_warmup.py")
    ap.add_argument("--summary", type=Path, default=HERE / "rcpt_summary.txt")
    ap.add_argument("--sender", default="contact@<domaine-pilote>")
    ap.add_argument("--helo", default="mail.<domaine-pilote>")
    ap.add_argument("--rate", type=float, default=1.0,
                    help="sondes par seconde, toutes sessions confondues (défaut 1.0)")
    ap.add_argument("--workers", type=int, default=3, help="MX sondés en parallèle")
    ap.add_argument("--batch", type=int, default=25, help="RCPT max par session SMTP")
    ap.add_argument("--timeout", type=int, default=15, help="timeout socket (s)")
    ap.add_argument("--port", type=int, default=25, help="port SMTP des MX (25 en réel)")
    ap.add_argument("--catchall-min", type=int, default=5,
                    help="teste le catch-all au-delà de N adresses dans un domaine")
    ap.add_argument("--skip-google", action="store_true",
                    help="épargne Gmail/Google (0 %% de rebond mesuré, 43 748 sondes)")
    ap.add_argument("--skip-yahoo", action="store_true",
                    help="épargne Yahoo (rejette en fin de DATA : indétectable en RCPT)")
    ap.add_argument("--no-rset-ms", dest="rset_ms", action="store_false",
                    help="pas de RSET entre destinataires chez Microsoft ; par défaut "
                         "on le fait pour éviter le 452 4.5.3 « multiple regions »")
    ap.add_argument("--skip-microsoft", action="store_true",
                    help="épargne Outlook/Hotmail/Live (fiables en RCPT, cf. journal)")
    ap.add_argument("--skip-domains", default="",
                    help="domaines à ne pas sonder, séparés par des virgules "
                         "(ex. orange.fr qui coupe la session des IP inconnues)")
    ap.add_argument("--limit", type=int, default=0, help="ne sonder que N adresses")
    ap.add_argument("--dry-run", action="store_true",
                    help="affiche le plan (volumes, MX, durée estimée) sans rien envoyer")
    args = ap.parse_args()

    dom_of = lambda e: e.rsplit("@", 1)[-1].lower()
    emails = list(dict.fromkeys(load_emails(args.emails)))
    done = load_done(args.out)
    todo = [e for e in emails if e not in done]
    if args.skip_google:
        todo = [e for e in todo if provider(dom_of(e)) != "Google"]
    if args.skip_yahoo:
        todo = [e for e in todo if provider(dom_of(e)) != "Yahoo"]
    if args.skip_microsoft:
        todo = [e for e in todo if provider(dom_of(e)) != "Microsoft"]
    if args.skip_domains:
        skip = {d.strip().lower() for d in args.skip_domains.split(",") if d.strip()}
        n_before = len(todo)
        todo = [e for e in todo if dom_of(e) not in skip]
        if n_before != len(todo):
            print(f"{n_before - len(todo)} adresse(s) ignorée(s) (--skip-domains)")
    if args.limit:
        todo = todo[: args.limit]
    if not todo:
        print("Rien à sonder : toutes les adresses ont déjà un verdict définitif.")
        return

    domains = sorted({dom_of(e) for e in todo})
    print(f"{len(todo)} adresses à sonder sur {len(domains)} domaines "
          f"({len(done)} déjà tranchées) — résolution MX via dig…", flush=True)
    mxmap: dict[str, tuple[str, str]] = {}
    with ThreadPoolExecutor(6) as ex:
        for d, res in zip(domains, ex.map(resolve_mx, domains)):
            mxmap[d] = res

    file_mx: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    nomx: list[str] = []
    for e in todo:
        d = dom_of(e)
        mx, verdict = mxmap[d]
        if verdict == "NOMX":
            nomx.append(e)
        else:
            file_mx[mx][d].append(e)

    tasks = [(mx, d, em) for mx, dm in file_mx.items() for d, em in dm.items()]
    random.Random(42).shuffle(tasks)     # répartit les hôtes MX entre les workers
    dur = (len(todo) - len(nomx)) / max(args.rate, 0.01)
    print(f"{len(file_mx)} hôtes MX | {len(nomx)} adresses sans MX ni A "
          f"| durée estimée ≈ {dur/60:.0f} min à {args.rate} sonde/s", flush=True)

    if args.dry_run:
        print("\n--dry-run : rien n'a été envoyé--")
        for p, n in Counter(provider(dom_of(e)) for e in todo).most_common():
            print(f"  {p:12s} {n:6d}")
        print("\n5 plus gros hôtes MX :")
        for mx, dm in sorted(file_mx.items(),
                             key=lambda kv: -sum(map(len, kv[1].values())))[:5]:
            print(f"  {mx:34s} {sum(map(len, dm.values())):6d} adresses "
                  f"/ {len(dm)} domaines")
        return

    rate, sink = Rate(args.rate), Sink(args.out)
    ctx = Ctx(args, rate, sink)
    for e in nomx:
        sink.write(e, dom_of(e), "", "NOMX", 0, "aucun enregistrement MX ni A")
        ctx.bump("DEAD")
    t0 = time.monotonic()
    try:
        with ThreadPoolExecutor(args.workers) as ex:
            futs = [ex.submit(process_domain, mx, d, em, ctx)
                    for mx, d, em in tasks]
            for f in futs:                      # un domaine qui casse ne doit pas
                try:                            # arrêter tout le run
                    f.result()
                except Exception as exc:
                    ctx.stats["fatal"] += 1
                    print(f"  ! erreur worker : {exc}", flush=True)
    except KeyboardInterrupt:
        print("\nInterrompu — les verdicts acquis sont conservés, relance la même "
              "commande pour reprendre.", flush=True)
    elapsed = time.monotonic() - t0
    sink.close()

    # Le journal est cumulatif (append) : on ne garde que le DERNIER verdict de
    # chaque adresse, sinon les runs successifs gonflent les compteurs.
    last = journal_last(args.out)
    rows: list[dict] = list(last.values())
    n_dead = write_dead(args.dead, last)

    print("\n" + write_summary(args.summary, rows, elapsed))
    print(f"Boîtes mortes  : {n_dead} -> {args.dead}")
    print(f"Journal complet: {args.out}")
    print(f"Synthèse       : {args.summary}")
    if ctx.stats.get("connect_err"):
        print(f"Attention : {ctx.stats['connect_err']} sessions n'ont pas pu s'ouvrir "
              f"(ERROR) — relancer la commande les rejouera.")


if __name__ == "__main__":
    main()

