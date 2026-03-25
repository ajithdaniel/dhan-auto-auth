#!/bin/bash
#
# Dhan Daily Token Refresh
#
# Usage:
#   ./refresh.sh                # Refresh if < 2 hours remaining
#   ./refresh.sh --force        # Always refresh
#
# Cron (8:55 AM IST = 3:25 UTC, Mon-Fri):
#   25 3 * * 1-5 /path/to/refresh.sh --force >> /var/log/dhan_refresh.log 2>&1
#

API_URL="${API_URL:-http://localhost:8000}"
LOCK="/tmp/dhan_refresh.lock"
FORCE=false
[ "$1" = "--force" ] || [ "$1" = "-f" ] && FORCE=true

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $1"; }

# Lock (prevent concurrent runs — Dhan has daily consent limits)
if [ -f "$LOCK" ]; then
    age=$(( $(date +%s) - $(stat -c %Y "$LOCK" 2>/dev/null || stat -f %m "$LOCK" 2>/dev/null) ))
    [ "$age" -lt 300 ] && { log "SKIP: locked (${age}s)"; exit 0; }
    rm -f "$LOCK"
fi
trap "rm -f $LOCK" EXIT
touch "$LOCK"

log "=== Dhan Token Refresh (force=$FORCE) ==="

# Check backend
for i in 1 2 3; do
    curl -s --max-time 5 "$API_URL/api/auth/status" > /dev/null 2>&1 && break
    log "Backend not ready (attempt $i)..."; sleep 10
done

# Get token status
status=$(curl -s --max-time 10 "$API_URL/api/auth/status")
hours=$(echo "$status" | jq -r '.hours_remaining // 0')
valid=$(echo "$status" | jq -r '.is_valid // false')
log "Token: ${hours}h remaining (valid=$valid)"

# Decide
REFRESH=false
if [ "$FORCE" = "true" ]; then
    echo "$hours > 20" | bc -l | grep -q 1 && { log "Fresh (${hours}h), skip"; exit 0; }
    REFRESH=true
elif [ "$valid" = "false" ]; then
    REFRESH=true
elif echo "$hours < 2" | bc -l | grep -q 1; then
    REFRESH=true
fi

if [ "$REFRESH" = "true" ]; then
    log "Refreshing..."
    resp=$(curl -s --max-time 120 -X POST "$API_URL/api/auth/refresh")
    ok=$(echo "$resp" | jq -r '.success // false')
    if [ "$ok" = "true" ]; then
        log "SUCCESS: $(echo "$resp" | jq -r '.expires_at // "?"')"
    else
        log "ERROR: $(echo "$resp" | jq -r '.error // .detail // "unknown"')"
        exit 1
    fi
else
    log "Token OK, no refresh needed"
fi
