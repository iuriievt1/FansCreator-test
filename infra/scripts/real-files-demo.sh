#!/usr/bin/env bash
# Upload the real demo files, wait for the bundled model service to screen them, and print the
# decisions together with the worker and model-service log lines for each file.
set -euo pipefail

cd "$(dirname "$0")/../.."
api="http://localhost:${API_PORT:-8000}"
uploads=(
  "samples/media/grand-canyon.jpg member_u ws_unverified"
  "samples/media/astronaut-portrait.jpg member_v ws_verified"
  "samples/media/big-buck-bunny-10s.mp4 member_v ws_verified"
)

json_field() {
  python3 -c "import json, sys; print(json.load(sys.stdin)[\"$1\"])"
}

submitted=()
for upload in "${uploads[@]}"; do
  read -r file user workspace <<<"$upload"
  echo "\$ curl -X POST $api/media/upload -H 'X-User-Id: $user' -H 'X-Workspace-Id: $workspace' -F file=@$file"
  response=$(curl -sf -X POST "$api/media/upload" \
    -H "X-User-Id: $user" -H "X-Workspace-Id: $workspace" -F "file=@$file")
  echo "$response"
  submitted+=("$(json_field id <<<"$response") $user $workspace")
done

echo
for entry in "${submitted[@]}"; do
  read -r media_id user workspace <<<"$entry"
  for _ in $(seq 1 120); do
    media=$(curl -sf "$api/media/$media_id" -H "X-User-Id: $user" -H "X-Workspace-Id: $workspace")
    [ "$(json_field status <<<"$media")" != pending ] && break
    sleep 1
  done
  echo "\$ curl $api/media/$media_id -H 'X-User-Id: $user' -H 'X-Workspace-Id: $workspace'"
  echo "$media"
done

echo
echo "Worker log:"
for entry in "${submitted[@]}"; do
  read -r media_id _ <<<"$entry"
  docker compose logs --no-log-prefix worker | grep "\"media_id\": \"$media_id\"" || true
done
echo
echo "Model service log:"
docker compose logs --no-log-prefix model-service | grep '"frames.scored"' | tail -n 5
