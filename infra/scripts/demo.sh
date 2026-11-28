#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../.."
api="http://$(docker compose port api 8000)"
provider="http://$(docker compose port mock-provider 8001)"
wait_seconds=120

json_field() {
  python3 -c "import json, sys; print(json.load(sys.stdin)[\"$1\"])"
}

wait_for_decision() {
  local media_id=$1 user=$2 workspace=$3 media
  for _ in $(seq "$wait_seconds"); do
    media=$(curl -sf "$api/media/$media_id" -H "X-User-Id: $user" -H "X-Workspace-Id: $workspace")
    if [ "$(json_field status <<<"$media")" != pending ]; then
      echo "$media"
      return 0
    fi
    sleep 1
  done
  echo "media $media_id is still pending after ${wait_seconds}s" >&2
  return 1
}

worker_log() {
  docker compose logs --no-log-prefix worker | grep -E "$1" || true
}

real_files() {
  local uploads=(
    "samples/media/grand-canyon.jpg member_u ws_unverified"
    "samples/media/astronaut-portrait.jpg member_v ws_verified"
    "samples/media/big-buck-bunny-10s.mp4 member_v ws_verified"
  )
  local submitted=() ids=() file user workspace response media_id
  for upload in "${uploads[@]}"; do
    read -r file user workspace <<<"$upload"
    echo "\$ curl -X POST $api/media/upload -H 'X-User-Id: $user' -H 'X-Workspace-Id: $workspace' -F file=@$file"
    response=$(curl -sf -X POST "$api/media/upload" \
      -H "X-User-Id: $user" -H "X-Workspace-Id: $workspace" -F "file=@$file")
    echo "$response"
    media_id=$(json_field id <<<"$response")
    submitted+=("$media_id $user $workspace")
    ids+=("$media_id")
  done

  echo
  for entry in "${submitted[@]}"; do
    read -r media_id user workspace <<<"$entry"
    echo "\$ curl $api/media/$media_id -H 'X-User-Id: $user' -H 'X-Workspace-Id: $workspace'"
    wait_for_decision "$media_id" "$user" "$workspace"
  done

  echo
  echo "Worker log:"
  worker_log "\"media_id\": \"($(IFS='|'; echo "${ids[*]}"))\""
  echo
  echo "Model service log:"
  docker compose logs --no-log-prefix model-service | grep '"frames.scored"' | tail -n 5 || true
}

crash() {
  trap 'docker compose up -d --no-deps worker >/dev/null 2>&1' EXIT
  echo "Restarting the worker with FAULT_INJECTION=crash_after_provider_response"
  FAULT_INJECTION=crash_after_provider_response docker compose up -d --no-deps worker >/dev/null 2>&1
  curl -sf -X POST "$provider/_reset" >/dev/null

  local media_id
  media_id=$(curl -sf -X POST "$api/media" \
    -H "Content-Type: application/json" -H "X-User-Id: member_v" -H "X-Workspace-Id: ws_verified" \
    --data @samples/documents/image-adult-portrait.json | json_field id)
  echo "Submitted media $media_id"
  echo "Final status: $(wait_for_decision "$media_id" member_v ws_verified | json_field status)"
  echo "Provider stats: $(curl -sf "$provider/_stats")"
  echo "Billed frames: $(curl -sf "$provider/_invoice" | json_field billed_frames)"
  echo "Worker restarts: $(docker inspect --format '{{.RestartCount}}' "$(docker compose ps -q worker)")"
  echo
  echo "Worker log for this media item:"
  worker_log "\"media_id\": \"$media_id\"|fault.injected_crash|worker.started"
}

case "${1:-}" in
  real-files) real_files ;;
  crash) crash ;;
  *)
    echo "usage: $0 real-files|crash" >&2
    exit 2
    ;;
esac
