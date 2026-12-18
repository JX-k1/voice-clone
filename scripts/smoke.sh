#!/usr/bin/env bash
set -euo pipefail
audio=$(realpath "${1:?请提供已授权的参考录音路径}")
cd "$(dirname "$0")/.."
source .env
base=http://127.0.0.1:${WEB_PORT:-8080}/api/v1
request(){ curl --fail-with-body -sS -H "Authorization: Bearer $ADMIN_KEY" "$@"; }
field(){ python3 -c 'import json,sys;print(json.load(sys.stdin)[sys.argv[1]])' "$1"; }
result=$(request -F "audio=@$audio" -F name=部署验收 -F authorized=true --form-string "reference_text=${2:-}" "$base/voices/clone")
v=$(field voice_id <<<"$result")
j=$(field task_id <<<"$result")
echo "$result"
for n in {1..120}; do
  result=$(request "$base/tts/tasks/$j")
  state=$(field status <<<"$result")
  [[ $state == completed ]] && break
  if [[ $state == failed || $state == cancelled ]]; then echo "$result"; exit 1; fi
  sleep 2
done
[[ $state == completed ]]
result=$(request -H 'Content-Type: application/json' -d "{\"voice_id\":\"$v\",\"text\":\"今天的天气不错，我们一起去散步吧。\",\"response_format\":\"url\"}" "$base/tts")
url=$(field url <<<"$result")
request "${base%/api/v1}$url" -o "data/test-$j.mp3"
docker compose exec -T worker ffprobe -v error -show_entries stream=codec_name,duration,sample_rate "/data/test-$j.mp3"
echo "请试听 data/test-$j.mp3，验收音色 $v 可在后台删除。"
