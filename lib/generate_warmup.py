"""Génère un plan de chauffe IP (warm-up) graduel et équilibré.

Source  : /Users/olivier/Downloads/emails_92_nettoyes.csv (résultat email_cleaner)
Sortie  : /Users/olivier/Downloads/warm_ip/  ->  day_XX.csv, manifest.csv, README.md
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pandas as pd

SRC = "/Users/olivier/Downloads/emails_92_nettoyes.csv"
# WARM_OUT permet de générer dans un dossier de test sans toucher au plan réel.
OUT = Path(os.environ.get("WARM_OUT", "/Users/olivier/Downloads/warm_ip"))

# --- Plan de chauffe -------------------------------------------------------
DAYS = 30                                       # horizon total du plan
# Volume par jour CALENDAIRE : la montée porte sur les jours 2..8 (le jour 1 est
# figé à 50), puis plateau calculé sur le pool restant. L'indexation est
# absolue : sinon, incrémenter SENT_DAYS décalerait toute la montée d'un jour
# (day_03 retomberait à 50 au lieu de 100).
RAMP_START_DAY = 2
# 15/12 : day_06 a rendu 3,71 % de hard (26/700) -> montée GELÉE : day_07 reste
# à 700 (comme day_06). Règle d'or 3 : seuil franchi -> ne pas augmenter.
# 16/12 : day_07 = ~50 % de rebond. Ce n'est PAS la liste (691 adresses toutes
# VALID/mx_ok, quality 100, 0 doublon, 0 chevauchement, 0 boîte morte) mais
# Gmail : le domaine <domaine-pilote> a été rate-limité le 13/12
# (421 4.7.28 « unusual rate of mail originating from your SPF/DKIM domain »)
# puis classé indésirable le 15/12 (550 5.7.1 unsolicited). Cause : envoi en
# RAFALE (690 mails injectés en 43 s à 08:00:02-08:00:45) et volumes doublés
# chaque jour (Google 46 -> 92 -> 198 -> 378 -> 405). Reprise : volumes
# ramenés au niveau de day_02 puis remontée douce, Gmail coupé net 7 jours
# (GOOGLE_* ci-dessous) et envoi ÉTALÉ (split_batch.py, règle d'or 2).
# Jours 8..14 : Gmail = 0, donc 100 % Microsoft + Autres. La montée reprend
# là où le canal non-Google en était (day_07 : 241 Microsoft + 45 Autres, soit
# 286 messages et ZÉRO rebond Microsoft) au lieu de repartir de 150 : le reset
# à 150 pénalisait le seul canal qui n'est pas bloqué. Seul le plafond Gmail
# (GOOGLE_* plus bas) contraint encore la montée.
# 30/12 — RATTRAPAGE demandé par l'opérateur : le lot du jour (jour 11) est
# DOUBLÉ (2 x 501 = 1 002, day_10 ayant porté 501 adresses) pour rattraper le
# retard de chauffe. La suite de la rampe avance de +100/jour
# (1002 -> 1100 -> 1200 -> 1320 -> 1450 -> 1560 -> 1660 ... -> 2 600 au jour 27,
# plateau 27..30) : +3 452 contacts sur le plan, 39 132 au total.
# POURQUOI PAS PLUS : Gmail est bloqué (0 Google jusqu'au jour 17), donc tout
# le volume repose sur le pool Microsoft, ~29 000 adresses — déjà 27 500
# consommées par ces 20 jours. Une rampe plus raide (essayée le 30/12 :
# 2600/j dès le jour 24) vidait Microsoft avant le jour 28 (« 788 adresses non
# attribuées »). Le déblocage passe par la sonde Gmail du jour 17, pas par le
# volume.
# Garde-fous intacts : 0 Gmail (blocage du 29/12, sonde du jour 17 non passée),
# Yahoo/Apple en stand-by, canaris FAI_FR/Proton inchangés, et lot ÉTALÉ
# (`split_batch.py day_11.csv --size 46`) — c'est la RAFALE, pas le volume,
# qui a fait classer le domaine le 16/12.
RAMP = [50, 100, 200, 400, 700, 700,          # jours 2..7   (envoyés)
        300, 400, 520, 1002, 1100, 1200, 1320,  # jours 8..14  Gmail = 0 (MS seul)
        1450, 1560, 1660, 1760, 1860, 1960, 2060,   # jours 15..21  +100/j
        2160, 2260, 2360, 2460, 2560, 2600, 2600, 2600, 2600]  # jours 22..30
PLATEAU_MAX = 6000                              # plafond quotidien
RESERVE_MIN = 2000                              # adresses gardées hors plan (relances)

# --- Reprise Gmail (incident du 16/12) -------------------------------------
# Le pool restant est à ~57 % Google : sans plafond, la répartition
# proportionnelle renvoie ~2 000 Gmail/jour au plateau — c'est ce qui a fait
# classer le domaine. Plafond Google par jour calendaire :
#   - jours <= GOOGLE_PAUSE_UNTIL : 0 Gmail (levée du 5.7.1 « unsolicited ») ;
#   - ensuite montée lente 30 -> 1 400/jour (jamais plus de ×2 par palier).
# Le jour GOOGLE_RAMP_START n'est qu'une DATE D'ESSAI : le 5.7.1 est une
# sanction de réputation d'IP, levée sans préavis. Envoyer 1 message sonde vers
# une boîte Gmail à soi et lire la réponse dans le maillog ; si le 5.7.1 sort
# encore, incrémenter GOOGLE_PAUSE_UNTIL de 7 et relancer ce script.
# 28/12 : pause levée par anticipation pour day_10 (13 jours après le 5.7.1 du
# 15/12, durée typique d'une sanction). Elle reste CONDITIONNELLE à la sonde :
# 1 message vers une boîte Gmail à soi, lue dans le maillog (`250 2.0.0 OK` =
# feu vert, `dsn=5.7.1 unsolicited` = remettre GOOGLE_PAUSE_UNTIL = 16).
# 30/12 : la sonde a parlé contre nous. day_10 (29/12) = 30/30 Gmail en
# `550 5.7.1 [<ip-pilote> …] very low reputation of the sending domain` :
# le blocage tient, et son libellé a changé (l'IP n'est plus seule visée, le
# DOMAINE <domaine-pilote> est classé). Retour à 16 (9 + 7) : plus aucun
# Gmail avant le jour 17, et le jour 17 n'est qu'une SONDE — 1 message vers une
# boîte Gmail à soi, lu dans le maillog, avant tout envoi de lot.
GOOGLE_PAUSE_UNTIL = 16
GOOGLE_RAMP_START = 10          # borne basse : voir google_cap(), la pause prime
GOOGLE_RAMP = [30, 50, 80, 120, 180, 260, 350, 450, 550, 650, 750, 850,
               950, 1050, 1200, 1400]                  # jours 17..32 (1er = jour 17)

# Jours déjà envoyés : leur fichier est RECOPIÉ tel quel et ses adresses sont
# retirées du pool. À incrémenter à chaque nouvel envoi, sinon des adresses
# déjà contactées seraient réattribuées à un autre jour du plan.
SENT_DAYS = 10  # day_01 (08/12) -> day_10 (29/12) sont partis ; +1 après chaque envoi

# --- Réintégration encadrée des canaux mis en pause (à partir du jour 10) ---
# Chaque canal revient en CANARI : le plafond du jour est aussi un PLANCHER du
# tirage (le canal est servi exactement à hauteur du plafond, le reste du lot
# va à Microsoft / « Autres »), jamais une part proportionnelle au pool. Le
# volume du jour ne bouge pas : les canaris sont pris DEDANS.
#   - Google : 30/j — 5.7.1 « unsolicited » du 15/12 (plafond ci-dessus) ;
#   - FAI_FR : 30/j — orange.fr + wanadoo.fr SEULS (`421 refused to talk to
#              me` = refus d'IP, pas boîte morte). free/sfr/laposte/bbox/neuf
#              restent bloqués : 15,8 % de hard = boîtes fermées, ce n'est pas
#              un problème de réputation ;
#   - Proton : 10/j — `554 5.7.1 rejected by rspamd filter`.
# Le plafond du jour j vaut REINTRO_RAMP[canal][j - REINTRO_START_DAY] ; le
# dernier palier se répète ensuite. Un canal qui rend plus de 2-3 % de rebond
# retourne dans BLOCKED_DOMAINS / STANDBY_PROVIDERS et le plan est régénéré.
#
# 30/12 — APPLICATION DE LA REGLE SUR LES MESURES DE day_10 (29/12, 501 adr.) :
#   - Yahoo : 2 hard sur 20 (10,0 %) -> 5x le seuil du README -> RETOUR EN
#     STAND-BY (STANDBY_PROVIDERS). Sortie de REINTRO_RAMP : un canal absent du
#     pool n'a pas de plancher (sinon `sum(floors) > n` fausserait le tirage).
#   - Apple : 13/13 rejetés en `554 5.7.1 [HM08] Message rejected due to local
#     policy` (100 %) -> la sonde n'a plus de raison d'être -> STAND-BY.
#   - Google : 30/30 en `550 5.7.1 ... very low reputation of the sending
#     domain` -> pause repoussée (voir GOOGLE_PAUSE_UNTIL ci-dessus).
#   - Proton 0/9 et FAI_FR 0 hard (30 différés en 421) : restent en canari.
REINTRO_START_DAY = 10
REINTRO_RAMP = {
    "FAI_FR": [30, 30, 40, 60, 80, 100, 120],
    "Proton": [10, 10, 10, 20, 20, 20, 30],
}


def reintro_caps(day: int) -> dict[str, int]:
    """Plafond (= plancher) des canaris pour un jour calendaire donné."""
    if day < REINTRO_START_DAY:
        return {}
    i = day - REINTRO_START_DAY
    return {p: ramp[min(i, len(ramp) - 1)] for p, ramp in REINTRO_RAMP.items()}

# --- Segments écartés après le diagnostic du jour 1 ------------------------
# Mesures du jour 1 : 6 rebonds / 50 (12 %), dont 5 boîtes réellement mortes.
# Yahoo : 2 boîtes mortes sur 6, ET rejet en fin de DATA (5.0.0 mailbox
#   disabled) donc indétectable par une sonde RCPT -> segment en stand-by,
#   à réintégrer plus tard à faible volume quand l'IP aura un historique.
# 28/12 : Yahoo, Apple, Proton et orange/wanadoo sortent du stand-by et
# reviennent en CANARI plafonné à partir du jour 10 (voir REINTRO_RAMP) — ce
# sont des rejets de politique / refus d'IP, pas des boîtes mortes. Le reste
# (FAI français à boîtes fermées, o2.pl, voila) reste écarté.
# 30/12 : RETOUR EN STAND-BY de Yahoo et Apple, mesurés sur day_10 (29/12) :
#   - Yahoo : 2 hard / 20 envoyés = 10 % (552 mailbox not found / 5.0.0 mailbox
#     disabled) — cinq fois le seuil de 2-3 % ;
#   - Apple : 13/13 = 100 % de `554 5.7.1 [HM08] Message rejected due to local
#     policy`. Le canal n'est pas « en montée » : il est fermé, on arrête les
#     frais (un canari ne sert qu'à mesurer, il n'y a plus rien à mesurer).
# Proton (0/9) et orange/wanadoo (0 hard, 30 différés) restent en canari.
STANDBY_PROVIDERS: set[str] = {"Yahoo", "Apple"}
BLOCKED_DOMAINS = {
    # o2.pl : "connexions depuis votre IP bloquées administrativement"
    "o2.pl", "tlen.pl",
    # voila.fr : service de messagerie Orange fermé, domaine sans MX exploitable.
    # Mesuré le 13/12 sur day_04 : `550 5.4.6 mail for voila.fr loops back to
    # myself` -> échec PERMANENT, donc 100 % de rebond (81 adresses dans la base).
    "voila.fr", "voila.com",
    # orange.fr / wanadoo.fr : SORTIS de cette liste le 28/12 -> canari 30/j
    # dès le jour 10 (REINTRO_RAMP). Historique : `421 refused to talk to me`,
    # 58 retentatives sur 2,6 jours (08→11/12) — refus de CONNEXION imputable
    # à notre IP, pas aux boîtes (6 990 adresses : orange.fr 4 208,
    # wanadoo.fr 2 782). Un 421 n'est ni un hard ni un soft bounce.
    # FAI français : boîtes de particuliers abandonnées ou fermées.
    # Mesuré le 14/12 sur day_01..day_05 : free.fr 5 hard sur 47 envoyées
    # (10,6 %), sfr.fr 4 hard sur 21 (19,0 %) — 68 adresses (9 % des envois)
    # produisaient 9 des 18 hard et portaient le taux global de 1,32 % à 2,40 %.
    # Mesuré le 15/12 sur day_06 : retirer free/sfr ne suffit pas, les autres
    # FAI sont au même niveau — laposte.net 3/16, bbox.fr 3/5, neuf.fr 3/15,
    # club-internet 1/6, aliceadsl 1/4, noos 1/3, cegetel 1/2, soit 13 hard sur
    # les 41 FAI_FR du lot. Cumul day_01..day_06 : FAI_FR 22 hard sur 139
    # envoyées = 15,8 %, contre 1,68 % pour tout le reste (Google 1,85 %,
    # Microsoft 1,09 %, Autres 3,06 %). Le segment entier est donc écarté,
    # variantes et anciens FAI compris (numericable/noos/cegetel = SFR,
    # aliceadsl/club-internet = Free, 9online/online/infonie/libertysurf =
    # Neuf-SFR). Retrait TEMPORAIRE (comme Yahoo/Orange) : ces ~10 000 adresses
    # restent dans la base pour une réintégration à faible volume.
    "free.fr", "sfr.fr",
    "laposte.net", "laposte.fr", "laposte.com", "lapostemobile.fr",
    "neuf.fr", "numericable.fr", "numericable.com",
    "noos.fr", "cegetel.net", "cegetel.fr", "bbox.fr",
    "club-internet.fr", "aliceadsl.fr", "bouyguestelecom.fr",
    "9online.fr", "libertysurf.fr", "club.fr", "sfr.com",
    "online.fr", "infonie.fr", "sfrserviceclient.fr",
}
# --- Domaines fautifs (fautes de frappe sur un grand fournisseur) -----------
# Constat du 10/12 sur day_03 : `yzhoo.fr` et `lapost.net` ont été renvoyés
# **OK** par la sonde RCPT (250 pour n'importe quel destinataire). C'est la
# signature d'un domaine squatté en catch-all : rien à livrer, et un piège à
# spam possible — le pire signal possible pendant une chauffe.
# Liste **curée** (pas de correspondance floue automatique) : les typos de
# gmail/hotmail/orange sont sans ambiguïté, alors qu'un `se.com` (Schneider
# Electric), `email.com`, `box.fr` ou `umail.com` sont de vrais domaines qu'une
# distance d'édition 1 rapatrierait à tort.
TYPO_DOMAINS = {
    # yahoo.fr / yahoo.com
    "ayhoo.fr", "yaahoo.fr", "yaho.com", "yaho.fr", "yahooo.fr", "yanoo.fr",
    "yaoo.com", "yaoo.fr", "yhaoo.fr", "yzhoo.fr",
    # gmail.com
    "fmail.com", "gamail.com", "gamil.com", "gfmail.com", "gmaim.com",
    "gmaiol.com", "gmaol.com", "gmeil.com", "gmial.com", "gmil.com",
    "gmoil.com", "gmzil.com", "gpail.com", "hgmail.com",
    # hotmail.fr / hotmail.com
    "hitmail.fr", "homail.fr", "homtail.fr", "hormail.fr", "hotail.fr",
    "hotamil.fr", "hotmai.fr", "hotmaii.fr", "hotmial.fr", "hotmzil.fr",
    "hotomail.com", "hptmail.fr", "htomail.fr", "lhotmail.fr",
    # outlook.fr / outlook.com
    "houtlook.fr", "ootlook.fr", "oullook.fr", "oulook.fr", "outlok.fr",
    "outloo.com", "outloo.fr", "outloock.fr", "outlouk.fr",
    # wanadoo.fr / orange.fr
    "oarange.fr", "waadoo.fr", "wanado.fr", "wanadou.fr", "wanafoo.fr",
    "wandoo.fr",
    # free.fr / sfr.fr / live.fr / laposte.net / numericable / club-internet
    "cegtel.net", "clun-internet.fr", "ffr.fr", "fre.fr", "frer.fr",
    "ive.fr", "lapost.net", "lapote.net", "lapste.net", "numericale.fr",
    "sr.fr",
    # icloud.com
    "iclou.com", "iclopud.com",
}
# --- Comportement Free constaté (à ne pas confondre avec un rebond) ---------
# free.fr applique un `4.0.0 Sender-Verify` : chaque envoi est mis en attente
# puis accepté. Mesuré le 11/12 (day_03, 5 adresses : 3 h 37) et le 13/12
# (day_04 : 14/14 adresses encore `deferred 4.0.0` après 3 h, livrées le 14/12
# à 00:27, après ~16 h). Un 4.x n'est JAMAIS un rebond : ne rien purger, ne pas
# renvoyer, attendre et revérifier. La sonde RCPT ne le voit pas.
# Tout le segment FAI_FR est écarté (BLOCKED_DOMAINS) depuis le 15/12 : trop de
# boîtes fermées (15,8 % de hard sur 139 envoyées, day_01..day_06). Le mécanisme
# reste documenté pour une réintroduction ultérieure à faible volume.

# Boîtes mortes prouvées, toutes sources confondues : si ces fichiers existent,
# leurs adresses sont retirées du pool au prochain passage.
#   rcpt_dead.csv  : sonde RCPT TO (verify_rcpt.py) — 5xx vérifié avant envoi
#   bounce_dead.csv: rebonds réels de campagne (analyze_bounces.py --dead-out),
#                    verdict `hard` uniquement : un 5.7.x / soft n'y entre jamais
DEAD_FILES = (OUT / "rcpt_dead.csv", OUT / "bounce_dead.csv")

# --- Format de sortie : import contacts BillionMail -------------------------
# BillionMail (core/internal/controller/contact/contact_v1_import_contacts.go)
# ne lit QUE trois colonnes dans un CSV d'import :
#   email       (obligatoire)
#   active      (0/1, optionnel)
#   attributes  (objet JSON  ->  map[string]string "attribs")
# Les autres colonnes sont ignorées : le reste des données part donc dans
# "attributes", qui devient les variables de template des campagnes.
KEY_MAP = {
    "prenom": "first_name",
    "nom": "last_name",
    "provider": "provider",
    "quality_score": "quality_score",
    "ville": "city",
    "departement": "department",
}
SRC_COLS = list(KEY_MAP)
ACTIVE_SUBSCRIBED = 1  # 1 = abonné (UI : Default subscription status = Subscribed)


def build_attributes(row: dict) -> str:
    """Sérialise une ligne du pool en JSON d'attributs BillionMail.

    On n'émet jamais de valeur vide : parseJSONAttributes() fait
    ReplaceAll('""', '"') avant json.Unmarshal, donc un {"x": ""} rendrait
    le JSON invalide et les attributs seraient perdus côté serveur.
    """
    attribs = {}
    for src, dst in KEY_MAP.items():
        val = str(row.get(src) or "").strip()
        if val:
            attribs[dst] = val
    return json.dumps(attribs, ensure_ascii=False, separators=(", ", ": "))


def provider(domain: str) -> str:
    d = domain.lower()
    if d in ("gmail.com", "googlemail.com"):
        return "Google"
    if any(k in d for k in ("hotmail", "outlook", "live.", "msn.com")):
        return "Microsoft"
    if "yahoo" in d or "ymail" in d or "rocketmail" in d:
        return "Yahoo"
    if d in ("icloud.com", "me.com", "mac.com"):
        return "Apple"
    if d in ("proton.me", "protonmail.com", "pm.me"):
        return "Proton"          # canari plafonné (REINTRO_RAMP), sinon noyé dans Autres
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


def blocked_mask(dom: pd.Series) -> pd.Series:
    """Vrai si le domaine est écarté du plan, sous-domaines compris.

    `n3.free.fr` ou `reseau.free.fr` échappaient au test d'égalité alors que le
    segment FAI_FR est écarté : on compare aussi le suffixe `.free.fr`.
    """
    d = dom.astype(str).str.lower()
    suffixes = tuple("." + b for b in BLOCKED_DOMAINS)
    return d.isin(BLOCKED_DOMAINS) | d.str.endswith(suffixes)


def load_day(path: Path) -> tuple[list[str], dict[str, int]]:
    """Relit un lot déjà envoyé : (adresses, répartition par fournisseur)."""
    emails: list[str] = []
    counts: dict[str, int] = {}
    if not path.exists():
        return emails, counts
    df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8")
    for row in df.to_dict("records"):
        email = str(row.get("email") or "").strip().lower()
        if not email:
            continue
        emails.append(email)
        fallback = provider(email.split("@")[-1])
        try:
            prov = json.loads(row.get("attributes") or "{}").get("provider", fallback)
        except Exception:
            prov = fallback
        counts[prov] = counts.get(prov, 0) + 1
    return emails, counts


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    df = pd.read_csv(SRC, dtype=str, keep_default_na=False, encoding="utf-8-sig")

    # --- Table d'exclusion (mutuellement exclusive, pour le README) ----------
    invalid = int((df["validation_status"] == "INVALID").sum())
    unknown = int((df["validation_status"] == "UNKNOWN").sum())
    corpus = df[df["validation_status"] == "VALID"]
    rm_disp = int((corpus["is_disposable"] == "true").sum())
    corpus = corpus[corpus["is_disposable"] != "true"]
    rm_role = int((corpus["is_role_account"] == "true").sum())
    corpus = corpus[corpus["is_role_account"] != "true"]
    rm_dup = int((corpus["is_duplicate"] == "true").sum())
    pool = corpus[corpus["is_duplicate"] != "true"].copy()

    pool["domain"] = pool["email"].str.split("@").str[-1].str.lower()
    pool["provider"] = pool["domain"].map(provider)

    # --- Segments écartés (diagnostic du jour 1) ----------------------------
    n_yahoo = int((pool["provider"] == "Yahoo").sum())
    n_apple = int((pool["provider"] == "Apple").sum())
    pool = pool[~pool["provider"].isin(STANDBY_PROVIDERS)]
    n_block = int(blocked_mask(pool["domain"]).sum())
    _bd = pool.loc[blocked_mask(pool["domain"]), "domain"]
    block_o2 = int(_bd.isin({"o2.pl", "tlen.pl"}).sum())
    block_voila = int(_bd.str.endswith(("voila.fr", "voila.com")).sum())
    block_fai = n_block - block_o2 - block_voila
    pool = pool[~blocked_mask(pool["domain"])]
    n_typo = int(pool["domain"].isin(TYPO_DOMAINS).sum())
    pool = pool[~pool["domain"].isin(TYPO_DOMAINS)]

    n_dead = 0
    dead: set[str] = set()
    for dead_file in DEAD_FILES:
        if not dead_file.exists():
            continue
        dead |= set(
            pd.read_csv(dead_file, dtype=str, keep_default_na=False,
                        encoding="utf-8-sig")["email"].str.strip().str.lower()
        )
    if dead:
        mask = pool["email"].str.lower().isin(dead)
        n_dead = int(mask.sum())
        pool = pool[~mask]
        print(f"mortes prouvées : {len(dead)} adresses "
              f"({', '.join(f.name for f in DEAD_FILES if f.exists())}), "
              f"dont {n_dead} encore dans le pool")

    # --- Adresses avec « + » (tag) : BillionMail ne les envoie pas -----------
    # Constat 14-15/12 : les 2 seules adresses jamais vues dans le maillog
    # (romain.coltel+free@gmail.com sur day_05, omar.benzakour+new@gmail.com
    # sur day_06) sont les 2 seules adresses à « + » envoyées. Elles passent
    # l'import (le lot compte bien 700 adresses) mais aucune ligne d'envoi
    # n'apparaît : elles gonflent le lot sans être contactées. Retirées des
    # lots à venir (les jours figés, eux, sont recopiés tels quels).
    mask_plus = pool["email"].str.contains("+", regex=False)
    n_plus = int(mask_plus.sum())
    pool = pool[~mask_plus]

    # --- Jours déjà envoyés : figés (recopiés, adresses sorties du pool) ----
    pinned: list[tuple[int, list[str], dict[str, int]]] = []
    sent_emails: set[str] = set()
    for day in range(1, SENT_DAYS + 1):
        f = OUT / f"day_{day:02d}.csv"
        emails, counts = load_day(f)
        if not emails:
            raise SystemExit(f"{f} introuvable : n'augmente SENT_DAYS que pour "
                             f"des jours réellement envoyés")
        pinned.append((day, emails, counts))
        sent_emails.update(emails)
    n_sent = len(sent_emails)          # adresses du/des jour(s) figé(s)
    pool = pool[~pool["email"].str.lower().isin(sent_emails)]

    # --- Volumes : montée fixe par jour calendaire, puis plateau -------------
    ramp = {RAMP_START_DAY + i: v for i, v in enumerate(RAMP)}
    plateau_days = DAYS - RAMP_START_DAY + 1 - len(ramp)
    pending_ramp = sum(v for d, v in ramp.items() if d > SENT_DAYS)
    dispo = len(pool) - pending_ramp - RESERVE_MIN
    if plateau_days > 0:
        plateau = min(PLATEAU_MAX, dispo // plateau_days)
        if plateau < RAMP[-1]:
            raise SystemExit(f"pool trop petit après nettoyage : plateau calculé "
                             f"à {plateau}/jour (minimum {RAMP[-1]}) — réduire DAYS")
    else:
        # La rampe couvre tout l'horizon : pas de plateau (reprise du 16/12).
        plateau = RAMP[-1]
    VOLUMES = {d: ramp.get(d, plateau) for d in range(SENT_DAYS + 1, DAYS + 1)}
    print(f"pool utile {len(pool)} | -{n_yahoo} Yahoo (stand-by) "
          f"| -{n_apple} Apple (stand-by) "
          f"| -{n_block} domaines bloqués | -{n_typo} domaines fautifs "
          f"| -{n_dead} mortes vérifiées | -{n_plus} adresses « + » "
          f"| -{len(sent_emails)} déjà envoyées "
          f"| plan {len(VOLUMES)} jours, "
          + (f"plateau {plateau}/j sur {plateau_days} j" if plateau_days > 0
             else f"rampe explicite jusqu'au jour {DAYS}")
          + f", Gmail coupé jusqu'au jour {GOOGLE_PAUSE_UNTIL}, plafonné "
            f"ensuite (canaris : {', '.join(f'{p}<={c}' for p, c in reintro_caps(SENT_DAYS + 1).items())})")

    # Contacts les plus récents d'abord (meilleur engagement attendu en chauffe).
    pool["_date"] = pd.to_datetime(
        pool["date_creation"], format="%d/%m/%Y %H:%M", errors="coerce"
    )
    pool["_date"] = pool["_date"].fillna(pool["_date"].min())

    providers = pool["provider"].value_counts().index.tolist()
    for _, _, counts in pinned:      # ex. les 6 Yahoo du jour 1 restent visibles
        for p in counts:
            if p not in providers:
                providers.append(p)
    queues = {
        p: list(pool[pool["provider"] == p].sort_values("_date", ascending=False).index)
        for p in providers
    }
    deck = {p: 0 for p in providers}
    remaining = {p: len(queues[p]) for p in providers}
    pool_prov = {p: remaining[p] for p in providers}    # pour le README (canaris)

    def google_cap(day: int) -> int:
        """Plafond quotidien d'adresses Google (reprise après l'incident Gmail).

        Le pool est à ~57 % Google : laissée libre, la répartition
        proportionnelle renvoie 2 000 Gmail/jour au plateau. Le plafond prend
        le pas sur le tirage : les adresses Google écartées restent dans le
        pool pour les jours suivants (le plafond monte de jour en jour).
        """
        if day <= GOOGLE_PAUSE_UNTIL:
            return 0
        # La pause prime sur la borne de reprise : sans ce max(), repousser la
        # pause de 7 jours sans toucher GOOGLE_RAMP_START ferait sauter le
        # plafond du jour 17 (index 7) à 450, alors qu'il repart de 30.
        i = day - max(GOOGLE_RAMP_START, GOOGLE_PAUSE_UNTIL + 1)
        if i < 0:
            return 0
        return GOOGLE_RAMP[min(i, len(GOOGLE_RAMP) - 1)]

    total_pool = len(pool)
    total_plan = sum(VOLUMES.values())
    assert total_plan <= total_pool, (total_plan, total_pool)

    def draw_day(n: int, caps: dict[str, int] | None = None,
                 floors: dict[str, int] | None = None) -> dict[str, int]:
        """Tire n adresses au prorata du pool restant, plafonds et canaris inclus.

        caps   = plafond par fournisseur (ex. Google) : une part plafonnée est
                 reportée sur les autres fournisseurs proportionnellement à
                 leur pool restant — jamais en boucle tournante (sinon
                 « Autres », qui ne pèse que ~6 % du pool, recevrait un tiers
                 des lots).
        floors = canaris (REINTRO_RAMP) : servis AVANT le tirage, à hauteur
                 exacte du plafond, puis retirés du volume à répartir. Un
                 canari de 20 Yahoo reste 20 Yahoo, quel que soit le poids de
                 Yahoo dans le pool (sinon 15 320 adresses pèseraient ~13 % du
                 lot au lieu de 20).
        """
        caps = caps or {}
        floors = {p: v for p, v in (floors or {}).items() if v > 0}
        if sum(floors.values()) > n:      # canaris > volume du jour : on renonce
            print(f"  (jour {n} : canaris {sum(floors.values())} > volume {n} — "
                  "ignorés)")
            floors = {}
        ceiling = {p: min(remaining[p], caps.get(p, 10 ** 9)) for p in providers}
        alloc = {p: min(floors.get(p, 0), ceiling[p]) for p in providers}
        left = n - sum(alloc.values())
        while left > 0:
            room = {p: ceiling[p] - alloc[p] for p in providers}
            wsum = sum(remaining[p] for p in providers if room[p] > 0)
            if wsum == 0:
                break
            for p in providers:                       # reliquat au prorata
                if room[p] > 0:
                    add = min(left, room[p], int(left * remaining[p] / wsum))
                    alloc[p] += add
                    left -= add
            if left > 0:                              # arrondis : 1 par tête
                room = {p: ceiling[p] - alloc[p] for p in providers}
                for p in sorted(providers, key=lambda p: room[p], reverse=True):
                    if left == 0:
                        break
                    if alloc[p] < ceiling[p]:
                        alloc[p] += 1
                        left -= 1
        if left > 0:
            # Plafond (ou pool) atteint : le lot est plus petit que le volume
            # cible. C'est voulu en reprise — on préfère envoyer moins.
            print(f"  (jour {n} : {left} adresse(s) non attribuée(s) — "
                  f"plafond {', '.join(f'{p}<={c}' for p, c in caps.items())})")
        return alloc

    manifest = []
    used_email: set[str] = set()
    for day, emails, counts in pinned:        # jours déjà envoyés : tels quels
        used_email.update(emails)
        manifest.append(
            {
                "jour": day,
                "fichier": f"day_{day:02d}.csv",
                "volume": len(emails),
                "plafond_google": "",      # jours antérieurs au plafond Gmail
                **{p: int(counts.get(p, 0)) for p in providers},
            }
        )
        print(f"jour {day:02d} day_{day:02d}.csv  {len(emails):5d}  (déjà envoyé, figé)"
              + " " + " ".join(f"{p}:{counts.get(p, 0)}" for p in providers))

    drawn = 0
    for day, n in VOLUMES.items():
        canaris = reintro_caps(day)
        alloc = draw_day(n, {"Google": google_cap(day), **canaris}, canaris)
        idxs: list = []
        for p in providers:
            k = alloc[p]
            start = deck[p]
            part = queues[p][start:start + k]
            deck[p] += k
            remaining[p] -= len(part)
            idxs.extend(part)
        day_df = pool.loc[idxs].sample(frac=1, random_state=day)
        out = pd.DataFrame(
            {
                "email": day_df["email"].values,
                "active": ACTIVE_SUBSCRIBED,
                "attributes": [
                    build_attributes(r) for r in day_df[SRC_COLS].to_dict("records")
                ],
            }
        )
        used_email.update(out["email"].str.lower())
        drawn += len(out)
        fname = f"day_{day:02d}.csv"
        # UTF-8 SANS BOM : avec un BOM, l'en-tête devient "\ufeffemail" et
        # BillionMail répond "required column 'email' not found".
        out.to_csv(OUT / fname, index=False, encoding="utf-8")
        vc = day_df["provider"].value_counts().to_dict()
        manifest.append(
            {
                "jour": day,
                "fichier": fname,
                "volume": len(out),
                "plafond_google": google_cap(day) or 0,
                **{p: int(vc.get(p, 0)) for p in providers},
            }
        )
        print(
            f"jour {day:02d} {fname:12s} {len(out):5d}  "
            + " ".join(f"{p}:{vc.get(p, 0)}" for p in providers)
            + (f"  (Google plafonné à {google_cap(day)})" if vc.get("Google", 0) < google_cap(day) else "")
        )

    assert len(used_email) == drawn + n_sent, (len(used_email), drawn + n_sent)

    man = pd.DataFrame(manifest)
    man.to_csv(OUT / "manifest.csv", index=False, encoding="utf-8-sig")
    # Volume réellement planifié : les plafonds Google peuvent réduire un lot
    # sous son volume cible, c'est le manifest qui fait foi.
    total_plan = int(man.loc[man["jour"] > SENT_DAYS, "volume"].sum())
    autres_plan = int(man.loc[man["jour"] > SENT_DAYS, "Autres"].sum())
    info = dict(
        n_valid=int((df["validation_status"] == "VALID").sum()),
        invalid=invalid, unknown=unknown, rm_disp=rm_disp, rm_role=rm_role,
        rm_dup=rm_dup, n_yahoo=n_yahoo, n_apple=n_apple, n_block=n_block, n_typo=n_typo,
        block_fai=block_fai, block_o2=block_o2, block_voila=block_voila,
        pool_prov=pool_prov,
        n_dead=n_dead, n_plus=n_plus,
        n_sent=n_sent, n_sent_days=SENT_DAYS, total_pool=total_pool,
        total_plan=total_plan, n_dead_files=len(DEAD_FILES),
        # Rampe affichée par le README : jours 8..premier jour du plateau
        # (avant = jours figés, après = plateau), séparateur de milliers français.
        ramp_txt=" → ".join(
            f"{RAMP[d - RAMP_START_DAY]:,}".replace(",", "\u202f")
            for d in range(8, RAMP.index(RAMP[-1]) + RAMP_START_DAY + 1)) + "/jour",
        plateau_day=RAMP.index(RAMP[-1]) + RAMP_START_DAY,
        ramp_delta=total_plan - 35680,
        reset_cost=total_plan - 28720,
        plateau=plateau, plateau_days=plateau_days,
        autres_plan=autres_plan, heures_sonde=autres_plan / 1.2 / 3600,
        google_pause_until=GOOGLE_PAUSE_UNTIL,
        google_ramp_start=GOOGLE_RAMP_START,
        google_resume_day=max(GOOGLE_RAMP_START, GOOGLE_PAUSE_UNTIL + 1),
        google_ramp_end=GOOGLE_RAMP[-1],
    )
    write_readme(man, providers, info)
    print("\nTotal planifié (hors jour(s) déjà envoyé(s)) :", total_plan,
          "/ pool", total_pool, "| réserve", total_pool - total_plan,
          f"| plateau {plateau}/j")


FMT_BLOCK = """## Format des fichiers (import BillionMail)

