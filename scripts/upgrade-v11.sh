#!/usr/bin/env bash
# Run in the extracted v1.1 folder with the existing project as argument.
set -euo pipefail
umask 077
src=$(cd "$(dirname "$0")/.." && pwd)
cd "${1:?请指定正在运行的 voice-clone 目录}"
[[ -s .env && -f compose.yaml && -s data/voice.db && "$src" != "$PWD" ]] || { echo '请将升级包解压到独立目录并指定原项目路径'; exit 1; }
docker compose config --quiet
stamp=$(date +%Y%m%d%H%M%S)
backup="$PWD/backup-v11-$stamp"
mkdir "$backup"
ctx=$(mktemp -d)
trap 'rm -rf "$ctx"' EXIT
declare -A target
for svc in api worker web; do
  cid=$(docker compose ps -q "$svc")
  [[ -n "$cid" ]] || { echo "请先启动原服务 $svc"; exit 1; }
  target[$svc]=$(docker inspect -f '{{.Config.Image}}' "$cid")
  base="local/voice-$svc:before-$stamp"
  docker tag "$(docker inspect -f '{{.Image}}' "$cid")" "$base"
  printf '%s %s\n' "$base" "${target[$svc]}" >> "$backup/images"
  dir="$ctx/$svc"
  mkdir "$dir"
  echo "FROM $base" > "$dir/Dockerfile"
  if [[ $svc == web ]]; then
    cp -r "$src/web/dist" "$dir/dist"
    chmod -R a+rX "$dir/dist"
    echo 'COPY dist/ /usr/share/nginx/html/' >> "$dir/Dockerfile"
  else
    cp "$src/$svc.py" "$src/core.py" "$src/expression.py" "$dir/"
    echo 'COPY *.py /srv/' >> "$dir/Dockerfile"
  fi
  docker build --pull=false --network=none -t "local/voice-$svc:v11-$stamp" "$dir"
done
docker run --rm --network none -e ADMIN_KEY=temporary-local-import-test-11 -e DATA_DIR=/tmp/test "local/voice-api:v11-$stamp" python -c 'import api; assert api.app.version=="1.1"'
docker run --rm --network none -e DATA_DIR=/tmp/test "local/voice-worker:v11-$stamp" python -c 'import worker'
echo "备份保存在 $backup"
tar -cf "$backup/source.tar" api.py worker.py core.py Dockerfile .dockerignore web/main.js web/view.html web/style.css
docker compose stop web api worker
trap 'echo "升级中断。请查看 docker compose logs --tail 40，备份在 $backup"' ERR
cp -a data/voice.db* "$backup/"
docker run --rm --network none -v "$backup:/snapshot:ro" -e ADMIN_KEY=temporary-local-upgrade-11 -e DATA_DIR=/tmp/check "local/voice-api:v11-$stamp" python -c '
import pathlib,shutil
dst=pathlib.Path("/tmp/check")
dst.mkdir()
for f in pathlib.Path("/snapshot").glob("voice.db*"):shutil.copyfile(f,dst/f.name)
import api
with api.db() as db:
    assert db.execute("PRAGMA quick_check").fetchone()[0]=="ok"
    db.execute("SELECT options FROM jobs LIMIT 1")
    db.execute("SELECT child FROM variants LIMIT 1")
print("Database migration preflight passed")' || { docker compose start; exit 1; }
cp "$src"/{api.py,worker.py,core.py,expression.py,Dockerfile,.dockerignore} .
cp "$src"/web/{main.js,view.html,style.css} web/
for svc in api worker web; do
  docker tag "local/voice-$svc:v11-$stamp" "${target[$svc]}"
done
docker compose up -d --force-recreate --no-build --pull never
sleep 2
for i in {1..90}; do
  if docker compose exec -T api python -c '
import json, urllib.request, os
r=urllib.request.Request("http://127.0.0.1:8000/api/v1/system/status",headers={"Authorization":"Bearer "+os.environ["ADMIN_KEY"]})
s=json.load(urllib.request.urlopen(r,timeout=3))
assert len(s["emotions"])==12 and s["worker"]
print(s["worker"])' 2>/dev/null; then
    echo 'V1.1 已启动，请刷新浏览器进行对比试听'
    exit 0
  fi
  sleep 3
done
docker compose logs --tail 35 api worker web
exit 1
