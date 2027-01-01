# Pool de contacts — préparation et réservations (`claims`)

## Chaîne de préparation (P1)

```
shared/pool/data_mail_adress/   3 listes brutes (gitignoré, non versionné)
        │  python3 shared/pool/prepare_sources.py
        ▼
shared/pool/sources/<id>_norm.csv      en-tête commun, 10 colonnes
        │  python -m email_cleaner clean <id>_norm.csv -o <id>_clean.csv \
        │        --email-column email
        ▼
shared/pool/sources/<id>_clean.csv     statut VALID/UNKNOWN/INVALID, score
        │  (P1) build_pool.py  →  canal + client, exclusions
        ▼
shared/pool/pool.csv             une ligne = une adresse, son canal, son client
```

| id | fichier brut | lignes | normalisées | `VALID` | au pool | retiré en route |
|---|---|---:|---:|---:|---:|---|
| `A` | `liste_mail_campagne.csv` | 157 465 | 157 460 | 157 096 | 108 822 | 5 e-mails invalides · 271 INVALID · 93 UNKNOWN · 303 génériques · 4 jetables · 47 967 doublons |
| `B` | `complement_liste_chauffe_meilleurassurance.csv` | 45 000 | 45 000 | 44 976 | 44 850 | 4 INVALID · 4 UNKNOWN · 16 génériques · 126 doublons |
| `C` | `deuxieme_complement_SFR.txt` | 115 500 | 113 631 | 113 323 | 111 590 | 1 849 e-mails invalides · 20 `SUSPENDU` · 246 INVALID · 62 UNKNOWN · 373 génériques · 2 jetables · 1 358 doublons |

Pool final : **265 262 adresses** (`client01` 153 672 · `client02` 111 590),
dont 60 436 **exclues** de l'envoi (free/sfr et autres FAI 40 443, yahoo
17 411, apple 2 582) — soit 204 826 envoyables.

`prepare_sources.py` est **obligatoire** avant `email_cleaner` : la liste C n'a
pas d'en-tête, elle serait prise pour telle et sa première adresse perdue.
Les compteurs de rejets sont affichés, jamais tus ; `ligne_source` permet de
remonter à la ligne brute. Voir l'en-tête du script pour le détail des colonnes.

## Qui reçoit quoi

Le pool est **réservé par client**, puis par serveur (cf. `inventory/README.md`,
bloc `clients`) :

| Client | VPS | Listes |
|---|---|---|
| `client01` | vps03–vps05 | `A` + `B` |
| `client02` | vps01–vps02 | `C` |

Une adresse déjà attribuée à un client ne peut pas être réservée par l'autre :
c'est la règle 1 ci-dessous, appliquée au niveau du client avant de l'être au
niveau du serveur.

## Réservations (`claims`)

Avec plusieurs VPS, un même contact ne doit **jamais** être envoyé depuis deux
domaines différents. Le pool est donc un registre de réservations : une ligne =
un contact attribué à un serveur, pour un jour donné.

`claims.csv` est **gitignoré** (données personnelles). `claims.sample.csv` ne
donne que l'en-tête et deux lignes fictives.

C'est `lib/plan_6d.py` qui écrit ces réservations (et seulement avec
`--commit`) : il retire d'abord du vivier les adresses déjà réclamées, puis
ajoute les siennes — une adresse réclamée ne ressort donc ni un autre jour ni
sur un autre VPS. `--force` remplace les réclamations du jour réécrit.

## Schéma

| Colonne | Exemple | Rôle |
|---|---|---|
| `claimed_at` | `2027-01-05T08:15:02` | horodatage de la réservation |
| `server_id` | `vps03` | serveur qui envoie (cf. `inventory/servers.local.yaml`) |
| `day` | `4` | jour de la rampe (`1`..`7`) ou `cruise` |
| `email` | `jean.dupont@exemple.fr` | adresse normalisée |
| `provider` | `microsoft` | canal : `google`, `microsoft`, `fai_fr`, `autres`, `proton`, `yahoo`, `apple` |
| `source` | `liste_92_nettoye.csv` | fichier nettoyé d'où vient le contact |

## Règles

1. **Une adresse n'est réservée qu'une fois** : la réservation est écrite
   *avant* de programmer la tâche sur le VPS, jamais après.
2. **Un contact réservé reste réservé**, même si son envoi est annulé par une
   gate : il ne repart pas sur un autre serveur.
3. Les adresses de `bounce_dead.csv` (bounces **durs** uniquement) sont
   exclues à la source, avant toute réservation.
4. Un `4.x` (différé) ou un `5.7.x` (politique) ne retire jamais une adresse
   du pool : seule la suppression (`email_cleaner --suppression`) le fait.
5. Le pool ne contient que des adresses issues d'une liste passée par
   `python -m email_cleaner clean` (statut `VALID` ou `UNKNOWN`).
