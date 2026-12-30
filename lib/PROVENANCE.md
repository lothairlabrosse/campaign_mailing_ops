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

Aucune autre modification. `warm_ip` reste la référence pour l'historique de la
campagne pilote (`README.md`, `manifest.csv`, `day_*.csv` : non copiés, ce sont
des données de campagne réelles).

## Règle

`lib/` est une **copie**, pas un sous-module : c'est ici que se font les
corrections et l'adaptation multi-serveurs (`--server`). `warm_ip` n'est plus
modifié (sauf pour relire l'historique du pilote).
