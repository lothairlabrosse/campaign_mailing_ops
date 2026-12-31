#!/usr/bin/env python3
"""Crée dans BillionMail les groupes et les tâches programmées d'un lot day_XX.csv.

Pourquoi ce script : le moteur de lots de BillionMail n'a AUCUNE cadence étalée.
  * `threads` ne règle que le débit instantané : threads x 20 msg/s (1 thread =
    1 200/min, Auto = 6 threads = 1 000/min). Ce n'est pas une répartition.
  * `domain.rate_limit` (colonne `domain`, défaut 12/s) n'est lu par aucun code
    du moteur 4.9.3 : l'écran « Rate limit » du domaine est décoratif.
  * le module IP warm-up intégré suit son propre plan (1 000 mails le 1er jour)
    et n'est pas branché sur ces lots (`warmup` = 0).
  * le seul axe temporel d'une tâche est `email_tasks.start_time` : étaler sur
    la journée = N tâches. Ce script fait ces N créations à ta place, via
    l'API HTTP du panneau (celle qu'utilise le front).

Ce qu'il fait, dans l'ordre :
  1. découpe le lot comme split_batch.py (mêmes fichiers batches/day_XX_pNN.csv,
     mêmes heures) ;
  2. POST /api/login -> JWT (après visite de <api>/<safepath> : le panneau
     exige le cookie de session `billion_mail` en plus du JWT) ;
  3. par sous-lot : POST /api/contact/group/create (create_type=2 = groupe +
     import du CSV, contacts Subscribed / Confirmed) -> group_id ; vérifie le
     nombre d'abonnés avant d'aller plus loin ;
  4. POST /api/batch_mail/task/create : threads=1, warmup=0, start_time =
     l'heure imprimée (epoch, fuseau Europe/Paris), remark = day_XX_pNN ;
  5. imprime le récapitulatif (id de tâche, groupe, heure) ;
  6. relit chaque tâche créée (`/api/batch_mail/task/find`) : elle doit être à
     l'heure dite, `threads` = 1, `pause` = 0 et `task_process` 0 ou 1 — sinon
     elle ne partirait jamais (code de sortie 6).

Rien n'est créé sans --apply, et « journée cible » est rappelée en tête du
tableau (défaut : demain à Europe/Paris). Une heure déjà passée est refusée
(sauf --force) : une tâche due part au tick de 5 s — c'est l'accident du 17/12
(291 mails en une minute). --force ne crée jamais de doublon : une tâche déjà
là mais pas encore partie est déplacée (`/api/batch_mail/task/update`). Un
--api local (127.0.0.1, localhost) est refusé : c'est un serveur de test, rien
de réel n'en sortirait (--allow-local pour un essai volontaire).

USAGE :
    python3 schedule_day.py day_10.csv                     # simulation
    python3 schedule_day.py day_10.csv --date 2026-12-24 --copy-from-task 41 \\
        --api https://hote/<safepath> --user admin --apply
    BM_PASSWORD=... python3 schedule_day.py day_10.csv --api ... --user admin --apply

Avec l'inventaire (P4) : `--server vps01` remplace `--api` / `--user` par
`api.base` + `api.safepath` et `api.user` de `inventory/servers.local.yaml`
(repli : `servers.sample.yaml`), et lit le mot de passe dans la variable
d'environnement nommée par `api.password_env` (jamais sur la ligne de
commande, jamais dans le dépôt). Le lot doit porter l'id du serveur
(`lots/vps01_j<N>.csv`) : un lot d'un autre VPS est refusé (chaque VPS a son
domaine, donc son lot).

    python3 schedule_day.py lots/vps01_j3.csv --server vps01 --copy-from-task 41
    BM_PASSWORD_VPS01=... python3 schedule_day.py lots/vps01_j3.csv \\
        --server vps01 --copy-from-task 41 --apply
"""
from __future__ import annotations

import argparse
import datetime as dt
import getpass
import http.cookiejar
import json
import os
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

import plan_6d
import split_batch

HERE = Path(__file__).resolve().parent
OUTDIR = split_batch.OUTDIR
DEFAULT_TZ = "Europe/Paris"
MIN_LEAD_S = 120          # marge minimale entre « maintenant » et le 1er envoi


