#!/usr/bin/env bash
# Test the standalone image's own command without exposing a port or any credentials.
set -euo pipefail

image=${1:?expected image digest}
[[ $image =~ ^sha256:[a-f0-9]{64}$ ]] || exit 1
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
name="frontend-check-$(python3 -c 'from uuid import uuid4; print(uuid4().hex)')"

cleanup() {
  local remaining
  timeout 15s docker rm -f "$name" >/dev/null 2>&1 || true
  remaining=$(timeout 15s docker ps -aq --filter "name=^/${name}$")
  [[ -z $remaining ]] || exit 1
}
trap cleanup EXIT

timeout 30s docker run --detach --pull never --name "$name" --network none --read-only \
  --user 1001:1001 --cap-drop ALL --security-opt no-new-privileges \
  --pids-limit 128 --memory 768m --tmpfs /tmp:rw,nosuid,nodev,size=32m \
  --env HOSTNAME=127.0.0.1 "$image" >/dev/null 2>&1
if ! timeout 75s docker exec -i "$name" node --input-type=module - \
  < "$script_dir/frontend_image.mjs" >/dev/null 2>&1; then
  echo 'frontend_image_contract_failed' >&2
  exit 1
fi
echo 'frontend_image_contract_passed'
