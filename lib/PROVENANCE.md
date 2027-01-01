# Provenance de `lib/`

Copie de la machinerie éprouvée sur la campagne pilote (`warm_ip`, dépôt
`https://github.com/lothairlabrosse/warm_ip`), **état du 30/12/2026** :

- commit de base : `6dfe460bf7ae019ed376112930e06c13fdc469a5` (2026-12-23) ;
- **+ 6 fichiers modifiés non commités** dans `warm_ip` (README,
  `check_pacing.sh`, `generate_warmup.py`, `manifest.csv`, `schedule_day.py`,
  `stats_lot.py`) : c'est cet état de travail qui a été copié.

## Fichiers copiés (14)

| Fichier | Rôle |
|---|---|
| `schedule_day.py` | client API du panneau BillionMail : groupes, import par sous-lot, tâches (`threads=1`, `warmup=0`, `start_time` échelonné) |
| `split_batch.py` | découpe un lot du jour en sous-lots (`batches/day_XX_pNN.csv`) pour espacer les envois |
| `generate_warmup.py` | générateur du plan de chauffe du pilote (rampes, plafonds, `manifest.csv`) |
| `stats_lot.py` | relevé quotidien : dernière ligne par adresse, codes SMTP, alertes 4.7.28 / 5.7.1 |
| `check_lot.py`, `lot_status.py`, `prune_dead.py` | contrôles et entretien des lots |
| `fetch_bounces.sh` | rapatrie le maillog Postfix du VPS (1 connexion SSH, gère `mail-*.log.gz`) |
| `parse_postfix_bounce.py` | extrait les réponses serveur → `bounce.csv` |
| `analyze_bounces.py` | agrège, `--dead-out` → `bounce_dead.csv` (bounces durs seulement) |
| `check_pacing.sh` | contrôle à distance du bridage Postfix et de la cadence |
| `verify_rcpt.py`, `test_verify_rcpt.py`, `probe_on_vps.sh` | sonde RCPT (existence des boîtes, sans envoi) |

## Assainissement appliqué à la copie

Deux substitutions, pour qu'aucune valeur réelle du pilote ne parte dans ce
dépôt (qui doit être privé avant tout push) :

- `72.11.155.35` → `<ip-pilote>` ;
- `christine-laberge.com` → `<domaine-pilote>`.

Aucune autre substitution (les écarts fonctionnels sont listés plus bas).
`warm_ip` reste la référence pour l'historique de la
campagne pilote (`README.md`, `manifest.csv`, `day_*.csv` : non copiés, ce sont
des données de campagne réelles).

## Fichiers écrits ici (pas des copies)

| Fichier | Rôle |
|---|---|
| `plan_6d.py` | générateur du lot du jour par VPS (P1) : volumes lus dans `ramp/ramp_6d.yaml`, tirage stratifié par canal, sortie au format d'import BillionMail, réservation dans `shared/pool/claims.csv` ; applique les verdicts du contrôle du soir (`state/gates.json`) au jour suivant |
| `gate_evening.py` | contrôle du soir (P5) : taux hard / policy par canal (lot du jour × maillog × `analyze_bounces.classify`), seuils lus dans `gates:` de la rampe, `--commit` → `state/gates.json` |
| `stats_all.py` | stats multi-serveurs (P3) : relit `state/gates.json` (compteurs historisés par `gate_evening.py --commit`) et classe les canaux par % hard ; sortie texte, aucun réseau |
| `simple_yaml.py` | lecteur du sous-ensemble YAML utilisé par la rampe et l'inventaire — **aucune dépendance** (PyYAML n'est ni sur le poste ni dans le venv) ; lève sur les ancres, le multi-lignes et `|`/`>` plutôt que de mal lire |
| `check_inventory.py` | contrôle de l'inventaire (P2, hors réseau) : champs vides ou restés au gabarit, cohérences internes (ip/hostname/spf/dmarc/ramp/status/started_at), stock hors Google du client face à `nb_vps × rampe` — rien n'est contacté |
| `test_schedule_day.py` | tests de `schedule_day.py --server` (P4) : inventaire temporaire, sous-lots dans `/tmp`, aucun panneau contacté — `python3 lib/test_schedule_day.py` |
| `test_gate_evening.py` | tests de `gate_evening.py`, du bouclage vers `plan_6d.py` et de `stats_all.py` : pool synthétique et inventaire d'exemple dans `/tmp`, le dépôt n'est jamais touché — `python3 lib/test_gate_evening.py` |
| `test_check_inventory.py` | tests de `check_inventory.py` : inventaire de test et pool synthétique dans `/tmp` — `python3 lib/test_check_inventory.py` |

## Écarts par rapport au pilote

- `split_batch.py` : la fenêtre par défaut passe de 09:00 → 18:00 à
  **06:30 → 21:30** (celle de la rampe) et `--parts` est **borné à 45**
  (`MAX_PARTS`, 900 min / 20 min de `MIN_GAP_MIN`) ; au-delà, code retour 2.
  Les constantes `DEFAULT_START` / `DEFAULT_END` sont partagées avec
  `schedule_day.py`, qui s'aligne sur la même fenêtre.
- `gate_evening.py` : le pilote jugeait à la main, lot par lot
  (`stats_lot.py` + `analyze_bounces.py`). Ici le verdict est **par canal** et
  **persistant** (`state/gates.json`) : `plan_6d.py` retire du lot du lendemain
  les canaux `freeze`/`stop`, plafonne un canal `no_growth` au volume de la
  veille et **re-plafonne Gmail** à `max_share` du nouveau total (sans quoi un
  canal gelé ferait passer Gmail de 10 % à 18 %). Un état du jour même est
  ignoré : il ne pilote que J+1.
- `stats_all.py` (P3) : le pilote regardait un seul serveur à la fois
  (`stats_lot.py`, maillog du VPS). Ici la vue est la flotte : les compteurs
  par canal sont historisés dans `state/gates.json` (`history[].channels`) au
  moment du `--commit`, et `stats_all.py` les cumule sans relire un journal ni
  ouvrir de connexion.
- `schedule_day.py --server` (P4) : le pilote se connectait à un seul panneau
  avec `--api` / `--user` / `BM_PASSWORD`. Ici `--server <id>` lit
  `api.base`, `api.safepath`, `api.user` et `api.password_env` dans
  l'inventaire (repli `servers.sample.yaml` ; un `safepath` resté au gabarit
  `/<safepath>` est refusé) et refuse un lot qui ne porte pas l'id du serveur
  (`vps01_j<N>.csv`) : chaque VPS a son domaine, donc son lot.

## Règle

`lib/` est une **copie**, pas un sous-module : c'est ici que se font les
corrections et l'adaptation multi-serveurs (`--server`). `warm_ip` n'est plus
modifié (sauf pour relire l'historique du pilote).