def server_defaults(server_id: str) -> dict:
    """Connexion d'un VPS lue dans l'inventaire (`--server`, P4).

    Aucun secret n'est lu ici : `api.password_env` est le NOM de la variable
    d'environnement que `main()` ira lire. Un `api.safepath` resté à sa valeur
    de gabarit (`/<safepath>`) est refusé : l'inventaire n'est pas rempli.
    """
    servers, path = plan_6d.load_inventory()
    srv = next((s for s in servers if str(s.get("id")) == server_id), None)
    if srv is None:
        raise SystemExit(
            f"--server {server_id!r} absent de {path.name} (connus : "
            + ", ".join(str(s.get("id")) for s in servers) + ")")
    api = srv.get("api") or {}
    base = str(api.get("base") or "").rstrip("/")
    safepath = str(api.get("safepath") or "").strip("/")
    if not base or "<" in base or "<" in safepath:
        raise SystemExit(
            f"{server_id} : api.base / api.safepath non renseignés dans "
            f"{path.name} (valeur de gabarit ?) — renseigner l'inventaire "
            f"local, ou passer --api / --user à la main")
    return {"api": f"{base}/{safepath}" if safepath else base,
            "user": str(api.get("user") or ""),
            "password_env": str(api.get("password_env") or ""),
            "domain": str(srv.get("domain") or ""),
            "inventory": path}


class ApiError(RuntimeError):
    pass


def ssl_context() -> ssl.SSLContext:
    """Contexte TLS du client HTTP (le panneau est en HTTPS Let's Encrypt).

    Le python de python.org ne livre pas de bundle de racines : sa variable
    `openssl_cafile` pointe sur un cert.pem absent, et la 1re requête casse
    avec CERTIFICATE_VERIFY_FAILED « unable to get local issuer certificate ».
    On complète alors par le bundle du système (macOS : /etc/ssl/cert.pem ;
    RHEL/Amazon : /etc/pki/tls/certs/ca-bundle.crt). SSL_CERT_FILE reste
    prioritaire s'il est posé.
    """
    ctx = ssl.create_default_context()
    paths = ssl.get_default_verify_paths()
    bundle = os.environ.get("SSL_CERT_FILE") or paths.cafile
    if not (bundle and Path(bundle).exists()):
        for cand in ("/etc/ssl/cert.pem", "/etc/pki/tls/certs/ca-bundle.crt"):
            if Path(cand).exists():
                ctx.load_verify_locations(cafile=cand)
                break
    return ctx


