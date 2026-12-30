# Pool de contacts — réservations (`claims`)

Avec plusieurs VPS, un même contact ne doit **jamais** être envoyé depuis deux
domaines différents. Le pool est donc un registre de réservations : une ligne =
un contact attribué à un serveur, pour un jour donné.

`claims.csv` est **gitignoré** (données personnelles). `claims.sample.csv` ne
donne que l'en-tête et deux lignes fictives.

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