Chaque `day_XX.csv` est **directement importable dans BillionMail**.
Son importeur ne lit que trois colonnes — `email` (obligatoire), `active` (0/1)
et `attributes` (objet JSON) — et **ignore toutes les autres**. Le reste des
données est donc placé dans `attributes`, qui alimente les variables de
template des campagnes.

| Colonne d'origine | Clé d'attribut BillionMail | Usage |
|---|---|---|
| `email` | champ `email` du contact | adresse d'envoi (obligatoire) |
| `prenom` | `first_name` | personnalisation |
| `nom` | `last_name` | personnalisation |
| `provider` | `provider` | pilotage du débit par fournisseur |
| `quality_score` | `quality_score` | segmentation / priorisation |
| `ville` | `city` | segmentation |
| `departement` | `department` | segmentation |

Exemple de ligne produite :

```csv
email,active,attributes
jean.dupont@gmail.com,1,"{""first_name"": ""Jean"", ""last_name"": ""Dupont"", ""provider"": ""Google"", ""quality_score"": ""100"", ""city"": ""Neuilly Sur Seine"", ""department"": ""92""}"
```

Deux pièges sont évités par le script :

1. **Aucun BOM UTF-8** — avec un BOM, l'en-tête devient `\\ufeffemail` et
   BillionMail répond `required column 'email' not found`.
