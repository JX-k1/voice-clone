FROM python:3.12-slim AS api
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY api.py core.py expression.py ./
CMD ["uvicorn","api:app","--host","0.0.0.0","--port","8000"]

FROM pytorch/pytorch:2.3.1-cuda12.1-cudnn8-runtime AS worker
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg git build-essential sox libsox-dev libsndfile1 && rm -rf /var/lib/apt/lists/*
ARG COSY_REF=main
RUN git clone --recursive --depth 1 --branch "$COSY_REF" https://github.com/QwenAudio/CosyVoice.git /opt/cosy && git -C /opt/cosy rev-parse HEAD >/opt/cosy-revision
WORKDIR /opt/cosy
# Whisper 20231117 imports pkg_resources inside pip's isolated build environment.
RUN python -m pip install pip==24.2 setuptools==79.0.1 wheel==0.45.1 && \
    echo 'setuptools==79.0.1' > /tmp/build-constraints.txt
RUN --mount=type=cache,target=/root/.cache/pip \
    sed -E '/^(deepspeed|tensorrt|gradio|fastapi|grpcio|uvicorn|--extra-index-url)/d' requirements.txt > /tmp/req.txt && \
    PIP_CONSTRAINT=/tmp/build-constraints.txt python -m pip install \
    -r /tmp/req.txt funasr==1.2.6 'huggingface-hub<1' 'ruamel.yaml<0.19'
ENV PYTHONPATH=/opt/cosy:/opt/cosy/third_party/Matcha-TTS PYTHONUNBUFFERED=1
WORKDIR /srv
COPY worker.py core.py expression.py ./
CMD ["python","worker.py"]

FROM node:22-alpine AS ui
WORKDIR /ui
COPY web/package*.json ./
RUN npm ci
COPY web/ .
RUN npx vite build
FROM nginx:alpine AS web
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=ui /ui/dist /usr/share/nginx/html