class Api:
    """Client minimal de l'API du panneau (JWT + cookie de session)."""

    def __init__(self, base: str, safepath: str = "", timeout: int = 30):
        self.base = base.rstrip("/")
        self.safepath = safepath.strip("/")
        self.timeout = timeout
        self.token = ""
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar),
            urllib.request.HTTPSHandler(context=ssl_context()))

    # -- transport ------------------------------------------------------
    def _request(self, method, path, payload=None, params=None, auth=True):
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"Accept": "application/json"}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if auth and self.token:
            headers["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(url, data=data, headers=headers,
                                     method=method)
        try:
            with self.opener.open(req, timeout=self.timeout) as rep:
                raw = rep.read()
        except urllib.error.HTTPError as exc:
            raise ApiError(f"{method} {path} -> HTTP {exc.code} "
                           f"{exc.read()[:300]!r}") from None
        except (urllib.error.URLError, OSError) as exc:
            raise ApiError(f"{method} {path} -> "
                           f"{getattr(exc, 'reason', exc)}") from None
        try:
            return json.loads(raw)
        except ValueError:
            raise ApiError(f"{method} {path} -> réponse non JSON : "
                           f"{raw[:200]!r}") from None

    def call(self, method, path, payload=None, params=None, auth=True):
        res = self._request(method, path, payload, params, auth)
        if not isinstance(res, dict) or not res.get("success"):
            msg = res.get("msg") if isinstance(res, dict) else res
            raise ApiError(f"{method} {path} -> {msg}")
        return res.get("data")

    # -- panneau --------------------------------------------------------
    def visit_safepath(self):
        """Pose le cookie de session `billion_mail` (sinon /api/ = 404)."""
        if not self.safepath:
            return
        req = urllib.request.Request(self.base + "/" + self.safepath,
                                     method="GET")
        try:
            with self.opener.open(req, timeout=self.timeout) as rep:
                rep.read()
        except urllib.error.HTTPError:
            pass    # un 302 ou un 404 suffit : le cookie part avec la réponse
        except (urllib.error.URLError, OSError) as exc:
            raise ApiError(f"GET /{self.safepath} -> "
                           f"{getattr(exc, 'reason', exc)}") from None

    def login_state(self):
        """Compteur d'échecs de mot de passe du panneau, pour cette IP.

        Le contrôleur `Login` du panneau met en cache
        `USER_LOGIN_RETRIES:<ip>` (TTL 300 s) : dès 1 échec, `/api/login`
        réclame un captcha (`validate_code_id` + `validate_code`) que ce
        script ne sait pas résoudre ; à 5 échecs, blocage de 300 s. Un login
        réussi efface la clé. `mustValidateCode` dit donc si l'heure est au
        repos (attendre, ou se connecter une fois dans le navigateur).

        Cet appel n'est pas exposé avant le login sur toutes les versions
        (`access denied`) : l'appelant traite alors l'erreur comme « état
        inconnu » et se rabat sur le message de `/api/login`.
        """
        return self.call("GET", "/api/get_validate_code") or {}

    def login(self, user, password):
        self.visit_safepath()
        data = self.call("POST", "/api/login",
                         {"username": user, "password": password}, auth=False)
        self.token = (data or {}).get("token", "")
        if not self.token:
            raise ApiError("login : pas de token dans la réponse")
        return data

    def groups(self):
        return (self.call("GET", "/api/contact/group/all") or {}).get("list") or []

    def create_group(self, name, description, csv_text):
        data = self.call("POST", "/api/contact/group/create", {
            "name": name, "description": description, "create_type": 2,
            "file_data": csv_text, "file_type": "csv", "double_optin": 0})
        return int((data or {})["group_id"])

    def group_count(self, group_id):
        data = self.call("POST", "/api/contact/group/contact_count",
                         {"group_ids": [group_id]}) or {}
        return int(data.get("total", 0))

    def tasks(self, page_size=100):
        """Toutes les tâches (pagination complète : on compare sur `remark`)."""
        out, page = [], 1
        while True:
            data = self.call("GET", "/api/batch_mail/task/list", params={
                "page": page, "page_size": page_size, "status": -1}) or {}
            chunk = data.get("list") or []
            out.extend(chunk)
            if len(out) >= int(data.get("total", 0)) or not chunk:
                return out
            page += 1

    def task(self, task_id):
        return self.call("GET", "/api/batch_mail/task/find",
                         params={"id": task_id}) or {}

    def create_task(self, payload):
        data = self.call("POST", "/api/batch_mail/task/create", payload)
        return int((data or {})["id"])

    def update_task(self, task_id, payload):
        self.call("POST", "/api/batch_mail/task/update", payload)


# -- plan ------------------------------------------------------------------
def ymd(s: str) -> dt.date:
    try:
        return dt.datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        raise argparse.ArgumentTypeError(f"date attendue AAAA-MM-JJ, reçu {s!r}")


def parse_api(value: str) -> tuple[str, str]:
    """https://hote/<safepath> -> (https://hote, safepath)."""
    u = urllib.parse.urlsplit(value)
    if not u.scheme or not u.netloc:
        raise SystemExit(f"--api attend une URL complète, reçu {value!r}")
    return f"{u.scheme}://{u.netloc}", u.path.strip("/")


def is_loopback(base: str) -> bool:
    """Vrai pour un serveur de test local (localhost, 127.0.0.1, ::1)."""
    host = (urllib.parse.urlsplit(base).hostname or "").lower()
    return host in ("localhost", "::1") or host.startswith("127.")


