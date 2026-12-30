# campaign_mailing_ops

Standardisation d'un parc de VPS d'envoi **BillionMail 4.9.3** — **1 VPS = 1
domaine** — : nettoyage des listes, chauffe de 7 jours, envoi par sous-lots,
relevé quotidien, rebonds et gates d'arrêt automatiques.

Le dépôt **ne contient ni donnée personnelle ni secret** (pas de liste, pas de
mot de passe, pas d'IP réelle) : l'inventaire réel reste sur le poste
(`inventory/servers.local.yaml`, gitignoré).

## Arborescence

| Chemin | Rôle |
|---|---|
| `inventory/servers.sample.yaml` | gabarit de l'inventaire : 1 entrée = 1 VPS = 1 domaine |
| `inventory/servers.local.yaml` | inventaire réel — **gitignoré** (`cp` du gabarit) |
| `ramp/ramp_7d.yaml` | gabarit de chauffe 7 jours : plafonds par canal et par jour |
| `shared/pool/` | registre de réservation des contacts (1 contact → 1 seul serveur) |
| `lib/` | copie de la machinerie éprouvée sur le pilote (`warm_ip`) — voir `lib/PROVENANCE.md` |

## Règles d'or (héritées de l'incident pilote)

1. **Jamais plus de ×2 d'un jour sur l'autre** (total envoyé par serveur). Une
   rafale (691 mails en 43 s) a suffi à faire classer le domaine.
2. **Gmail s'ouvre sur une sonde RCPT propre**, jamais d'office, et reste
   plafonné : 30 → 350/j sur la rampe (≈ 5 % du volume en fin de rampe).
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
   destination ⇒ 6 400 Gmail ≈ 10 h 40. C'est la seule façon d'espacer.
8. **1 tâche = 1 sous-lot** : `threads=1`, `warmup=0`, `start_time` échelonné
   (`lib/schedule_day.py`). BillionMail n'a pas de plafond journalier : le seul
   axe temporel est `email_tasks.start_time`.

## Chiffres de référence — rampe 7 jours, par VPS

Voir `ramp/ramp_7d.yaml` (source de vérité) :

| Jour | Total | hors Google | Gmail | FAI_FR (canari) |
|---:|---:|---:|---:|---:|
| 1 | 100 | 70 | 30 | 0 |
| 2 | 200 | 150 | 50 | 0 |
| 3 | 400 | 290 | 80 | 30 |
| 4 | 800 | 650 | 120 | 30 |
| 5 | 1 600 | 1 390 | 180 | 30 |
| 6 | 3 200 | 2 910 | 260 | 30 |
| 7 | 6 400 | 6 020 | 350 | 30 |
| **Σ** | **12 700** | **11 480** | **1 070** | **150** |

× 10 VPS : **127 000** contacts = 114 800 hors Google + 10 700 Gmail + 1 500
FAI_FR. Dimensionnement d'une liste nettoyée :
`nettoyées ≥ 114 800 / (1 − part_Gmail)`.

Les jours 6 et 7 (29 100 → 60 200 hors Google/jour pour 10 VPS) sont 2,4 ×
au-delà du maximum observé : **gates automatiques obligatoires** avant de les
programmer.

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
| P0b | ce socle : arborescence, `lib/`, inventaire, rampe, pool | en cours |
| P1 | pool + générateur du plan 7 jours (paramétré par serveur) | à venir |
| P2 | provisioning + preflight des 10 VPS | à venir |
| P3 | stats multi-serveurs + % hard par canal | à venir |
| P4 | `schedule_day.py --server` (API BillionMail par serveur) | à venir |
| P5 | supervision et gel automatique | à venir |

## Sécurité

- Passer le dépôt en **privé** avant tout push (il est public et vide à ce jour).
- `inventory/servers.local.yaml` : jamais commité ; mots de passe
  **jamais** dans un fichier du dépôt → variables `BM_PASSWORD_<ID>` ou
  Keychain macOS.
- Les listes et les lots (`*.csv`, `batches/`) sont des données personnelles :
  gitignorés, ils ne quittent pas le poste.
