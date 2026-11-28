#!/usr/bin/env bash
# Kill the worker right after the paid API has scored a document and before the result is saved,
# then watch the restarted worker finish the job without paying for a second scoring.
set -euo pipefail

cd "$(dirname "$0")/../.."
api="http://localhost:${API_PORT:-8000}"
provider="http://localhost:${MOCK_PROVIDER_PORT:-8001}"
headers=(-H "Content-Type: application/json" -H "X-User-Id: member_v" -H "X-Workspace-Id: ws_verified")

restore_worker() {
  docker compose up -d --no-deps worker >/dev/null 2>&1
}
trap restore_worker EXIT

echo "Restarting the worker with FAULT_INJECTION=crash_after_provider_response"
FAULT_INJECTION=crash_after_provider_response docker compose up -d --no-deps worker >/dev/null 2>&1
curl -sf -X POST "$provider/_reset" >/dev/null

media_id=$(curl -sf -X POST "$api/media" "${headers[@]}" \
  --data @samples/documents/image-adult-portrait.json | python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])')
echo "Submitted media $media_id"

status=pending
for _ in $(seq 1 120); do
  status=$(curl -sf "$api/media/$media_id" "${headers[@]}" | python3 -c 'import json, sys; print(json.load(sys.stdin)["status"])')
  [ "$status" != pending ] && break
  sleep 1
done

echo "Final status: $status"
echo "Provider stats: $(curl -sf "$provider/_stats")"
echo "Billed frames: $(curl -sf "$provider/_invoice" | python3 -c 'import json, sys; print(json.load(sys.stdin)["billed_frames"])')"
echo "Worker restarts: $(docker inspect --format '{{.RestartCount}}' "$(docker compose ps -q worker)")"
echo
echo "Worker log for this media item:"
docker compose logs --no-log-prefix worker | grep -E "\"media_id\": \"$media_id\"|fault.injected_crash|worker.started"
