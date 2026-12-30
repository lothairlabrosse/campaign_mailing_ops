#!/usr/bin/env bash
# Envoie la sonde RCPT + les lots à vérifier sur le VPS, lance la sonde,
# puis rapatrie rcpt_results.csv / rcpt_dead.csv / rcpt_summary.txt.
#
# À LANCER DEPUIS LE MAC (pas depuis le serveur) :
#   ./probe_on_vps.sh root@1.2.3.4 day_02.csv day_03.csv
#   ./probe_on_vps.sh root@1.2.3.4 day_02.csv day_03.csv -- --rate 1.5
#   FRESH=1 ./probe_on_vps.sh root@1.2.3.4 day_02.csv   # archive l'ancien journal
#
# Tout ce qui suit le jeton « -- » est transmis tel quel à verify_rcpt.py.
set -euo pipefail
cd "$(dirname "$0")"

if [ $# -lt 2 ]; then
    sed -n '5,10p' "$0" | sed 's/^# \{0,1\}//'
    exit 1
fi

HOST="$1"; shift

FILES=(); ROPTS=(); seen=0
for a in "$@"; do
    if [ "$seen" -eq 0 ] && [ "$a" = "--" ]; then seen=1; continue; fi
    if [ "$seen" -eq 0 ]; then FILES+=("$a"); else ROPTS+=("$a"); fi
done
[ "${#FILES[@]}" -gt 0 ] || { echo "Aucun fichier à sonder." >&2; exit 1; }
for f in "${FILES[@]}"; do
    [ -f "$f" ] || { echo "Fichier introuvable ici : $f" >&2; exit 1; }
done
[ "${#ROPTS[@]}" -gt 0 ] || ROPTS=(--skip-google --skip-yahoo --rate 1.0)

echo "→ envoi de verify_rcpt.py + ${#FILES[@]} lot(s) vers $HOST"
scp -q verify_rcpt.py prune_dead.py test_verify_rcpt.py "${FILES[@]}" "$HOST:~/"

# Journal cumulatif : --fresh archive l'ancien pour re-sonder avec la classification
# courante (utile quand la détection des rejets de politique a changé).
if [ "${FRESH:-0}" = "1" ]; then
    ssh "$HOST" 'cd ~ && for f in rcpt_results.csv rcpt_dead.csv; do
        [ -f "$f" ] && mv "$f" "${f%.csv}.old.csv"; done; true'
    echo "→ ancien journal archivé (*.old.csv)"
fi

CMD="cd ~ && python3 verify_rcpt.py --emails ${FILES[*]} ${ROPTS[*]}"
echo "→ sonde : $CMD"
ssh "$HOST" "$CMD"

echo "→ rapatriement des résultats"
for f in rcpt_results.csv rcpt_dead.csv rcpt_summary.txt; do
    scp -q "$HOST:~/$f" . && echo "   ✓ $f" || echo "   ✗ $f absent"
done

echo
echo "Étape suivante : ébarber les lots sondés (sans les retirer au sort)"
echo "  python3 prune_dead.py ${FILES[*]}"
echo "puis envoyer le lot du jour."
