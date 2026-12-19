# 声库 · 私有语音合成服务

适用于单机 Linux、单张可见 NVIDIA GPU。Web 用 Vue 3 和 Element Plus，API 用 FastAPI，任务与音色信息写入本地 SQLite WAL。单个推理进程加载 Fun-CosyVoice3-0.5B-2512，未提供参考文本时在 CPU 上调用中文 Paraformer。长文逐段轮转，最终用 FFmpeg 编码为 24 kHz 单声道 128 kbps MP3。

## 安装

在 Ubuntu 服务器准备 Docker Compose、NVIDIA Container Toolkit、Bash、openssl、curl、python3 和 unzip。确认宿主机 GPU 1 空闲，根分区有足够的镜像构建空间。脚本会创建目录和 .env，无需重启 Docker，也不会修改驱动。首次构建需要 Docker Hub、GitHub、PyPI 和 ModelScope 网络访问。若通过宝塔上传压缩包，解压后确认隐藏文件 .dockerignore 存在。

~~~bash
mkdir -p /opt/voice-clone
unzip voice-clone.zip -d /opt/voice-clone
cd /opt/voice-clone
nvidia-smi --query-gpu=index,name,uuid,memory.free --format=csv
bash scripts/install.sh
docker compose ps
grep '^ADMIN_KEY=' .env
~~~

首次安装按索引 1 保存 GPU UUID 和随机管理员密钥，之后重复运行保留 .env。可编辑该文件覆盖 GPU_UUID、WEB_PORT、API_PORT。管理员密钥须为至少 24 位随机字符串，请勿发送给普通用户。检查脚本在首次启动时最多等 270 秒，若模型仍在加载可再执行 bash scripts/check.sh。检查通过只代表模型加载和心跳正常。

Web 与 API 仅绑定服务器回环地址。可用 SSH 隧道在本地访问，不要直接对公网暴露密钥和管理端口。

~~~bash
ssh -L 8080:127.0.0.1:8080 -L 8000:127.0.0.1:8000 用户名@服务器
~~~

浏览器打开 http://localhost:8080 ，用 .env 的 ADMIN_KEY 登录。API 文档在 http://localhost:8000/docs 。多人使用时通过宝塔 HTTPS 反代至 http://127.0.0.1:8080 ，保留 Authorization，上传限制至少 21 MB，读取超时大于 150 秒。麦克风访问需 localhost 或 HTTPS。管理员在“系统与密钥”中为每人生成独立密钥，密钥仅显示一次。撤销仅阻止该密钥后续访问，旧任务和文件仍受保留规则管理。

## 在真实 GPU 上验收

使用已获授权、3 到 30 秒、单人、清晰无音乐的 WAV 或 MP3。推荐 10 到 20 秒 WAV。可传第二个参数指定录音原文，省略时启用中文识别。

~~~bash
bash scripts/smoke.sh /absolute/path/sample.wav
~~~

脚本会创建私有音色、等待试听生成，再用其特征合成另一句话，并用 ffprobe 检查输出。人工试听音色和发音。验收结束后可在后台删除测试音色并单独移除脚本打印的测试副本。服务运行期间 worker 关闭网络。模型文件只读挂载在 /models 下。引擎更新或模型更换后先备份并重新提取音色，缓存不保证跨版本兼容。镜像内 /opt/cosy-revision 保存实际构建的上游 Git 提交。

## 调用示例

在服务器上执行，KEY 使用普通用户独立密钥。普通用户可以克隆私有音色，只有管理员可传 public=true 共享。authorized=true 表示调用方确认具有克隆和相应用途的授权。请保留授权证明。

~~~bash
BASE=http://127.0.0.1:8080/api/v1
AUTH="Authorization: Bearer $KEY"
curl -H "$AUTH" -F name=讲解员 -F authorized=true -F audio=@sample.wav "$BASE/voices/clone"
curl -H "$AUTH" "$BASE/voices"
curl -H "$AUTH" -H 'Content-Type: application/json' -d '{"voice_id":"替换为已就绪的ID","text":"今天是个好天气。","speed":1,"volume":1}' "$BASE/tts/tasks"
curl -H "$AUTH" "$BASE/tts/tasks/替换为任务ID"
curl -f -H "$AUTH" "$BASE/audio/替换为任务ID.mp3" -o output.mp3
~~~

- GET /tts/tasks?page=1&page_size=20 按页返回 items、total、page 和 page_size，每页 1 至 150 条，超出末页时返回最后一页。不传 page 时兼容原数组格式，最多返回 150 条。
- POST /tts/tasks 最长 20000 字，返回 task_id。查询状态为 completed 后按 url 下载，路径已含 /api/v1，下载同样需要 Bearer 认证。克隆任务通过相同查询接口跟踪。DELETE /tts/tasks/{id} 可取消等待或执行中任务，当前 GPU 分段可能继续计算，完成后丢弃。
- POST /tts 最长 300 字，默认返回完整音频，response_format 设为 url 可返回任务 JSON。若等待 120 秒仍未完成，将返回 HTTP 202 和 task_id。客户端应先检查状态码及 Content-Type，再写入音频文件。
- 单用户最多 10 个活动任务，全局 100 个。按任务轮转，每次最多 150 字。失败最多重试两次。已完成的同一用户同参数请求在 24 小时内可复用结果。进度按分段计。若要比较性能，使用不同文本避开缓存。
- 录音上限 20 MiB。可选 reference_text 必须与录音一致。音色改名用 PATCH /voices/{id} 的 name 表单字段。删除音色后立即禁止使用并取消未完成任务，worker 下一次清理时删除其录音和特征。合成 MP3 自任务完成起保留 24 小时，到期停止下载，缓存命中不会续期。KEEP_DAYS 只影响任务记录清理，音色试听不受影响。过期清理由 worker 周期执行，磁盘不足 20 GiB 时拒绝新任务。
- 服务数据为明文文件，限制 data、models 和 .env 的读取权限，只安装可信模型。推理日志可能包含文本。生产环境应按业务要求设置访问控制、备份与日志保留。

