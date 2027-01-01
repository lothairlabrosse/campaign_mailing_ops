# campaign_mailing_ops

Standardisation d'un parc de VPS d'envoi **BillionMail 4.9.3** — **1 VPS = 1
domaine** — : nettoyage des listes, chauffe de 6 jours, envoi par sous-lots,
relevé quotidien, rebonds et gates d'arrêt automatiques.

Le dépôt **ne contient ni donnée personnelle ni secret** (pas de liste, pas de
mot de passe, pas d'IP réelle) : l'inventaire réel reste sur le poste
(`inventory/servers.local.yaml`, gitignoré).

## Arborescence

| Chemin | Rôle |
|---|---|
| `inventory/servers.sample.yaml` | gabarit de l'inventaire : 1 entrée = 1 VPS = 1 domaine |
| `inventory/servers.local.yaml` | inventaire réel — **gitignoré** (`cp` du gabarit) |
| `ramp/ramp_6d.yaml` | gabarit de chauffe 6 jours : plafonds par canal et par jour |
| `shared/pool/` | registre de réservation des contacts (1 contact → 1 seul serveur) |
| `lots/` | lots du jour par VPS (`lots/<vps>_j<N>.csv`) — **gitignoré** |
| `state/gates.json` | verdicts du contrôle du soir (`lib/gate_evening.py`), relus par `plan_6d.py` au jour suivant — **gitignoré** |
| `lib/` | copie de la machinerie éprouvée sur le pilote (`warm_ip`) — voir `lib/PROVENANCE.md` |

## Règles d'or (héritées de l'incident pilote)

1. **Jamais plus de ×2 d'un jour sur l'autre** (total envoyé par serveur). Une
   rafale (691 mails en 43 s) a suffi à faire classer le domaine.
2. **Gmail est plafonné à 10 % du total du jour**, réparti sur tous les
   sous-lots (ordre stratifié : chaque sous-lot porte ≈ 10 % de Gmail, jamais
   un sous-lot « tout Gmail » — une rafale a suffi à faire classer le domaine).
   La sonde RCPT n'est **pas** un prérequis : les adresses sortent du nettoyage
   syntaxe + MX de `email_cleaner` (`VALID` = domaine joignable, pas boîte
   existante) ; `lib/verify_rcpt.py` reste disponible, en option.
3. **Yahoo et Apple : 0.** Yahoo ≈ 10 % de hard ; Apple : 13/13 en
   `554 5.7.1 [HM08]`. Stand-by jusqu'à nouvel ordre.
4. **FAI_FR = canari** : `orange.fr` / `wanadoo.fr` seulement (free/sfr exclus,
   blocage administratif de l'IP).
5. **Un `4.x` n'est jamais un rebond** ; un `5.7.x` n'invalide **jamais** une
   adresse (c'est l'IP ou le domaine qui est en cause).
6. **Gates** : hard > 2 % → gel du canal ; > 5 % → arrêt du canal ; un seul
   `5.7.1` → coupure + sonde à J+7 ; `4.7.28` → plus aucune augmentation ;
   plaintes < 0,1 % ; DNSBL vérifié chaque jour.
7. **Postfix reste bridé** (`default_destination_recipient_limit=1`,
   `rate_delay=6s`, `concurrency=2`) : ~10 msg/min vers un même domaine de
   destination. C'est ce bridage qui étale la part Gmail du jour (640 au J6
   ≈ 64 min) ; les sous-lots lissent l'injection, ils ne remplacent pas le
   bridage.
8. **1 tâche = 1 sous-lot** : `threads=1`, `warmup=0`, `start_time` échelonné
   (`lib/schedule_day.py`), 6 à 45 sous-lots par jour et par VPS (≈ 60
   adresses, ≥ 20 min d'écart, 06:30 → 21:30 — `split:` de `ramp/ramp_6d.yaml`). BillionMail
   n'a pas de plafond journalier : le seul axe temporel est
   `email_tasks.start_time`.

## Chiffres de référence — rampe 6 jours, par VPS

Voir `ramp/ramp_6d.yaml` (source de vérité) :

| Jour | Total | hors Google | Gmail | FAI_FR (canari) |
|---:|---:|---:|---:|---:|
| 1 | 200 | 180 | 20 | 0 |
| 2 | 400 | 330 | 40 | 30 |
| 3 | 800 | 690 | 80 | 30 |
| 4 | 1 600 | 1 410 | 160 | 30 |
| 5 | 3 200 | 2 850 | 320 | 30 |
| 6 | 6 400 | 5 730 | 640 | 30 |
| **Σ** | **12 600** | **11 190** | **1 260** | **150** |

× 5 VPS : **63 000** contacts = 55 950 hors Google + 6 300 Gmail + 750 FAI_FR.
Fenêtre d'envoi 06:30 → 21:30 (15 h) ⇒ **45 sous-lots au maximum** par jour et
par VPS (plancher de 20 min entre deux sous-lots). J5 et J6 sont au plafond :
45 sous-lots de 72 (J5) et 143 (J6) adresses.

## Deux clients, deux lots d'adresses

Les 5 VPS servent **2 clients** ; une adresse ne franchit jamais la frontière
entre les deux (1 contact → 1 seul serveur, et ici 1 seul client). Le champ
`client` de l'inventaire porte l'affectation :

| Client | VPS | Listes | Envoyables | hors Google | Gmail | FAI_FR canari | Besoin hors Google |
|---|---|---|---:|---:|---:|---:|---:|
| `client01` | vps03–vps05 | `liste_mail_campagne.csv` + `complement_liste_chauffe_meilleurassurance.csv` | 123 798 | 42 309 | 49 522 | 31 967 | 33 570 → **79 %** |
| `client02` | vps01–vps02 | `deuxieme_complement_SFR.txt` | 81 028 | 28 527 | 45 999 | 6 502 | 22 380 → **78 %** |

Chiffres du 31/12, lus dans `shared/pool/pool.csv` (265 262 adresses) :
dédoublonné, MX confirmé par `email_cleaner`, jetables et comptes génériques
retirés. Canaux : `hors Google` = Microsoft + Autres + Proton, `Gmail` =
google, `FAI_FR` = orange.fr + wanadoo.fr. Restent **60 436 adresses
exclues** de l'envoi (40 443 free/sfr & autres FAI, 17 411 yahoo, 2 582 apple).
**439 adresses** de `deuxieme_complement_SFR.txt` figuraient déjà dans les
listes du client 1 : elles lui restent acquises. La liste A seule ne couvrait
pas les 3 VPS du client 1 — le complément
`complement_liste_chauffe_meilleurassurance.csv` (opt-in daté) comble le
manque. Les quotas Gmail (10 %) et FAI_FR (30/j) sont tenus avec une marge
confortable : 7,6 % / 1,4 % côté client 1, 5,5 % / 4,6 % côté client 2.

Le facteur limitant n'est donc plus le stock mais **la qualité** (listes de 3 à
6 ans, consentement non tracé pour 75 % de la liste A). Le seul filtre déjà
passé est le nettoyage syntaxe + MX de `email_cleaner` : il garantit que le
domaine accepte le courrier, pas que la boîte existe. D'où les **gates
automatiques du soir** (livrées en P5, ci-dessous) : sans elles, le jour 5
(2 850 hors Google par VPS) dépasse déjà le maximum prévu sur le pilote
(2 600/j). Une sonde RCPT avant J5 reste possible mais n'est pas exigée.

## P1 — le pool et le lot du jour

`shared/pool/pool.csv` est reconstruit par `shared/pool/build_pool.py` à partir
des trois sources nettoyées (détail dans `shared/pool/README.md`). Le lot du
jour de chaque VPS sort de `lib/plan_6d.py`, qui lit **toutes** ses valeurs dans
`ramp/ramp_6d.yaml` (YAML lu par `lib/simple_yaml.py` : ni PyYAML sur le poste
ni dans le venv, donc aucune dépendance à installer).

```bash
# simulation (rien n'est écrit) : ce que vps01 enverrait au jour 3
python3 lib/plan_6d.py vps01 3

# écriture du lot + réservation dans shared/pool/claims.csv
python3 lib/plan_6d.py vps01 3 --commit

# réécriture d'un lot déjà généré (remplace ses réclamations)
python3 lib/plan_6d.py vps01 3 --commit --force

# découpage en sous-lots échelonnés 06:30 → 21:30, puis import BillionMail
python3 lib/split_batch.py lots/vps01_j3.csv --parts 14
```

Ce que le générateur garantit :

- **jamais deux fois la même adresse** : `shared/pool/claims.csv`
  (`claimed_at,server_id,day,email,provider,source`) fait foi ; une adresse
  réclamée ne ressort ni un autre jour ni sur un autre VPS ;
- **le bon vivier** : uniquement les adresses du `client` du serveur,
  `exclusion != 1`, dans le canal demandé (hors Google = Microsoft + Autres +
  Proton, Gmail = google, FAI_FR = orange.fr / wanadoo.fr) ;
- **ordre stratifié** : les adresses Gmail sont placées toutes les N/G lignes
  (`p_i = floor((i + 0,5) · n / k)`), donc aucun sous-lot contigu ne dépasse la
  part du jour — mesuré sur le J6 (45 sous-lots de 142) : 15/142 = **10,6 %** au
  pire, 10,00 % en moyenne ;
- **format BillionMail** : `email,active,attributes` (UTF-8 sans BOM, `active=1`,
  `provider` au libellé du pilote — `Google`, `Microsoft`, `Proton`, `Autres`,
  `FAI_FR`, jamais le canal de la rampe — et aucune valeur vide dans le JSON :
  `parseJSONAttributes()` remplace `""` par `"` avant `json.Unmarshal`) ;
  `split_batch.py` et `schedule_day.py` attendent ces trois colonnes ;
- **code retour 2** si la rampe est incohérente, si le lot existe déjà sans
  `--force`, ou si `--parts` dépasse 45 (la fenêtre 06:30 → 21:30 ne laisse plus
  20 min entre deux sous-lots).

Répétition à blanc des 30 lots (5 VPS × 6 jours) : **63 000** adresses, 0
doublon, aucun avertissement de plafond Gmail ni de stock. Consommation du stock
après le J6 :

| Client | hors Google | Gmail | FAI_FR canari |
|---|---|---|---|
| `client01` | 33 570 / 42 309 (**79 %**, reste 8 739) | 3 780 / 49 522 (8 %) | 450 / 31 967 (1 %) |
| `client02` | 22 380 / 28 527 (**78 %**, reste 6 147) | 2 520 / 45 999 (5 %) | 300 / 6 502 (5 %) |

## P5 — le contrôle du soir et le gel automatique

Chaque soir, le maillog du VPS est rapatrié, puis confronté au lot du jour par
`lib/gate_evening.py` : un verdict **par canal**, avec les seuls seuils de
`gates:` (aucun chiffre en dur).

```bash
# un maillog par VPS (chemin relatif à lib/, que fetch_bounces.sh crée au besoin)
./lib/fetch_bounces.sh root@<ip> maillogs/vps01.txt
python3 lib/gate_evening.py vps01 3                    # simulation
python3 lib/gate_evening.py vps01 3 --commit           # → state/gates.json
python3 lib/gate_evening.py vps01 3 --complaints 2 --dnsbl clean
python3 lib/plan_6d.py vps01 4                         # le verdict pilote J+1
python3 lib/test_gate_evening.py                       # vérification (pool synthétique, /tmp)
```

| Verdict | Déclencheur (`gates:`) | Effet sur le lot du lendemain |
|---|---|---|
| `stop` | un seul DSN `5.7.1`, ou hard > 5 %, ou plaintes > 0,1 % | canal retiré du lot |
| `freeze` | hard > 2 %, ou serveur sur une liste noire (`--dnsbl listed`) | canal retiré du lot |
| `no_growth` | un DSN `4.7.28` (rate-limit) | volume plafonné à celui de la veille |
| `ok` / `n/a` | aucun signal, ou moins de 50 envois dans le canal | la rampe s'applique |

Ce que le contrôle garantit :

- **le taux ne compte que ce qui prouve quelque chose** : un `4.x` (deferred,
  quota) n'est jamais un rebond, un `5.7.x` est classé `policy` (il accuse
  l'IP expéditrice, pas la boîte) ; seul le `hard` (5.1.x, « user unknown »)
  fait le taux, divisé par le volume du canal dans le lot ;
- **les 5.7.1 passent avant `min_sample`** : sur un canal à 30 envois (le
  canari FAI_FR), un seul blocage suffit à le couper ;
- **Gmail reste plafonné** : si un canal est réduit, le total du jour baisse et
  Gmail est re-plafonné à 10 % du nouveau total (sinon 160 sur 880 = 18 % — la
  rafale qui a fait classer le domaine du pilote) ;
- **J+1 seulement** : l'état d'un jour J ne pilote jamais le jour J (sinon le
  lot se jugerait lui-même) ; un état illisible est ignoré, la rampe reprend
  ses droits ; tous les canaux gelés → **code retour 3**, rien n'est généré ;
- **rien d'automatique côté réseaux** : `--dnsbl` et `--complaints` sont des
  entrées manuelles (le script n'interroge ni liste noire ni boîte de plaintes).

## P4 — programmation des sous-lots par serveur

`lib/schedule_day.py` crée dans le panneau BillionMail du VPS les groupes et
les tâches programmées du lot du jour (une tâche par sous-lot, à l'heure
calculée sur la fenêtre 06:30 → 21:30). Avec l'inventaire, `--server` remplace
`--api` / `--user` : `api.base` + `api.safepath` et `api.user` sont lus dans
`inventory/servers.local.yaml` (repli : `servers.sample.yaml`), et le mot de
passe dans la variable d'environnement nommée par `api.password_env` — jamais
sur la ligne de commande, jamais dans un fichier du dépôt.

```bash
python3 lib/schedule_day.py lots/vps01_j3.csv --server vps01 --copy-from-task 41   # simulation
BM_PASSWORD_VPS01=... python3 lib/schedule_day.py lots/vps01_j3.csv \
    --server vps01 --copy-from-task 41 --apply
python3 lib/test_schedule_day.py                                                   # vérification
```

Le mot de passe, en pratique (jamais dans un fichier du dépôt) :

```bash
# 1. une fois, dans le Keychain macOS (demande le mot de passe, sans l'afficher)
security add-generic-password -a "$USER" -s campaign_ops/vps01 -w
# 2. à chaque session où l'on appelle --apply
export BM_PASSWORD_VPS01="$(security find-generic-password -s campaign_ops/vps01 -w)"
python3 lib/check_inventory.py --server vps01     # l'avertissement « $BM_PASSWORD_VPS01 absent » disparaît
```

Sans variable exportée, `schedule_day.py` demande le mot de passe au clavier
(`getpass`, masqué) au moment du login. Un `export` tapé à la main reste dans
l'historique du shell : préférer le Keychain, ou `read -s BM_PASSWORD_VPS01 &&
export BM_PASSWORD_VPS01`.

Garde-fous :

- **le lot doit être celui du serveur** (`vps01_j<N>.csv`) : un lot d'un autre
  VPS est refusé — chaque VPS a son domaine, donc son lot (code 2) ;
- un `api.safepath` resté au gabarit (`/<safepath>`) est refusé : l'inventaire
  n'est pas renseigné (plutôt que d'envoyer le mot de passe sur une URL
  incomplète) ;
- **rien n'est créé sans `--apply`**, une heure déjà passée est refusée sauf
  `--force`, un panneau joint sur `127.0.0.1` est refusé (code 5) ;
- chaque tâche créée est relue : `start_time`, `threads` = 1, `pause` = 0,
  aucun module warm-up (code 6 sinon) ; `--force` ne crée jamais de doublon,
  il déplace une tâche pas encore partie.

## P3 — les stats multi-serveurs, % hard par canal

`lib/stats_all.py` relit `state/gates.json` (aucun journal, aucun réseau) et
cumule l'état des cinq VPS : en tête le **classement des canaux par % hard**
(toutes journées, tous serveurs confondus), puis serveur par serveur le
dernier jour évalué, le verdict du serveur et, canal par canal, le volume
cumulé, le hard cumulé, le % hard et le dernier verdict.

```bash
python3 lib/stats_all.py                 # toute la flotte
python3 lib/stats_all.py --server vps01  # un seul VPS
```

Le cumul vient des compteurs que `gate_evening.py --commit` historise
désormais dans `history[]` (`volume`, `hard`, `policy`, `blocked_571`,
`rate_428`…) : un état écrit avant cette version affiche « aucun compteur
historisé » plutôt que des zéros trompeurs. Même convention que le contrôle du
soir — % hard = hard (5.1.x) / volume du canal ; les 4.x et les 5.7.x sont
comptés à part (`deferred`, `policy`).

## P2 — l'inventaire et son contrôle (hors réseau)

Chaque VPS installé (BillionMail + DNS) se déclare dans
`inventory/servers.local.yaml`, un bloc par serveur — les champs sont décrits
dans `inventory/README.md` (`id`, `client`, `domain`, `ip`, `hostname`,
`ssh_host`, `api.*`, `dns.*`, `ramp`, `status`, `started_at`). Le mot de passe
n'y est **jamais** : `api.password_env` donne le nom de la variable
(`export BM_PASSWORD_VPS01=…`, ou Keychain macOS). Le journal Postfix, lui, se
dépose dans `lib/maillogs/<id>.txt` (`./lib/fetch_bounces.sh root@<ip>
maillogs/vps01.txt`) : c'est ce que lit le contrôle du soir.

```bash
python3 lib/check_inventory.py                 # tout l'inventaire
python3 lib/check_inventory.py --server vps01  # un seul VPS
python3 lib/test_check_inventory.py            # vérification (inventaire de test)
```

Ce que le contrôle refuse (code retour 1, rien n'est contacté — ni SSH, ni
panneau, ni DNS) : champ vide ou resté au gabarit (`/<safepath>`), IPv4
invalide, `hostname` hors du domaine, `api.base` non https, `ramp` inconnue,
`status` inconnu, `started_at` non ISO, `warming` sans date de jour 1, `spf`
sans `ip4:<ip>`. Il avertit (sans bloquer) sur un `spf` qui ne finit pas par
`-all`, un `dmarc` sans `rua=mailto:`, un `dkim_selector` vide et une variable
de mot de passe absente de la session. Il termine par le **stock par client** :
`nb_vps × 11 190` adresses hors Google (la rampe complète d'un serveur) face
au disponible de `shared/pool/pool.csv` — `client01` 3 VPS → 79 % du stock,
`client02` 2 VPS → 78 %.

**TLS du panneau** (prérequis de tout `schedule_day.py --apply`) : BillionMail
doit servir un certificat Let's Encrypt pour `mail.<domaine>`, pas le certificat
auto-signé `CN=*.example.com` qu'il génère quand le domaine n'était pas pointé à
l'installation — `ssl_context()` ne couvre pas ce cas (`CERTIFICATE_VERIFY_FAILED`
à la première requête). Le bouton « Auto SSL » de l'interface échoue ; la relance
se fait sur le VPS avec `~/pycharmproject/email_cleaner/billionmail/fix_bm_ssl.sh`
(lecture seule, puis `--apply --domain mail.<domaine>`) — explications et causes
d'échec dans `ssl-panneau.md`, même dossier.

## Nettoyage des listes (autre dépôt)

Le nettoyage reste dans `python-email-validator/email_cleaner` :

```bash
python -m email_cleaner clean liste.csv \
    --suppression bounce_dead.csv \
    -o liste_nettoyee.csv --report rapport.txt
```

Sortie : `<source>_nettoye.csv` par défaut, à côté de la source ; code retour 0
si le traitement aboutit (les `INVALID` sont normaux), 2 sur erreur d'usage ou
de fichier. `--no-dns` pour un essai hors réseau, `--dry-run` pour le seul
résumé.

## Phasage

| Lot | Contenu | État |
|---|---|---|
| P0a | CLI `python -m email_cleaner clean` (dépôt `email_validator`) | livré |
| P0b | ce socle : arborescence, `lib/`, inventaire, rampe, pool | livré |
| P1 | pool (265 262 adresses) + générateur du plan 6 jours (`lib/plan_6d.py`) | livré |
| P2 | provisioning + preflight des 5 VPS | en cours : contrôle d'inventaire (`lib/check_inventory.py`) livré ; preflight réseau (SSH, DNS, Postfix) à venir |
| P3 | stats multi-serveurs + % hard par canal (`lib/stats_all.py`) | livré |
| P4 | `schedule_day.py --server` (API BillionMail par serveur) | livré |
| P5 | contrôle du soir par canal + gel automatique (`lib/gate_evening.py`, `state/gates.json`) | livré |

## Sécurité

- Passer le dépôt en **privé** avant tout push (il est public et vide à ce jour).
- `inventory/servers.local.yaml` : jamais commité ; mots de passe
  **jamais** dans un fichier du dépôt → variables `BM_PASSWORD_<ID>` ou
  Keychain macOS.
- Les listes et les lots (`*.csv`, `lots/`, `batches/`) sont des données personnelles :
  gitignorés, ils ne quittent pas le poste.
