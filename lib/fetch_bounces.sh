#!/usr/bin/env bash
# Rapatrie les rebonds de BillionMail depuis le journal Postfix et les ecrit
# au format lu par analyze_bounces.py.
#
# A LANCER DEPUIS LE MAC (pas depuis le serveur) :
#   ./fetch_bounces.sh root@1.2.3.4
#   ./fetch_bounces.sh root@1.2.3.4 [fichier-log]   # defaut : maillog.txt
#
# Pourquoi le maillog et pas la base : BillionMail 4.9.1 n'a AUCUNE table de
# rebonds (verifie : recipient_info / mailstat_* ne portent pas le DSN), alors
# que chaque echec SMTP laisse une ligne `dsn=..., status=bounced (...)` dans le
# maillog. C'est la seule source qui donne le DSN complet (5.1.1 / 5.7.1 / ...).
#
# Une seule connexion SSH : un script est envoye sur stdin et se debrouille
# seul (conteneur postfix -> /var/log/mail -> fallback dossier hote monte).
# Le CSV local est FUSIONNE (--merge) pour ne rien perdre si le log a tourne.
set -euo pipefail
cd "$(dirname "$0")"

if [ $# -lt 1 ]; then
    sed -n '5,7p' "$0" | sed 's/^# \{0,1\}//'
    exit 1
fi

HOST="$1"
RAWLOG="${2:-maillog.txt}"
OUT="bounce.csv"
# Un maillog par VPS (P5) : maillogs/<vps>.txt, lu par gate_evening.py.
# Le script a fait `cd lib/` : le chemin est donc relatif a lib/.
mkdir -p "$(dirname "$RAWLOG")"

echo "-> lecture du maillog sur $HOST"
set +e
ssh "$HOST" bash -s > "$RAWLOG" <<'REMOTE'
set -u
names=$(docker ps --format '{{.Names}}' 2>/dev/null || true)
pfx=$(printf '%s\n' "$names" | grep -i billionmail | grep -i postfix | head -1 || true)
[ -n "$pfx" ] || pfx=$(printf '%s\n' "$names" | grep -i postfix | head -1 || true)
if [ -n "$pfx" ]; then
    echo "conteneur : $pfx" >&2
    docker exec "$pfx" sh -c 'ls -l /var/log/mail' >&2 2>/dev/null || true
    # Log courant + rotations. BillionMail (rsyslog) nomme ses archives
    # `mail-YYYYMMDD.log.gz` et le log courant `mail.log` ; postfix stock
    # utilise `maillog`/`maillog.N`. Les .gz sont decompresses a la volee.
    docker exec "$pfx" sh -c '
        for f in /var/log/mail/mail.log /var/log/mail/mail-*.log*.gz \
                 /var/log/mail/maillog /var/log/mail/maillog.[0-9]*; do
            [ -f "$f" ] || continue
            case "$f" in
                *.gz) gzip -dc "$f" 2>/dev/null || zcat "$f" 2>/dev/null || true ;;
                *) cat "$f" ;;
            esac
        done'
    exit 0
fi
# Fallback : dossier monte sur l'hote (docker-compose : ./logs/postfix:/var/log/mail)
for f in $(find / -maxdepth 5 -type f -name 'maillog*' -not -name '*.gz' 2>/dev/null); do
    echo "hote : $f" >&2
    cat "$f"
done
REMOTE
RC=$?
set -e
if [ "$RC" -ne 0 ]; then
    echo "X ssh a echoue (code $RC) : verifier l'acces a $HOST" >&2
    exit 1
fi

if [ ! -s "$RAWLOG" ]; then
    echo "X maillog vide : conteneur postfix introuvable et aucun maillog hote." >&2
    echo "  Diagnostic : ssh $HOST 'docker ps; ls -l /var/log/mail' " >&2
    exit 1
fi
echo "   OK $(wc -l < "$RAWLOG" | tr -d ' ') ligne(s) -> $RAWLOG"

echo "-> extraction des DSN"
python3 parse_postfix_bounce.py "$RAWLOG" "$OUT" --merge

echo
echo "Étape suivante (n'indiquer que les lots DEJA envoyes) :"
echo "  python3 analyze_bounces.py --bounces $OUT \\"
echo "      --sent day_01.csv,day_02.csv --dead-out bounce_dead.csv"
echo "puis : python3 prune_dead.py day_XX.csv  (lots pas encore envoyes)"
