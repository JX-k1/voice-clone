#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
for file in cosy/{cosyvoice3.yaml,flow.pt,hift.pt,llm.pt,campplus.onnx,speech_tokenizer_v3.onnx,CosyVoice-BlankEN/config.json} asr/{model.pt,config.yaml}; do
  if [[ ! -s "models/$file" ]]; then
    echo "缺少模型文件 models/$file，请运行 bash scripts/install.sh 补齐" >&2
    exit 1
  fi
done
log=$(mktemp)
trap 'rm -f "$log"' EXIT
start() {
  docker compose up -d --no-build --pull never
}
network_retry=0
api_retry=0
while ! start 2>&1 | tee "$log"; do
  if (( ! network_retry )) && grep -q 'all predefined address pools have been fully subnetted' "$log"; then
    network_retry=1
    python3 scripts/network.py
    docker compose config --quiet
  elif (( ! api_retry )) && grep -Eq 'cannot remove container "[^"]*voice-clone-api-[0-9]+": container is restarting' "$log"; then
    api_retry=1
    echo 'API 容器重启中，先输出日志并停止 API，再重试一次'
    docker compose logs --tail 40 api || true
    docker compose stop api
  else
    docker compose ps -a || true
    exit 1
  fi
done
bash scripts/check.sh