## 运维

已有镜像和模型时运行 `bash scripts/start.sh`，不构建、不拉取、不重新下载模型。若 Docker 默认地址池耗尽，脚本通过 iproute2 和 docker network inspect 排除当前路由及已配置的网络，生成本机专用 compose.override.yaml，为项目指定私有 /28 子网。保留此文件，不要复制到其他主机。未连接的 VPN 或未出现在路由表中的预留网段无法自动识别，可根据现场规划调整。恢复自动分配前请先停止项目并备份覆盖文件。

~~~bash
docker compose logs --tail 100 worker api
bash scripts/check.sh
docker compose stop
tar -czf ../voice-backup-$(date +%Y%m%d-%H%M%S).tgz data .env
docker compose start
~~~

备份含原始声音与密钥，请妥善加密保存。不要让多个 worker 共享同一 GPU，单实例使用文件锁。若 Docker 无法使用 GPU，先检查 NVIDIA Container Toolkit 与现有 daemon 配置，避免在有其他业务时直接重启 Docker。查看磁盘使用可运行 df -h 和 docker system df。删除语音服务容器不会自动移除宿主机数据。

## 本地开发检查

Python 3.12，PATH 需要 ffmpeg。在项目根目录执行以下命令。测试替身仅用于 tests，真实服务不存在模拟回退。

~~~bash
python -m pip install -r requirements.txt pytest httpx
python -m pytest -q
cd web
npm ci
npx vite build
~~~

本地测试覆盖 API、SQLite 队列、跨用户隔离和 FFmpeg 输出，不能代替真实模型验收。

## V1.1 情绪合成

升级包 voice-clone-v1.1.zip 请在原项目之外解压。确保当前三个服务运行中，使用常规本机 Docker 构建器，待任务完成后执行。脚本先从运行镜像构建本地补丁镜像，短暂停止三个服务，备份原文件与数据库，在数据库副本试迁移，再更新源文件、镜像标签并重建容器。保留 .env、compose.yaml、compose.override.yaml、端口、脚本、模型和录音。无需运行 install.sh。GPU 会重新加载。成功后刷新页面。

~~~bash
cd /home/jx01/work
unzip voice-clone-v1.1.zip -d voice-v11
bash voice-v11/scripts/upgrade-v11.sh /home/jx01/work/voice-clone
~~~

仅在需要回退时，进入旧项目目录，把下面的目录名换为升级时打印的备份路径。回退会恢复升级前数据库，升级后的任务及新增音色将不再登记。若升级后有写入，务必先备份整个 data 目录。备份中含私有信息，请限制访问。

~~~bash
cd /home/jx01/work/voice-clone
b=backup-v11-实际时间戳
test -s "$b/voice.db" && test -s "$b/images" && test -s "$b/source.tar" || exit 1
docker compose stop web api worker
mkdir "$b/after" && mv data/voice.db* "$b/after/" || exit 1
cp -a "$b"/voice.db* data/
tar -xf "$b/source.tar"
while read -r old tag; do docker tag "$old" "$tag"; done < "$b/images"
docker compose up -d --force-recreate --no-build --pull never
~~~

### 使用方法

- 先选旧音色，情绪选“温柔”，风格选“朋友交流”。点“生成三版”，试听前 100 字的原始克隆、自然聊天和当前设置。三次提交均计入配额，相同参数可能复用缓存。之后点“生成 MP3”处理全文。
- 音色库选择“补充录音”，用同一说话人的授权录音创建对应情绪，一种情绪保留一份。共享音色的附加录音也用于共享合成。删除主音色会删除关联录音，删除单个情绪录音会取消依赖它的未完成任务。已生成的 MP3 仍按保留期管理。
- 在 POST /api/v1/voices/clone 中沿用 name、audio、authorized 和可选 reference_text，同时增加 parent_id 和 emotion 即可补充录音。GET /api/v1/voices 返回 references，child 是试听及删除用的 ID。合成仍传主音色 ID。
- POST /api/v1/tts 和 POST /api/v1/tts/tasks 均接受下列请求。旧调用默认 original 情绪及智能停顿，设置 smart_pause=false 可恢复原分段及 120 毫秒间隔。网页初始选择 natural。
~~~json
{
  "voice_id": "主音色ID",
  "text": "听说你明天就回来了？太好了，我去接你！",
  "emotion": "happy",
  "mode": "auto",
  "emotion_level": "medium",
  "style": "friend",
  "instruction": "前半句带点惊喜，后半句带着笑意",
  "smart_pause": true
}
~~~

- emotion 支持 original、natural、happy、excited、gentle、sad、angry、surprised、serious、calm、comforting、questioning、custom。custom 必须填写 instruction，最多 200 字。
- style 支持 default、chat、friend、video、news、story、monologue、advertising、service、education、whisper。emotion_level 支持 low、medium、high。强度通过文字提示引导，实际控制程度取决于参考录音和模型。
- mode 为 auto 时优先选匹配录音。若无匹配录音或指定风格、强度变化、附加指令，调用 inference_instruct2。instruct 强制使用主录音加指令。reference 只用匹配的录音，不接受额外表达控制。任务详情 expression 返回实际模式和参考 ID。
- 智能停顿只在分段拼接处补足不足的静音，句内韵律由模型决定。最多 500 段。指令推理会重新读取参考录音以避免旧提示词干扰，耗时可能高于原始模式。建议先试听音色相似度和读音。
