#!/usr/bin/env bash
set -euo pipefail

: "${SSH_HOST:?}" "${SSH_USERNAME:?}" "${SSH_PRIVATE_KEY:?}" "${DEPLOY_PATH:?}"
key=$(mktemp)
trap 'rm -f "$key"' EXIT
printf '%s\n' "$SSH_PRIVATE_KEY" | tr -d '\r' > "$key"
unset SSH_PRIVATE_KEY

# Повторяем только установку соединения. Серверный сценарий выполняется один раз.
{
    printf 'cd -- %q\n' "$DEPLOY_PATH"
    printf 'tested_sha=%q\n' "${GITHUB_SHA:?}"
    cat <<'REMOTE'
git fetch origin main
if [[ "$(git rev-parse FETCH_HEAD)" != "$tested_sha" ]]; then
    echo "Версия main отличается от проверенного коммита. Деплой остановлен."
    exit 1
fi
git merge --ff-only "$tested_sha"
test "$(git rev-parse HEAD)" = "$tested_sha"
AUTO_YES=1 SKIP_APP_START=1 bash scripts/upgrade-postgres-16.sh </dev/null

if docker compose version >/dev/null 2>&1; then
    compose=(docker compose)
else
    compose=(docker-compose)
fi
"${compose[@]}" build --no-cache bot
"${compose[@]}" up -d
"${compose[@]}" ps

for attempt in {1..30}; do
    status=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 http://localhost:5000/health || true)
    if [[ "$status" == 200 ]]; then
        echo "Приложение готово (HTTP 200)"
        break
    fi
    echo "Ожидание запуска ($attempt/30, HTTP ${status:-000})"
    if (( attempt == 30 )); then
        "${compose[@]}" logs --tail=50 bot
        exit 1
    fi
    sleep 5
done
if ! "${compose[@]}" exec -T db sh -c 'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"'; then
    "${compose[@]}" logs --tail=50 db
    exit 1
fi
docker image prune -f
REMOTE
} | ssh -T -i "$key" -p "${SSH_PORT:-22}" -l "$SSH_USERNAME" \
    -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new \
    -o ConnectTimeout=45 -o ConnectionAttempts=3 -o ServerAliveInterval=20 \
    "$SSH_HOST" 'bash -se -o pipefail'
