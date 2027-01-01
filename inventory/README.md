# Inventaire des VPS

`servers.sample.yaml` est le **gabarit** (versionné, valeurs fictives : plages
documentation `203.0.113.x`, domaines `.tld`). L'inventaire réel est
`servers.local.yaml`, **gitignoré** :

```bash
cp inventory/servers.sample.yaml inventory/servers.local.yaml
# puis remplir : id, domain, ip, hostname, ssh_host, api.*, dns.*
```

## Champs

| Champ | Rôle |
|---|---|
| `id` | clé courte (`vps01` … `vps10`) : préfixe des fichiers de lot et des tâches |
| `client` | client servi (`client01`, `client02`) — cf. bloc `clients` ci-dessous |
| `domain` | domaine d'envoi (1 par VPS) |
| `ip` | IPv4 d'envoi (SPF, PTR, DNSBL) |
| `hostname` | nom hébergeant le SMTP : `HELO` **et** `PTR` doivent pointer dessus |
| `ssh_host` | cible SSH des scripts `lib/fetch_bounces.sh`, `lib/check_pacing.sh` |
| `api.base` | URL du panneau (sans le safepath) |
| `api.safepath` | chemin secret du panneau : à visiter avant le login JWT |
| `api.user` | compte du panneau (défaut `admin`) |
| `api.password_env` | **nom** de la variable d'environnement du mot de passe |
| `dns.spf`, `dns.dmarc` | enregistrements attendus (contrôlés au preflight, P2) |
| `dns.dkim_selector` | sélecteur DKIM relevé à l'installation (P2) |
| `ramp` | nom de la rampe dans `ramp/` (défaut `ramp_6d`) |
| `started_at` | date ISO du jour 1 de la rampe (fixée au démarrage réel) |

## Clients et listes

Le bloc `clients` dit **quelles listes alimentent quels VPS** ; le champ
`client` de chaque serveur dit à qui il appartient. Une adresse ne franchit
jamais la frontière entre deux clients.

```yaml
clients:
  client01:
    label: "Client 1"
    sources: [A, B]        # liste_mail_campagne + complement_meilleurassurance
  client02:
    label: "Client 2"
    sources: [C]           # deuxieme_complement_SFR.txt
```

Les identifiants `A`, `B`, `C` sont ceux de `shared/pool/prepare_sources.py`
(qui écrit `shared/pool/sources/<id>_norm.csv`). Le nombre de VPS par client se
déduit des serveurs : 3 pour `client01` (vps03–vps05), 2 pour `client02`
(vps01–vps02) — voir le README, « Deux clients, deux lots d'adresses ».

L'affectation suit les listes, pas les numéros : `client02` n'a que la liste
`C` (SFR) et 2 VPS, `client01` a `A + B` et 3 VPS. Chaque VPS ne tire que dans
le pool de son client (`plan_6d.py`) : un `client` erroné dans
`servers.local.yaml` enverrait la mauvaise liste.

## Statuts

| Statut | Sens |
|---|---|
| `draft` | déclaré, pas encore installé |
| `preflight` | installé, en cours de contrôles (DNS, rDNS, Postfix, sonde) |
| `warming` | rampe 6 jours en cours |
| `active` | envoi de croisière (post-rampe) |
| `held` | gelé : gate déclenchée, ne reçoit plus de lot |

## Contrôle

Après avoir rempli un bloc, passer `python3 lib/check_inventory.py` (ou
`--server vps01`) : il refuse un champ vide ou resté au gabarit
(`/<safepath>`), une IPv4 invalide, un `hostname` hors du domaine, un `api.base`
non https, un `spf` sans `ip4:<ip>`, une `ramp` ou un `status` inconnus, un
`started_at` non ISO ; il avertit sur un `dkim_selector` vide ou un
`dmarc` sans `rua=mailto:`. Il termine par le stock hors Google du client
(`nb_vps × rampe`) face à `shared/pool/pool.csv`. **Aucun accès réseau.**

## Secrets

Rien de sensible dans le dépôt :

- mot de passe : `export BM_PASSWORD_VPS01=...` au moment de l'appel (ou
  `security add-generic-password -a "$USER" -s campaign_ops/vps01 -w` une fois,
  puis `export BM_PASSWORD_VPS01="$(security find-generic-password -s
  campaign_ops/vps01 -w)"`), jamais écrit dans un fichier du dépôt ; le champ
  `api.password_env` ne porte que le **nom** de la variable ;
- pas de clé privée SSH dans le dépôt : utiliser une clé dédiée du poste,
  restreinte par IP dans `~/.ssh/config` (alias `vps01`, …).
