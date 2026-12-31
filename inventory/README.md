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

## Statuts

| Statut | Sens |
|---|---|
| `draft` | déclaré, pas encore installé |
| `preflight` | installé, en cours de contrôles (DNS, rDNS, Postfix, sonde) |
| `warming` | rampe 6 jours en cours |
| `active` | envoi de croisière (post-rampe) |
| `held` | gelé : gate déclenchée, ne reçoit plus de lot |

## Secrets

Rien de sensible dans le dépôt :

- mot de passe : `export BM_PASSWORD_VPS01=...` au moment de l'appel (ou
  `security find-generic-password -s campaign_ops/vps01 -w` sur macOS), jamais
  écrit dans un fichier du dépôt ;
- pas de clé privée SSH dans le dépôt : utiliser une clé dédiée du poste,
  restreinte par IP dans `~/.ssh/config` (alias `vps01`, …).
