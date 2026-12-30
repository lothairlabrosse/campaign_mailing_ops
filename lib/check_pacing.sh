#!/usr/bin/env bash
# Relève la configuration de cadence d'envoi de BillionMail et l'ecrit dans
# pacing_report.txt : conteneurs, parametres Postfix de debit (+ defauts),
# tables de warm-up (bm_sender_ip_warmup / _mail_provider / bm_campaign_warmup),
# threads des lots (email_tasks), rate_limit par domaine, compteurs Redis du
# rate-limiter, et cadence REELLEMENT observee (recipient_info.sent_time).
#
# A LANCER DEPUIS LE MAC (pas depuis le serveur) :
#   ./check_pacing.sh root@<ip-pilote>
#
# Lecture seule : postconf -n / -d, SELECT, redis-cli --scan. Rien n'est modifie.
set -euo pipefail
cd "$(dirname "$0")"

if [ $# -lt 1 ]; then
    sed -n '5,7p' "$0" | sed 's/^# \{0,1\}//'
    exit 1
fi

HOST="$1"
OUT="pacing_report.txt"

echo "-> interrogation de $HOST (lecture seule) -> $OUT"
if ! ssh "$HOST" bash -s > "$OUT" 2>&1 <<'REMOTE'
set -u

names=$(docker ps --format '{{.Names}}' 2>/dev/null || true)
pf=$(printf '%s\n' "$names" | grep -i billionmail | grep -i postfix | head -1 || true)
pg=$(printf '%s\n' "$names" | grep -i billionmail | grep -i pgsql   | head -1 || true)
rd=$(printf '%s\n' "$names" | grep -i billionmail | grep -i redis   | head -1 || true)
co=$(printf '%s\n' "$names" | grep -i billionmail | grep -i core    | head -1 || true)

echo "=== conteneurs ==="
docker ps --format '{{.Names}}  {{.Image}}  {{.Status}}' 2>/dev/null

echo
echo "=== postfix : main.cf (parametres de debit explicites) ==="
echo "(conteneur: $pf)"
docker exec "$pf" postconf -n 2>/dev/null \
    | grep -Ei 'rate|delay|concurren|recipient_limit|process_limit|xport' \
    || echo "(aucun parametre de debit dans main.cf : tout est au defaut)"

echo
echo "=== postfix : valeurs effectives (defaut inclus) ==="
docker exec "$pf" postconf \
    default_destination_rate_delay \
    smtp_destination_rate_delay \
    default_destination_concurrency_limit \
    smtp_destination_concurrency_limit \
    default_destination_recipient_limit \
    default_process_limit \
    queue_run_delay 2>/dev/null

echo
echo "=== postfix : chemin hote de main.cf (fichier a modifier) ==="
docker inspect "$pf" --format '{{range .Mounts}}{{.Source}} -> {{.Destination}}{{"\n"}}{{end}}' 2>/dev/null \
    | grep -E 'main.cf|/etc/postfix$' || true

echo
echo "=== postfix : file d'attente au moment du releve ==="
docker exec "$pf" postqueue -p 2>/dev/null | tail -4

if [ -n "$pg" ]; then
    sqlx() { docker exec "$pg" sh -c 'exec psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -P pager=off -x -c "$1"' _ "$1" 2>&1; }
    sql()  { docker exec "$pg" sh -c 'exec psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -P pager=off -c "$1"' _ "$1" 2>&1; }

    echo
    echo "=== base : fuseau horaire + maintenant ==="
    sql "SELECT current_setting('TimeZone') AS fuseau, now() AS maintenant;"

    echo
    echo "=== base : bm_sender_ip_warmup (etat du warm-up par IP) ==="
    sqlx "SELECT * FROM bm_sender_ip_warmup ORDER BY id;"

    echo
    echo "=== base : bm_sender_ip_mail_provider (score par fournisseur) ==="
    sqlx "SELECT * FROM bm_sender_ip_mail_provider ORDER BY sender_ip, mail_provider;"

    echo
    echo "=== base : bm_campaign_warmup (lots associes au warm-up) ==="
    sql "SELECT c.id, c.task_id, c.warmup_id, t.task_name, t.threads,
                to_timestamp(t.start_time) AS depart
         FROM bm_campaign_warmup c LEFT JOIN email_tasks t ON t.id = c.task_id
         ORDER BY c.id DESC LIMIT 20;"

    echo
    echo "=== base : derniers lots (threads = debit du moteur, 1 thread = 1200/min) ==="
    echo "(lie_warmup = t : la case Warm-up de l'UI a ete cochee -> quotas du module warm-up au lieu de threads)"
    sql "SELECT t.id, t.task_name, t.remark, t.threads, t.pause, t.task_process,
                t.recipient_count, t.sends_count,
                EXISTS (SELECT 1 FROM bm_campaign_warmup w WHERE w.task_id = t.id) AS lie_warmup,
                to_timestamp(t.start_time) AS depart
         FROM email_tasks t ORDER BY t.id DESC LIMIT 25;"

    echo
    echo "=== base : taches en attente (ce qui doit encore partir tout seul) ==="
    echo "(vide = plus rien de programme ; le minuteur ne prend que start_time <= maintenant, pause = 0, task_process 0 ou 1)"
    sql "SELECT t.id, t.remark, t.threads, t.pause, t.task_process, t.recipient_count, t.sends_count,
                EXISTS (SELECT 1 FROM bm_campaign_warmup w WHERE w.task_id = t.id) AS lie_warmup,
                to_timestamp(t.start_time) AS depart
         FROM email_tasks t WHERE t.task_process IN (0,1) AND t.pause = 0
         ORDER BY t.start_time LIMIT 30;"

    echo
    echo "=== base : destinataires par etat (is_sent 0 = a envoyer, 1 = envoye, 2 = preleve/coince, 3 = echec) ==="
    echo "(is_sent = 2 partout + sends_count = 0 = le module warm-up a refuse chaque destinataire)"
    sql "SELECT t.id, t.task_name, t.sends_count,
                count(*) FILTER (WHERE r.is_sent = 0) AS a_envoyer,
                count(*) FILTER (WHERE r.is_sent = 1) AS envoyes,
                count(*) FILTER (WHERE r.is_sent = 2) AS coinces_2,
                count(*) FILTER (WHERE r.is_sent = 3) AS echecs_3
         FROM email_tasks t JOIN recipient_info r ON r.task_id = t.id
         GROUP BY 1,2,3 ORDER BY 1 DESC LIMIT 15;"

    echo
    echo "=== base : rate_limit par domaine (colonne non lue par le moteur 4.9.1) ==="
    sql "SELECT domain, rate_limit FROM domain ORDER BY domain;"

    echo
    echo "=== base : cadence observee par lot (recipient_info.sent_time, 3 derniers jours) ==="
    sql "SELECT t.id AS lot, t.task_name, t.threads,
                min(to_char(to_timestamp(r.sent_time),'DD/MM HH24:MI')) AS premier,
                max(to_char(to_timestamp(r.sent_time),'DD/MM HH24:MI')) AS dernier,
                count(*) AS mails,
                greatest(max(r.sent_time) - min(r.sent_time), 1) AS duree_s,
                round(count(*)::numeric / greatest(max(r.sent_time) - min(r.sent_time), 1), 1) AS mails_par_s
         FROM recipient_info r JOIN email_tasks t ON t.id = r.task_id
         WHERE r.is_sent = 1 AND r.sent_time >= extract(epoch FROM now())::bigint - 3*86400
         GROUP BY 1,2,3 ORDER BY 1 DESC LIMIT 15;"

    echo
    echo "=== base : repartition par minute (lots des 3 derniers jours) ==="
    sql "SELECT t.id AS lot, to_char(to_timestamp(r.sent_time),'DD/MM HH24:MI') AS minute, count(*) AS mails
         FROM recipient_info r JOIN email_tasks t ON t.id = r.task_id
         WHERE r.is_sent = 1 AND r.sent_time >= extract(epoch FROM now())::bigint - 3*86400
         GROUP BY 1,2 ORDER BY 1 DESC, 2 ASC LIMIT 60;"
else
    echo
    echo "(conteneur pgsql introuvable : section base sautee)"
fi

if [ -n "$rd" ]; then
    echo
    echo "=== redis : compteurs du rate-limiter warm-up ==="
    echo "(conteneur: $rd)"
    docker exec "$rd" sh -c 'redis-cli -a "$REDISPASS" --no-auth-warning --scan --pattern "warmup:*" | sort | head -40' 2>&1
    docker exec "$rd" sh -c 'for k in $(redis-cli -a "$REDISPASS" --no-auth-warning --scan --pattern "warmup:t*" | head -20); do
        printf "%s -> " "$k"
        redis-cli -a "$REDISPASS" --no-auth-warning hgetall "$k" 2>/dev/null | paste -sd" " -
    done' 2>&1
else
    echo
    echo "(conteneur redis introuvable : section redis sautee)"
fi

if [ -n "$co" ]; then
    echo
    echo "=== core : limites calculees par le module warm-up (journal) ==="
    echo "(conteneur: $co)"
    docker exec "$co" sh -c '
        for d in /opt/billionmail/core/logs /opt/billionmail/logs /app/logs; do
            [ -d "$d" ] || continue
            echo "logs: $d"
            grep -rhoE "(Adjusted Limits|GetSendingLimits|RateLimiter:)[^\"]{0,180}" "$d" 2>/dev/null \
                | sort | uniq -c | sort -rn | tail -12
        done' 2>&1
fi
REMOTE
then
    echo "X ssh a echoue : voir $OUT" >&2
    exit 1
fi

echo "   OK $(wc -l < "$OUT" | tr -d ' ') ligne(s) -> $OUT"
echo
echo "A lire dans l'ordre :"
echo "  1. postfix : valeurs effectives  -> y a-t-il un rate_delay ? (defaut = 0s)"
echo "  2. base : derniers lots          -> colonne threads (0 = Auto = 1000/min)"
echo "  3. base : cadence observee       -> duree_s et mails_par_s par lot"
echo "  4. base : bm_sender_ip_warmup    -> le module warm-up est-il actif (begin_time) ?"
