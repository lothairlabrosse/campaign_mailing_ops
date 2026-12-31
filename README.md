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
| `lib/` | copie de la machinerie éprouvée sur le pilote (`warm_ip`) — voir `lib/PROVENANCE.md` |

## Règles d'or (héritées de l'incident pilote)

1. **Jamais plus de ×2 d'un jour sur l'autre** (total envoyé par serveur). Une
   rafale (691 mails en 43 s) a suffi à faire classer le domaine.
2. **Gmail s'ouvre sur une sonde RCPT propre**, jamais d'office, et reste
   plafonné à **10 % du total du jour**, réparti sur tous les sous-lots
   (ordre stratifié : chaque sous-lot porte ≈ 10 % de Gmail, jamais un
   sous-lot « tout Gmail » — une rafale a suffi à faire classer le domaine).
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

Stock après les trois listes (dédoublonné, MX ok) : **72 929 hors Google**
(41 619 + 31 310 de `deuxieme_complement_SFR.txt`), 95 629 Gmail, 38 494
FAI_FR canari. La rampe pleine consomme 55 950 hors Google, soit 77 % du
stock — **le jour 6 à 6 400 tient**. Le facteur limitant n'est donc plus le
stock mais **la qualité** (listes de 3 à 6 ans, consentement non tracé pour
75 % de la liste A) : sonde RCPT avant le J5 et gates automatiques obligatoires. Le jour 5
(2 850 hors Google par VPS) dépasse déjà le maximum prévu sur le pilote
(2 600/j) : **gates obligatoires** avant de le programmer.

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
| P1 | pool + générateur du plan 6 jours (paramétré par serveur) | à venir |
| P2 | provisioning + preflight des 5 VPS | à venir |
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
