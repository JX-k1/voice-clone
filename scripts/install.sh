#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
mkdir -p data models
if [[ ! -e .env ]]; then
  gpu=$(nvidia-smi -i 1 --query-gpu=uuid --format=csv,noheader)
  [[ "$gpu" == GPU-* ]]
  printf 'GPU_UUID=%s\nADMIN_KEY=%s\n' "$gpu" "$(openssl rand -hex 32)" >.env
fi
source .env
docker compose config --quiet
nvidia-smi -i "$GPU_UUID" --query-gpu=name,uuid,memory.free --format=csv
docker compose build
docker compose run --rm --no-deps worker python -c 'import torch; assert torch.cuda.device_count()==1; print(torch.cuda.get_device_name());from cosyvoice.cli.cosyvoice import AutoModel;import funasr'
docker run --rm -v "$PWD/models:/models" local/voice-worker:1 python -c "
from modelscope import snapshot_download
snapshot_download('FunAudioLLM/Fun-CosyVoice3-0.5B-2512',local_dir='/models/cosy')
snapshot_download('iic/speech_paraformer-large_asr_nat-zh-cn-16k-common-vocab8404-pytorch',local_dir='/models/asr')
"
docker compose up -d
bash scripts/check.sh