def build_plan(lot: Path, a) -> list[dict]:
    """Relit les sous-lots écrits par split_batch.py et leur donne une heure."""
    files = sorted(OUTDIR.glob(f"{lot.stem}_p*.csv"))
    counts = []
    for f in files:
        with f.open(encoding="utf-8") as fh:
            counts.append(max(sum(1 for line in fh if line.strip()) - 1, 0))
    hours = split_batch.schedule(len(files), int(a.start), int(a.end))
    tz = ZoneInfo(a.tz)
    plan = []
    for f, count, minute in zip(files, counts, hours):
        when = dt.datetime.combine(a.date, dt.time(minute // 60, minute % 60),
                                   tzinfo=tz)
        plan.append({"name": f.stem, "csv": f, "count": count, "when": when,
                     "start_time": int(when.timestamp())})
    return plan


def task_fields(a, model: dict) -> dict:
    """Champs d'expédition : tâche modèle (jour précédent) puis options."""
    m = model or {}
    if m.get("tag_ids"):
        raise SystemExit("la tâche modèle filtre par tags : ce script suppose "
                         "« 1 sous-lot = 1 groupe », sans filtre de tags")
    f = {
        "addresser": a.addresser or m.get("addresser") or "",
        "full_name": a.name or m.get("full_name") or "",
        "subject": a.subject or m.get("subject") or "",
        "template_id": a.template_id or m.get("template_id") or 0,
        "is_record": m.get("is_record", 1),
        "unsubscribe": m.get("unsubscribe", 1),
        "track_open": m.get("track_open", 1),
        "track_click": m.get("track_click", 1),
    }
    missing = [k for k in ("addresser", "subject", "template_id") if not f[k]]
    if missing:
        raise SystemExit("champs manquants : " + ", ".join(missing) +
                         " (voir --copy-from-task, --addresser, --subject, "
                         "--template-id)")
    return f


# -- création --------------------------------------------------------------
def apply_plan(api: Api, plan: list[dict], a, fields: dict) -> list[tuple[int, dict]]:
    groups = {g["name"]: int(g["id"]) for g in api.groups()}
    tasks = {(t.get("remark") or ""): t for t in api.tasks()}
    made = []
    for p in plan:
        name = p["name"]
        old = tasks.get(name)
        if old is not None:
            if not a.force:
                print(f"= {name} : tâche #{old.get('id')} déjà présente, sautée")
                continue
            # --force : on déplace la tâche si elle n'est pas encore partie.
            # Jamais de seconde tâche sur le même groupe (les contacts
            # recevraient le mail deux fois).
            if int(old.get("task_process") or 0) != 0:
                print(f"= {name} : tâche #{old.get('id')} déjà lancée "
                      f"(task_process={old.get('task_process')}), laissée "
                      "telle quelle")
                continue
            api.update_task(int(old["id"]), {"task_id": int(old["id"]),
                                             "threads": a.threads,
                                             "start_time": p["start_time"]})
            print(f"↻ {name} : tâche #{old.get('id')} déplacée au "
                  f"{p['when']:%d/%m/%Y %H:%M}")
            made.append((int(old["id"]), p))
            continue
        gid = groups.get(name)
        if gid is None:
            gid = api.create_group(name, f"sous-lot {name}",
                                   p["csv"].read_text(encoding="utf-8"))
            print(f"+ {name} : groupe #{gid} créé ({p['count']} contacts importés)")
        else:
            print(f"= {name} : groupe #{gid} déjà là, réutilisé (pas de réimport)")
        got = api.group_count(gid)
        if got != p["count"]:
            print(f"X {name} : groupe #{gid} contient {got} contacts au lieu de "
                  f"{p['count']} — tâche NON créée", file=sys.stderr)
            return 3
        tid = api.create_task(dict(fields, group_id=gid, threads=a.threads,
                                   warmup=0, start_time=p["start_time"],
                                   remark=name, tag_ids=[], tag_logic="AND"))
        print(f"V {name} : tâche #{tid} programmée le {p['when']:%d/%m/%Y %H:%M}")
        made.append((tid, p))
    return made


def verify_tasks(api: Api, made: list[tuple[int, dict]], threads: int) -> int:
    """Relit chaque tâche créée : en pause, terminée ou mal datée, elle ne
    partirait pas à l'heure prévue (le minuteur ne prend que `start_time <=
    maintenant`, `pause = 0` et `task_process` 0 ou 1).

    Contrôle aussi que la case « Warm-up » est bien décochée : le panneau ne
    crée la ligne `bm_campaign_warmup` que si `warmup` = 1 à la création
    (service batch_mail : `if args.Warmup == 1 { AssociateCampaignWithWarmup }`),
    et la liste des tâches expose le lien via `estimated_time_with_warmup`
    (-1 = aucun module warm-up)."""
    try:
        listed = {int(t.get("id") or 0): t for t in api.tasks()}
    except ApiError:
        listed = {}
    bad = 0
    for tid, p in made:
        t = api.task(tid)
        motif = []
        if t.get("remark") != p["name"]:
            motif.append(f"remark={t.get('remark')!r}")
        if int(t.get("start_time") or 0) != p["start_time"]:
            motif.append(f"start_time={t.get('start_time')} au lieu de "
                         f"{p['start_time']}")
        if int(t.get("threads") or 0) != threads:
            motif.append(f"threads={t.get('threads')}")
        if int(t.get("pause") or 0):
            motif.append("pause=1")
        if int(t.get("task_process") or 0) not in (0, 1):
            motif.append(f"task_process={t.get('task_process')}")
        est = (listed.get(tid) or {}).get("estimated_time_with_warmup")
        wu = ""                       # champ absent : rien à affirmer
        if est is not None:
            if int(est) != -1:
                motif.append(f"liée au module warm-up "
                             f"(estimated_time_with_warmup={est})")
            else:
                wu = ", warm-up décoché"
        if motif:
            bad += 1
            print(f"X tâche #{tid} ({p['name']}) : " + ", ".join(motif),
                  file=sys.stderr)
        else:
            print(f"ok tâche #{tid} ({p['name']}) : {p['when']:%d/%m/%Y %H:%M}, "
                  f"threads={threads}, pause=0{wu}, à l'heure")
    return bad


def main() -> int:
    a = parse_args()
    lot = Path(a.lot) if Path(a.lot).is_absolute() else HERE / a.lot
    if not lot.exists():
        print(f"{lot} introuvable", file=sys.stderr)
        return 1
    srv = server_defaults(a.server) if a.server else None
    if srv is not None and not lot.name.startswith(f"{a.server}_"):
        print(f"X {lot.name} n'est pas un lot de {a.server} (attendu : "
              f"{a.server}_j<N>.csv) : chaque VPS a son domaine, un lot ne "
              "s'envoie que sur son serveur.", file=sys.stderr)
        return 2
    tz = ZoneInfo(a.tz)
    now = dt.datetime.now(tz)
    if a.date is None:
        a.date = now.date() + dt.timedelta(days=1)

    rc = split_batch.split(lot, a.parts, a.size, int(a.start), int(a.end), False)
    if rc != 0:
        return rc
    plan = build_plan(lot, a)

    print()
    print(f"jour cible : {a.date:%d/%m/%Y} ({a.tz}) — il est "
          f"{now:%d/%m/%Y %H:%M}")
    if srv is not None:
        print(f"VPS {a.server} ({srv['domain']}) — panneau {srv['api']} "
              f"(inventaire {srv['inventory'].name})")
    print()
    print(f"{'sous-lot':14s} {'adresses':>8s}  {'Send time':16s}  {'start_time':>10s}")
    for p in plan:
        print(f"{p['name']:14s} {p['count']:8d}  {p['when']:%d/%m/%Y %H:%M}  "
              f"{p['start_time']:10d}")
    late = [p for p in plan if p["start_time"] < now.timestamp() + MIN_LEAD_S]
    if late and not a.force:
        print(f"\nX {len(late)} heure(s) déjà passée(s) (il est {now:%d/%m %H:%M} "
              f"à {a.tz}) : prendre une autre --date, ou --force pour passer "
              "outre (déconseillé : une tâche due part au tick de 5 s).",
              file=sys.stderr)
        return 2
    print(f"\n{len(plan)} tâche(s), threads={a.threads}, warmup=0, "
          "1 groupe par sous-lot.")
    if not a.apply:
        print("\n(simulation : rien n'a été créé — ajouter --apply)")
        return 0
    api_url = a.api or (srv["api"] if srv is not None else "")
    if not api_url:
        print("--api (ou --server <id>) requis avec --apply "
              "(ex. https://hote/<safepath>)", file=sys.stderr)
        return 1

    base, safepath = parse_api(api_url)
    if is_loopback(base) and not a.allow_local:
        print(f"X --api pointe sur {base} : serveur de test local, aucune tâche "
              "réelle ne serait créée. Donner l'URL du panneau, ou "
              "--allow-local pour un test volontaire.", file=sys.stderr)
        return 5
    api = Api(base, a.safepath or safepath)
    user = (a.user or (srv["user"] if srv is not None else "")
            or os.environ.get("BM_USER", ""))
    if not user:
        print("--user (ou BM_USER, ou api.user de l'inventaire) requis",
              file=sys.stderr)
        return 1
    try:
        state = api.login_state()
    except ApiError:
        state = {}      # /api/get_validate_code protégé avant login : inconnu
    if state.get("mustValidateCode"):
        print(f"X le panneau réclame un code de validation (captcha) pour cette "
              f"IP : {int(state.get('loginRetries') or 0)} échec(s) de mot de "
              f"passe en cache (le compteur expire 5 min après le dernier "
              f"échec, et un login réussi le remet à zéro). Se connecter une "
              f"fois dans le navigateur, ou attendre 5 min, puis relancer "
              f"cette commande.", file=sys.stderr)
        return 7
    # --server : le mot de passe est lu dans la variable nommée par
    # api.password_env (`BM_PASSWORD_VPS01`) — jamais dans un fichier.
    password = (a.password
                or (os.environ.get(srv["password_env"], "")
                    if srv is not None and srv["password_env"] else "")
                or os.environ.get("BM_PASSWORD")
                or getpass.getpass(f"mot de passe BillionMail pour {user} : "))
    try:
        api.login(user, password)
        print(f"connecté à {base}")
        fields = task_fields(a, api.task(a.copy_from_task)
                             if a.copy_from_task else {})
        print(f"expéditeur {fields['full_name']} <{fields['addresser']}>, "
              f"modèle {fields['template_id']} — « {fields['subject']} »")
        made = apply_plan(api, plan, a, fields)
        bad = verify_tasks(api, made, a.threads) if made else 0
    except ApiError as exc:
        if "validation code" in str(exc).lower():
            print("X le panneau réclame un code de validation (captcha) pour "
                  "cette IP : un mot de passe a été refusé il y a moins de 5 "
                  "min. Se connecter une fois dans le navigateur (le compteur "
                  "repart à zéro) ou attendre 5 min, puis relancer cette "
                  "commande.", file=sys.stderr)
            return 7
        print(f"X {exc}", file=sys.stderr)
        return 4
    print(f"\n{len(made)} tâche(s) créée(s) ou déplacée(s) sur "
          f"{len(plan)} sous-lot(s).")
    if bad:
        print(f"X {bad} tâche(s) ne partiront pas comme prévu (voir ci-dessus).",
              file=sys.stderr)
        return 6
    print("Contrôle sur le VPS : ./check_pacing.sh root@<ip-pilote> "
          "(sections « tâches en attente » et « derniers lots »).")
    return 0


def parse_args():
    ap = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("lot", help="day_XX.csv (le lot du jour, non modifié)")
    ap.add_argument("--parts", type=int, default=None,
                    help="nombre de sous-lots (défaut 10)")
    ap.add_argument("--size", type=int, default=None,
                    help="adresses max par sous-lot")
    ap.add_argument("--start", type=split_batch.hhmm_to_min,
                    default=split_batch.hhmm_to_min(split_batch.DEFAULT_START),
                    help="premier envoi (HH:MM, défaut "
                         f"{split_batch.DEFAULT_START})")
    ap.add_argument("--end", type=split_batch.hhmm_to_min,
                    default=split_batch.hhmm_to_min(split_batch.DEFAULT_END),
                    help="borne du dernier créneau (HH:MM, défaut "
                         f"{split_batch.DEFAULT_END})")
    ap.add_argument("--date", type=ymd, default=None,
                    help="jour d'envoi AAAA-MM-JJ (défaut : demain)")
    ap.add_argument("--tz", default=DEFAULT_TZ,
                    help=f"fuseau du panneau (défaut {DEFAULT_TZ})")
    ap.add_argument("--threads", type=int, default=1,
                    help="threads de chaque tâche (défaut 1 = 1 200/min max)")
    ap.add_argument("--server", default="",
                    help="id du VPS dans l'inventaire (vps01…) : --api, --user "
                         "et la variable du mot de passe (api.password_env) "
                         "en sont déduits ; le lot doit être le sien")
    ap.add_argument("--api", default=os.environ.get("BM_API", ""),
                    help="URL du panneau, ex. https://hote/<safepath>")
    ap.add_argument("--safepath", default=os.environ.get("BM_SAFEPATH", ""),
                    help="chemin secret de connexion (cookie de session)")
    ap.add_argument("--user", default=os.environ.get("BM_USER", ""))
    ap.add_argument("--password", default=os.environ.get("BM_PASSWORD", ""))
    ap.add_argument("--copy-from-task", type=int, default=0,
                    help="id d'une tâche modèle (jour précédent) dont reprendre "
                         "addresser / full_name / subject / template_id / tracking")
    ap.add_argument("--addresser", default="",
                    help="expéditeur (défaut : celui de la tâche modèle)")
    ap.add_argument("--name", default="", help="nom affiché de l'expéditeur")
    ap.add_argument("--subject", default="")
    ap.add_argument("--template-id", type=int, default=0)
    ap.add_argument("--apply", action="store_true",
                    help="créer pour de vrai (sinon : simulation)")
    ap.add_argument("--force", action="store_true",
                    help="passer outre une heure déjà passée, et déplacer une "
                         "tâche pas encore partie (jamais de doublon)")
    ap.add_argument("--allow-local", action="store_true",
                    help="autoriser un --api local (serveur de test) : rien de "
                         "réel ne serait créé")
    return ap.parse_args()


if __name__ == "__main__":
    raise SystemExit(main())




