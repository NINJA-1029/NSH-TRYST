#!/usr/bin/env bash
set -euo pipefail
id=$(docker run -d --network none --cpus 4 --memory 8g chronos-check)
trap 'docker stop -t 3 "$id" >/dev/null && docker rm "$id" >/dev/null' EXIT
docker exec -i "$id" python - < ci/smoke.py > smoke.json
if [[ ${1:-} == quality ]]; then
    docker cp ci "$id:/app/ci"
    docker exec -e GITHUB_SHA="$GITHUB_SHA" "$id" python -m ci.quality
    docker cp "$id:/tmp/quality.json" quality.json
fi