2. **Aucune valeur d'attribut vide** — avant `json.Unmarshal`,
   `parseJSONAttributes()` remplace chaque paire de guillemets par un seul
   guillemet : une valeur vide (`{"nom": ""}`) rendrait le JSON invalide et
   tous les attributs seraient perdus.

### Procédure d'import

1. BillionMail → **Contacts → Subscribers → Import**.
2. Choisir le **groupe** de destination (obligatoire), mode **Upload file**.
3. Sélectionner le `day_XX.csv` du jour (un seul fichier par jour).
4. Vérifier : *Default subscription status* = **Subscribed**,
   *Data confirmation* = **Confirmed** (sinon les contacts restent « unconfirmed »).
5. Laisser **Overwrite** sur *No* (chaque adresse n'apparaît qu'une fois).

`manifest.csv` reste un fichier de pilotage (volumes + répartition par
fournisseur) : il ne s'importe pas.

"""


def write_readme(man, providers, info: dict) -> None:
    """Rédige un README explicatif (planning + règles d'or + exclusions)."""
    tot = {p: int(man[p].sum()) for p in providers}
    header = ("| Jour | Fichier | Volume | Plafond Gmail | "
              + " | ".join(providers) + " |")
    sep = "|" + "---|" * (4 + len(providers))
    rows_block = "\n".join(
        f"| {rec['jour']:02d} | `{rec['fichier']}` | {rec['volume']} | "
        f"{rec['plafond_google'] if rec['plafond_google'] != '' else '—'} | "
        + " | ".join(str(rec[p]) for p in providers) + " |"
        for rec in man.to_dict("records")
    )
    tot_line = ("| **Total** | | **" + str(info['total_plan'] + info['n_sent']) + "** | | "
                + " | ".join("**" + str(tot[p]) + "**" for p in providers) + " |")
    repart = "\n".join(f"| {p} | {tot[p]} |" for p in providers)
    nfiles = len(man)
    if info.get("plateau_days", 0) > 0:
        volume_line = ("- Plateau quotidien calculé sur le pool restant : "
                       f"**{info['plateau']}/jour**")
    else:
        volume_line = (
            f"- Rampe explicite jusqu'au jour {nfiles} (pas de plateau) : la "
            "réserve ci-dessus est surtout du Google, bridé par le plafond "
            "Gmail — rallonger `DAYS` et `RAMP` pour la replanifier.")

    content = f"""# Plan de chauffe IP (warm-up)

Généré automatiquement à partir de `emails_92_nettoyes.csv` (résultat du nettoyage `email_cleaner`).

## Objectif

Chauffer une IP d'envoi **neuve** en montant le volume **progressivement** sur {nfiles} jours,
avec une liste **propre, dédupliquée et équilibrée** entre fournisseurs. Le but est de
construire une réputation positive (faible taux de rebond et de plainte) **avant**
d'atteindre le volume cible.

## Pool utilisé

- Lignes `VALID` du fichier nettoyé : **{info['n_valid']}**
- Pool de chauffe retenu (VALID, unique, non jetable, non générique) : **{info['total_pool']}**
- Contacts programmés sur les {nfiles} jours : **{info['total_plan'] + info['n_sent']}** (dont **{info['n_sent']}** déjà envoyés sur les **{info['n_sent_days']}** premier(s) jour(s))
- Réserve non planifiée : **{info['total_pool'] - info['total_plan']}** (relances / re-engagement plus tard)
{volume_line}

> Les jours **déjà envoyés** (1..{info['n_sent_days']}) sont **figés** : leurs fichiers sont recopiés tels
> quels et leurs adresses retirées du pool, pour qu'aucune adresse déjà contactée ne
> réapparaisse dans un autre jour. Incrémenter `SENT_DAYS` dans `generate_warmup.py`
> à chaque envoi — la montée reste indexée sur le **jour calendaire**
> (`day_03` = 100, jamais décalé).

### Incident Gmail du 11–16/12 : cause et reprise

`day_07` (691 adresses, dont 405 Google) a rendu **58,5 % de rebond**
(404/691), dont **400 sur 405 Google (98,8 %)**. La liste
est hors de cause — toutes ses adresses sont `VALID`, MX vérifié, quality 100,
aucun doublon, aucun recouvrement avec `day_01..day_06`, aucune boîte morte
connue. C'est **Gmail** qui a bloqué, et le journal en donne la trace exacte :

| Date | Ligne du maillog | Lecture |
|---|---|---|
| 11/12 (day_03) | `421-4.7.28 Gmail has detected an unusual rate of mail originating from your SPF domain [<domaine-pilote> 35]` | 1er **rate-limit du domaine** (pas seulement de l'IP) |
| 13/12 (day_04) | même `4.7.28` sur **17 messages** | la pression monte |
| 15/12 (day_06) | `550-5.7.1 [<ip-pilote>] … unsolicited mail … message has been blocked` (2 messages) | **blocage** : l'IP passe en réputation « unsolicited » |
| 16/12 (day_07) | même `5.7.1` sur **391 messages** = tous les Gmail du lot | le blocage s'applique à **tout Gmail** |

Mesuré le 16/12 (`analyze_bounces.py`, puis `stats_lot.py day_07.csv`) :

| Fournisseur | Envoyés | Rebonds | Taux | dont `policy` | dont `hard` |
|---|---:|---:|---:|---:|---:|
| Google | 405 | 400 | **98,8 %** | 391 (`5.7.1` unsolicited) | 9 (2,2 %) |
| Microsoft | 241 | 0 | **0,0 %** | 0 | 0 |
| Autres | 45 | 4 | 8,9 % | 4 (`5.4.1`/`5.7.1` corporate) | 0 |

Le hard global du lot reste à **1,30 %** (9/691) : la liste n'est pas en cause,
c'est la réputation de l'IP chez Google. **Microsoft n'est pas touché** (0/241) :
la montée continue chez Microsoft et « Autres ». Les 391 adresses Gmail bloquées
sont comptées **envoyées** — on ne les renvoie pas, même après la levée du
blocage. Les 9 `5.1.1` du lot rejoignent `bounce_dead.csv` (53 boîtes mortes
prouvées au total, aucun recouvrement avec le plan restant).

Le déclencheur est le **débit** : chaque lot partait en **une seule rafale**
(relevé sur `postfix/cleanup` du maillog) —

| Lot | Adresses | Injection | Fenêtre |
|---|---:|---|---|
| day_04 (13/12) | 178 | 08:00:02 → 08:00:45 | **43 s** |
| day_05 (14/12) | 389 | 08:00:01 → 08:00:29 | **28 s** |
| day_06 (15/12) | 700 | 08:00:02 → 08:00:45 | **43 s** |

700 messages en 43 s depuis une IP inconnue, c'est plusieurs centaines de
messages par minute : Gmail rate-limite au premier seuil (`4.7.28`) puis
classe le domaine (`5.7.1`) si le rythme ne baisse pas. S'y ajoute la montée
en ×2 chaque jour : Google 20 → 23 → 46 → 92 → 198 → 378 → 405.

**Correctifs appliqués**

1. **Envoi étalé obligatoire, et cadencé par Postfix** : `split_batch.py
   day_XX.csv` découpe le lot en sous-lots horaires
   (`batches/day_XX_p01.csv` …) ; chaque sous-lot a sa **propre tâche**, avec
   `Send time` = l'heure imprimée par le script et `threads` = **1** (Custom).
   BillionMail n'a ni plafond horaire ni plafond quotidien : son débit est
   `threads × 20 msg/s` (Auto = 6 threads = 1 000/min) avec une rafale
   initiale de 10 % — d'où les ~290 livraisons de la minute 08:00 le 17/12,
   les 10 sous-lots ayant été lancés au même instant. Le seul axe temporel est
   `email_tasks.start_time` (une tâche = un départ) ; l'écran « Rate limit »
   du domaine (`domain.rate_limit`, 12/s par défaut) est une colonne qu'aucun
   code du moteur 4.9.3 ne lit, et le module IP warm-up intégré suit son propre
   plan (1 000 mails le 1er jour), il n'est pas branché sur ces lots. Le frein réel est dans
   `/opt/BillionMail/conf/postfix/main.cf` :
   `default_destination_recipient_limit = 1`,
   `default_destination_rate_delay = 6s`,
   `default_destination_concurrency_limit = 2` → 10 msg/min par domaine de
   destination ; contrôle : `./check_pacing.sh root@<ip-pilote>`.
2. **Gmail coupé net aux jours 8 à {info['google_pause_until']}** (0 adresse
   Google ; le pool étant à ~57 % Google, c'est cette part qui a fait classer
   l'IP) — la pause devait
   courir jusqu'au jour 14, elle a été **écourtée le 28/12** : 13 jours après le
   `5.7.1` du 15/12, durée typique d'une sanction de réputation. **Le pari a
   été perdu le 29/12** : `day_10` a rendu 30 Gmail sur 30 en `550 5.7.1
   [<ip-pilote> …] very low reputation of the sending domain`. La pause est
   donc **repoussée au jour {info['google_pause_until']}** (retour à 16, soit
   +7 jours), et le jour {info['google_resume_day']} n'est **qu'une sonde**.
   Plafond quotidien progressif à partir du jour {info['google_resume_day']} :
   30, 50,
   80, 120, 180, 260, 350, 450, 550, 650, 750, 850, 950, 1 050, 1 200 puis
   {info['google_ramp_end']}/jour. Sans plafond, le pool (~57 % Google)
   renvoyait ~2 000 Gmail/jour au plateau.
3. **Continuité Microsoft, pas de retour à 150.** Les jours 8 à
   {info['google_pause_until']} sont à 0 Google, donc 100 % Microsoft +
   « Autres » : le volume de ces jours ne concerne que le canal qui n'est
   **pas** bloqué. La rampe repart donc de ce
   que ce canal venait d'encaisser sans un seul rebond (`day_07` : 241
   Microsoft + 45 Autres = 286 messages, Microsoft 0/241) :
   {info['ramp_txt']} (pas +100/jour). Un reset à 150
   aurait fait reculer le seul canal sain et coûté {info['reset_cost']} contacts
   sur le plan ({info['total_plan']} programmés hors jours figés, contre 28 720
   avec l'ancien palier). Seuls le **plafond Gmail** et, depuis le jour 10, les
   **canaris** (voir ci-dessous) contraignent encore la montée.
   **Rattrapage du 30/12** : le jour 11 est doublé (1 002 = 2 × 501, volume de
   `day_10`) puis la rampe avance de +100/jour — plateau de {info['plateau']}/jour
   atteint au jour {info['plateau_day']} au lieu du jour 30 (+{info['ramp_delta']}
   contacts sur le plan). Il porte à 0 Google, donc **uniquement sur Microsoft**,
   et **jamais en rafale** : `python3 split_batch.py day_11.csv --size 46`
   (22 sous-lots → même profil par minute que `day_10`, 38 messages/minute au
   pic). Plafond du rattrapage : le pool **Microsoft** (~29 000 adresses) est
   la seule ressource tant que Gmail est bloqué — au-delà de ~39 000 contacts
   sur les jours 11–30, les derniers jours ne se remplissent plus. Pour aller
   plus vite, il faut la sonde Gmail du jour {info['google_resume_day']}, pas du
   volume.
4. **Alertes réputation** dans `stats_lot.py` : chaque `4.7.28` et chaque
   `5.7.1` de blocage Gmail est compté et affiché à chaque lecture du journal —
   `unsolicited` **et** `very low reputation of the sending domain`, le libellé
   employé depuis le 29/12. Ce second motif manquait : 32 lignes de `day_10`
   étaient passées sans alerte le 30/12.

**Reprendre Gmail = une sonde, pas une date.** Le blocage est une sanction de
réputation (d'abord d'IP : `unsolicited mail` le 15/12 ; désormais du domaine :
`very low reputation of the sending domain` le 29/12), levée par Google sans
préavis, le plus souvent en 1 à 3 semaines. Le jour {info['google_resume_day']}
où le plafond Gmail redevient > 0 n'est donc qu'une **date d'essai** :

1. envoyer **un seul** message vers une boîte Gmail à toi, par le même chemin
   que les lots (lot de 1 adresse importé dans BillionMail) ;
2. `./fetch_bounces.sh root@<ip-pilote>` puis lire la réponse du message :
   - `status=sent (250 2.0.0 OK …)` → Gmail accepte de nouveau : la montée
     plafonnée (30/j au jour {info['google_resume_day']}) peut démarrer ;
   - `dsn=5.7.1 … unsolicited mail` **ou** `… very low reputation of the
     sending domain` → le blocage tient : incrémenter `GOOGLE_PAUSE_UNTIL` de
     7 jours dans `generate_warmup.py` (9 → 16 le 30/12), relancer
     `generate_warmup.py` (les jours non envoyés sont recalculés, les jours
     figés ne bougent pas), et ne plus rien envoyer à Gmail d'ici là ;
3. `python3 stats_lot.py day_XX.csv` affiche l'alerte `5.7.1 blocage Gmail` à
   chaque lecture : tant qu'elle sort, **aucun envoi Gmail**.

**Leçon du 30/12.** La reprise du jour 10 a été décidée sans sonde : `day_10`
est parti avec ses 30 adresses Gmail, toutes rejetées. Règle qui en découle :
*tant que la sonde de 1 message n'a pas rendu `250 2.0.0 OK`, le lot du jour se
prépare sans Google*. Le volume n'attend pas pour autant : du jour 8 au jour
{info['google_pause_until']} les lots sont à **0 Google** (Microsoft +
« Autres » + canaris) ; Gmail ne revient qu'au jour
{info['google_resume_day']}, sous plafond, et après la sonde.

### Réintégration des canaux en pause (canaris, à partir du jour 10)

Le 28/12, quatre canaux écartés depuis les jours 1–6 sont revenus **en canari** :
le plafond du jour est aussi un plancher du tirage (le canal est servi à
hauteur exacte du plafond, le reste du lot va à Microsoft et « Autres »), et le
**volume du jour ne bouge pas** — les canaris sont pris dedans.

Mesures de `day_10` (29/12) : **Yahoo 2 hard sur 20 (10 %)**, **Apple 13/13
rejetés**, **Google 30/30 bloqués**. Les trois repassent donc en stand-by le
30/12 ; ne restent en canari que Proton et orange/wanadoo.

| Canal | Pool restant | Cap | Constat qui avait fait mettre en pause | Décision (30/12) |
|---|---:|---:|---|---|
| **Google** | {info['pool_prov']['Google']} | 0 | `550 5.7.1 [<ip-pilote>] … unsolicited mail` (15/12), 391/405 sur `day_07` ; re-chute le 29/12 : 30/30 en `very low reputation of the sending domain` | **pause jusqu'au jour {info['google_pause_until']}**, puis canari 30 → {info['google_ramp_end']}/j **après sonde** |
| **orange.fr / wanadoo.fr** | {info['pool_prov']['FAI_FR']} | 30 | `421 refused to talk to me` = refus de **connexion** imputable à l'IP, pas aux boîtes | canari maintenu, 30 → 120/j (`day_10` : 0 hard sur 30, 30 différés) |
| **Proton** (`proton.me`) | {info['pool_prov']['Proton']} | 10 | `554 5.7.1 rejected by rspamd filter`, 4 rejets consécutifs | canari maintenu, 10 → 30/j (`day_10` : 0 hard sur 9) |

**Ce qui reste écarté, et pourquoi** (rien de cela ne se répare en attendant :
réintégrer ne ferait que salir la liste) :

| Segment | Volume | Motif |
|---|---:|---|
| **Yahoo** (`yahoo.fr`, `yahoo.com`, `ymail`, `rocketmail`) | {info['n_yahoo']} | `day_10` : 2 hard sur 20 = **10 %** (`552 mailbox not found`, `5.0.0 mailbox disabled`), rejet en **fin de DATA** donc invisible pour une sonde RCPT. Canari retiré le 30/12 |
| **Apple** (`icloud.com`, `me.com`, `mac.com`) | {info['n_apple']} | `day_10` : **13/13** en `554 5.7.1 [HM08] Message rejected due to local policy`. Filtre interne hostile, et rien à mesurer de plus : canari retiré le 30/12 |
| **free.fr / sfr.fr / laposte / bbox / neuf / club-internet / aliceadsl / numericable / noos / cegetel / 9online …** | {info['block_fai']} | 15/12 : `day_06` rend 13 hard sur ses 41 FAI_FR (laposte.net 3, bbox.fr 3, neuf.fr 3, club-internet 1, aliceadsl 1, noos 1, cegetel 1) ; cumul `day_01..day_06` : **15,8 % de hard** (22/139) contre 1,68 % hors FAI → **boîtes fermées ou abandonnées**, pas un rejet d'IP. Réintégration = re-sonder d'abord (`RCPT TO`), à faible volume |
| **o2.pl / tlen.pl** | {info['block_o2']} | `550 … [IP:<ip-pilote>] … administrativement` : IP bloquée chez ce FAI |
| **voila.fr / voila.com** | {info['block_voila']} | `550 5.4.6 mail for voila.fr loops back to myself` : service fermé, 100 % de rebond |

Total retiré par liste noire de domaines : **{info['n_block']}** adresses,
plus **{info['n_typo']}** sur des domaines fautifs (voir ci-dessous).

### Ce qui a été exclu (et pourquoi)

| Catégorie exclue | Volume | Raison |
|---|---:|---|
| Boîtes mortes prouvées | {info['n_dead']} | 5xx vérifié : sonde `RCPT TO` **ou** rebond `hard` de campagne (`analyze_bounces.py --dead-out`) — ne jamais réimporter |
| Domaines fautifs (`yzhoo.fr`, `lapost.net`, `gamil.com`…) | {info['n_typo']} | Fautes de frappe d'un grand fournisseur : domaine squatté, la sonde RCPT le renvoie `OK` (250 pour tout), donc **invisible au sondage** — piège à spam probable |
| Domaines en liste noire | {info['n_block']} | Rejets de politique/contenu ou blocage d'IP (voir ci-dessus) |
| Adresses avec `+` (tag) | {info['n_plus']} | BillionMail ne les envoie pas : `romain.coltel+free@gmail.com` (day_05) et `omar.benzakour+new@gmail.com` (day_06) sont les 2 seules adresses jamais vues dans le maillog |
| `INVALID` | {info['invalid']} | Rejet définitif (syntaxe, NXDOMAIN, null MX…) |
| `UNKNOWN` | {info['unknown']} | DNS incertain (timeout/nameservers) — à rejouer, jamais invalidé |
| Domaines jetables | {info['rm_disp']} | Boîtes temporaires, engagement nul, mauvais signaux |
| Comptes génériques (`info@`, `contact@`…) | {info['rm_role']} | N'ouvrent pas → inutiles pour bâtir la réputation |
| Doublons | {info['rm_dup']} | Même adresse déjà retenue une fois |

## Règles d'or de la chauffe

1. **Un seul fichier par jour**, dans l'ordre (`day_01`, `day_02`, …). Ne jamais sauter ni dépasser le volume du jour.
2. **Espacer les envois sur la journée** (pas de rafale) : `python3 split_batch.py day_XX.csv` puis, pour chaque sous-lot de `batches/`, 1 import (1 groupe) **et** 1 tâche avec `Send time` = l'heure imprimée et `threads` = 1 (jamais le lot entier d'un coup, jamais deux sous-lots au même instant — c'est ce qui a fait classer Gmail le 16/12). Au-delà de 300 adresses, borner la taille : `python3 split_batch.py day_XX.csv --size 50` (le script vérifie qu'il reste ≥ 20 min entre deux imports). Tout est automatisé : `python3 schedule_day.py day_XX.csv --copy-from-task <id du jour précédent> --api https://hote/<safepath> --user admin --apply` crée les groupes, importe les sous-lots et programme les N tâches (`threads` = 1, `warmup` = 0) par l'API du panneau ; sans `--apply` c'est une simulation.
3. **Surveiller chaque jour** : rebonds < 2-3 %, plaintes < 0,1 %. Si un seuil est franchi, **ne pas augmenter** (voire revenir au volume du jour précédent).
4. **Ne réutiliser aucun contact** : chaque adresse n'apparaît qu'une seule fois dans tout le plan (déjà garanti).
5. **Envoyer un contenu légitime et attendu** ; les contacts les plus **récents** sont servis en premier (tri du plus récent au plus ancien au sein de chaque fournisseur).
6. **Arrêter la montée** en cas de dégradation de délivrabilité (spam, plaintes, rebonds en hausse).

## Le planning ({nfiles} jours)

{header}
{sep}
{rows_block}
{tot_line}

> **Plafond Gmail** = nombre maximal d'adresses `gmail.com` / `googlemail.com`
> du jour. Il vaut 0 jusqu'au jour {info['google_pause_until']} inclus (blocage
> `5.7.1 unsolicited` confirmé le 16/12 sur tout Gmail, **toujours actif le 29/12**
> sous le libellé `very low reputation of the sending domain` : 30 Gmail sur 30
> rejetés — la levée se **sonde**, voir « Incident Gmail »), puis monte de 30 à
> {info['google_ramp_end']}/jour à partir du jour {info['google_resume_day']}.
> Les jours sans plafond (—) sont les jours déjà envoyés. Un jour dont la colonne
> Google est inférieure au volume × 57 % est un jour **bridé** : le reste part
> chez Microsoft et « Autres », jamais chez Gmail.

## Répartition globale sur la période

| Fournisseur | Contacts |
|---|---:|
{repart}

## Boucle de nettoyage avant envoi (sonde RCPT)

Le pool contient encore des boîtes mortes que seul un `RCPT TO` révèle
(`550 5.1.1 User unknown` chez sfr.fr, `550 mailbox unavailable` chez free.fr).
Chaque jour, avant d'envoyer :

0. **Rapatrier les rebonds de la veille** (export BillionMail → `bounce.csv`) :

   ```sh
   python3 analyze_bounces.py --bounces bounce.csv --dead-out bounce_dead.csv
   ```

   `--dead-out` n'écrit que les verdicts `hard` (boîte inexistante : `5.1.x`,
   `5.5.0 mailbox unavailable`, `5.0.0 mailbox disabled/not found`). Un `5.7.x`
   est un refus de **politique** — il accuse notre IP, pas le destinataire — et
   n'entre jamais dans cette liste. `bounce_dead.csv` est relu
   automatiquement par la génération et par `prune_dead.py`, comme
   `rcpt_dead.csv`.
1. **Sonder le lot du jour** depuis le VPS (seul à avoir le port 25 sortant) :
   `./probe_on_vps.sh root@<ip> day_XX.csv` — envoie la sonde, la lance, rapatrie
   `rcpt_results.csv` / `rcpt_dead.csv` / `rcpt_summary.txt`. Reprise possible en
   relançant la même commande (les verdicts définitifs sont sautés).
2. **Ébarber le lot**, sans le retirer au sort :
   `python3 prune_dead.py day_XX.csv` — supprime *uniquement* les lignes mortes
   (`rcpt_dead.csv` **et** `bounce_dead.csv`), en préservant l'ordre et le format.
   Le lot passe de 50 à 46 adresses : sans conséquence sur un palier de chauffe,
   et la sonde payée n'est pas jetée.
   ⚠ Ne **pas** relancer `generate_warmup.py` entre la sonde et l'envoi : il
   retirerait AUSSI les adresses saines du lot (tirage aléatoire) et
   invaliderait la sonde.
3. **Valider le lot** juste avant l'import : `python3 check_lot.py day_XX.csv`
   refait tous les contrôles (BOM, en-tête, `active`, doublons, chevauchement
   avec les lots déjà envoyés, mortes connues, domaines écartés) et sort en
   code 1 si le fichier n'est pas importable.
4. **Envoyer**, puis incrémenter `SENT_DAYS` et relancer `generate_warmup.py` :
   à ce moment-là les mortes connues sont exclues du pool entier et le plateau
   quotidien est recalculé automatiquement. La montée étant indexée sur le jour
   calendaire, `day_03` vaut 100 que `SENT_DAYS` vaille 1 ou 2.

Verdicts possibles : `OK`, `DEAD` (5xx sur la boîte), `TEMP` (greylist — rejoué),
`ERROR` (session refusée — rejouée), `CATCHALL` (domaine accepte-tout) et
`POLICY` (5xx causé par **notre** IP, ex. `5.7.1` ou le cas `postmaster.mail.com` :
jamais classé mort, l'adresse reste dans le plan).

### Priorités de sondage (mesuré le 15/12, day_01..day_06)

| Segment | Envoyées | Hard | Taux | Suivi |
|---|---:|---:|---:|---|
| FAI_FR | 139 | 22 | 15,8 % | écarté (voir ci-dessus) |
| Google | 757 | 14 | 1,85 % | sonde **épargnée** (`--skip-google`) |
| Microsoft | 457 | 5 | 1,09 % | 14 sondées au jour 2 : 0 décès |
| Autres | 98 | 3 | 3,06 % | sonde **prioritaire** |

Seul segment à la fois non épargné et non mesuré : **Autres** (petits fournisseurs
et domaines d'entreprise) — {info['autres_plan']} adresses du plan non envoyé,
≈{info['heures_sonde']:.0f} h de sonde à 1,2/s. Sonder en priorité, donc :

```sh
FRESH=1 ./probe_on_vps.sh root@<ip> day_07.csv ... day_30.csv -- --skip-google --skip-yahoo --skip-microsoft --rate 1.2
```

Limite connue : Yahoo rejette en **fin de DATA**, une sonde `RCPT` le déclarerait
valide à tort — d'où son stand-by ci-dessus. Les domaines *catch-all* sont
marqués `CATCHALL` (ni morts ni valides) et laissés dans le plan.

{FMT_BLOCK}
## Fichiers du dossier

- `day_01.csv` … `day_{nfiles:02d}.csv` — les lots quotidiens, dans l'ordre.
- `manifest.csv` — volumes et répartition par fournisseur, jour par jour.
- `README.md` — ce document.
- `generate_warmup.py` — script de génération (reproductible).
- `verify_rcpt.py` — sonde SMTP `RCPT TO` à lancer sur le VPS pour éliminer les
  boîtes mortes avant envoi ; produit `rcpt_dead.csv`.
- `analyze_bounces.py` — analyse les rebonds de campagne ; `--dead-out` produit
  `bounce_dead.csv` (verdicts `hard` seulement).
- `rcpt_dead.csv` / `bounce_dead.csv` — boîtes mortes prouvées, relues à la
  génération et par `prune_dead.py`. Jamais versionnées.
- `prune_dead.py` — retire les mortes d'un lot **sans** le retirer au sort
  (à lancer après la sonde, juste avant l'envoi).
- `split_batch.py` — découpe un lot en sous-lots horaires
  (`batches/day_XX_p01.csv`…) pour un envoi **étalé** : l'heure imprimée est
  le « Send time » de la tâche (threads = 1) ; le lot d'origine n'est pas
  modifié (c'est lui que lisent `check_lot.py` et `stats_lot.py`).
- `schedule_day.py` — automatise tout ce qui précède via l'API du panneau :
  découpe, crée les groupes (import CSV), programme les tâches (`threads` = 1,
  `warmup` = 0, `start_time` = l'heure imprimée, `remark` = `day_XX_pNN`) ;
  simulation par défaut, `--apply` pour créer, refuse une heure déjà passée.
- `check_pacing.sh` — relevé **lecture seule** de la cadence sur le VPS
  (Postfix `rate_delay` et défauts, `threads` des lots, cadence observée par
  `recipient_info.sent_time`, `domain.rate_limit`, compteurs Redis du
  warm-up) → `pacing_report.txt`.
- `check_lot.py` — **validation avant envoi** : BOM, CRLF, en-tête, `active`,
  doublons, chevauchement avec les lots antérieurs, mortes connues, domaines
  écartés (lus dans ce script), attributs JSON vides. Sort en code 1 si le lot
  n'est pas importable.
- `fetch_bounces.sh` — rapatrie le maillog Postfix du VPS et reconstruit
  `bounce.csv` (`parse_postfix_bounce.py`, fusion sans perte).
- `stats_lot.py` — pouls d'un lot vu du maillog : `sent` / `deferred` / `bounced`,
  DSN des rejets. `python3 stats_lot.py day_XX.csv` ou `--days 5`. Un 4.x est
  une attente, pas un rebond (Free Sender-Verify, Gmail 4.2.2 boîte pleine).
- `probe_on_vps.sh` — enchaîne envoi de la sonde au VPS, exécution et rapatriement.
- `test_verify_rcpt.py` — tests de la sonde (serveurs SMTP factices, aucun envoi).

> Plan indicatif : à adapter à ton volume habituel et à ta réputation de départ.
> En cas de doute, ralentis la montée — mieux vaut chauffer trop lentement que trop vite.
"""
    (OUT / "README.md").write_text(content, encoding="utf-8")


if __name__ == "__main__":
    main()
