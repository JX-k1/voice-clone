import json
import os
import shutil
import subprocess
import threading
import time
import traceback
import wave

from core import MP3_TTL, ROOT, db, init, low_disk
from expression import directive, gap


def ff(args, source=None):
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", *args],
        input=source,
        check=True,
        timeout=150,
    )


class Engine:
    def __init__(self):
        import torch
        from cosyvoice.cli.cosyvoice import AutoModel

        if not torch.cuda.is_available():
            raise RuntimeError("GPU unavailable")
        self.model = AutoModel(model_dir="/models/cosy", fp16=True)
        self.asr = None
        self.sr = self.model.sample_rate

    def recognize(self, path):
        if self.asr is None:
            from funasr import AutoModel

            self.asr = AutoModel(model="/models/asr", device="cpu", disable_update=True)
        return self.asr.generate(input=str(path))[0]["text"].strip()

    def render(self, folder, text, instruction=""):
        if instruction:
            # Cached spk2info contains the original prompt, so use WAV directly.
            frames = self.model.inference_instruct2(
                text, instruction, str(folder / "reference.wav"), stream=False
            )
            return self.pcm(frames)
        return self.original(folder, text)

    @staticmethod
    def pcm(frames):
        result = b"".join(
            (x["tts_speech"].detach().float().cpu().clamp(-1, 1) * 32767)
            .short()
            .numpy()
            .tobytes()
            for x in frames
        )
        if not result:
            raise ValueError("未生成有效语音")
        return result

    def original(self, folder, text):
        import torch

        m = self.model
        cache = folder / "features.pt"
        name = folder.name
        speakers = m.frontend.spk2info
        try:
            if cache.exists():
                speakers[name] = torch.load(cache, weights_only=True)
            else:
                prompt = "You are a helpful assistant.<|endofprompt|>" + (
                    folder / "reference.txt"
                ).read_text("utf8")
                m.add_zero_shot_spk(prompt, str(folder / "reference.wav"), name)
                torch.save(speakers[name], folder / "features.tmp")
                (folder / "features.tmp").replace(cache)
            return self.pcm(
                m.inference_zero_shot(text, "", "", zero_shot_spk_id=name, stream=False)
            )
        finally:
            speakers.pop(name, None)


def prepare(engine, folder, ref):
    audio = folder / "reference.wav"
    ff(
        [
            "-protocol_whitelist",
            "pipe",
            "-format_whitelist",
            "wav,mp3,mov,matroska,webm,ogg,flac",
            "-i",
            "pipe:0",
            "-t",
            "31",
            "-vn",
            "-ac",
            "1",
            "-ar",
            "24000",
            "-c:a",
            "pcm_s16le",
            str(audio),
        ],
        (folder / "source").read_bytes(),
    )
    with wave.open(str(audio)) as w:
        if not 3 <= w.getnframes() / w.getframerate() <= 30:
            raise ValueError("请上传 3 至 30 秒的单人录音")
    ref = ref or engine.recognize(audio)
    if not ref:
        raise ValueError("请补充录音对应文本")
    (folder / "reference.txt").write_text(ref, encoding="utf8")
    return ref


def process(engine):
    with db(True) as c:
        row = c.execute(
            "SELECT * FROM jobs WHERE status='pending' ORDER BY turn LIMIT 1"
        ).fetchone()
        if not row:
            return False
        j, v, n = row["id"], row["voice"], row["done"]
        clone = row["kind"] == "clone"
        ref = c.execute("SELECT ref FROM voices WHERE id=?", (v,)).fetchone()[0]
        c.execute("UPDATE jobs SET status='processing' WHERE id=?", (j,))
    opts = json.loads(row["options"])
    folder = ROOT / opts.get("reference_id", v)
    parts = json.loads(row["parts"])
    tmp = ROOT / j
    try:
        if low_disk():
            raise ValueError("磁盘空间不足")
        tmp.mkdir(exist_ok=True)
        if clone:
            ref = prepare(engine, folder, ref)
        part = tmp / f"{n}.pcm"
        if not part.exists():
            instruction = directive(opts) if opts.get("mode") == "instruct" else ""
            text = parts[n].strip()
            buf = (
                engine.render(folder, text, instruction)
                if instruction
                else engine.render(folder, text)
            )
            (tmp / "writing").write_bytes(buf)
            (tmp / "writing").replace(part)
        last = n + 1 == row["total"]
        if last:
            with (tmp / "whole.pcm").open("wb") as f:
                for i in range(n + 1):
                    if i:
                        samples = int(engine.sr * 0.12)
                        if opts.get("smart_pause"):
                            samples = gap(
                                tmp / f"{i - 1}.pcm",
                                tmp / f"{i}.pcm",
                                parts[i - 1],
                                engine.sr,
                                row["speed"],
                            )
                        f.write(bytes(samples * 2))
                    with (tmp / f"{i}.pcm").open("rb") as p:
                        shutil.copyfileobj(p, f)
            ff(
                [
                    "-f",
                    "s16le",
                    "-ar",
                    str(engine.sr),
                    "-ac",
                    "1",
                    "-i",
                    str(tmp / "whole.pcm"),
                    "-af",
                    f"atempo={row['speed']},volume={row['volume']}",
                    "-ar",
                    "24000",
                    "-b:a",
                    "128k",
                    str(tmp / "out.mp3"),
                ]
            )
        with db(True) as c:
            now = time.time()
            changed = c.execute(
                "UPDATE jobs SET status=?,done=done+1,tries=0,error='',turn=?,finished=? WHERE id=? AND status='processing'",
                ("completed" if last else "pending", now, now if last else None, j),
            ).rowcount
            if changed and last:
                (tmp / "out.mp3").replace(
                    folder / "preview.mp3" if clone else ROOT / (j + ".mp3")
                )
                if clone:
                    c.execute(
                        "UPDATE voices SET status='ready',ref=? WHERE id=?", (ref, v)
                    )
        if last or not changed:
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:  # noqa: BLE001 - isolate per-job model failures
        traceback.print_exc()
        failed = row["tries"] >= 2 or isinstance(e, ValueError)
        msg = (
            str(e)
            if type(e) == ValueError and str(e).startswith(("请", "未生成", "磁盘"))
            else "处理失败，请检查录音、文本及推理日志"
        )
        with db(True) as c:
            if (
                c.execute(
                    "UPDATE jobs SET status=?,tries=tries+1,error=?,turn=?,finished=? WHERE id=? AND status='processing'",
                    (
                        "failed" if failed else "pending",
                        msg,
                        time.time(),
                        time.time() if failed else None,
                        j,
                    ),
                ).rowcount
                and clone
                and failed
            ):
                c.execute("UPDATE voices SET status='failed' WHERE id=?", (v,))
    return True


def expire_audio():
    with db() as c:
        due = c.execute(
            "SELECT id FROM jobs WHERE kind='tts' AND status='completed' AND finished<=?",
            (time.time() - MP3_TTL,),
        ).fetchall()
    expired = []
    for (j,) in due:
        try:
            (ROOT / (j + ".mp3")).unlink(missing_ok=True)
        except OSError:
            traceback.print_exc()
            continue
        expired.append((j,))
    if expired:
        with db(True) as c:
            c.executemany(
                "UPDATE jobs SET status='expired',parts='[]' WHERE id=?",
                expired,
            )


def cleanup_history():
    now = time.time()
    history_cutoff = now - 86400 * (int(os.getenv("KEEP_DAYS", "30")) + 1)
    with db(True) as c:
        jobs = c.execute(
            "SELECT id FROM jobs WHERE status IN ('failed','cancelled')"
        ).fetchall()
        deleted = c.execute("SELECT id FROM voices WHERE status='deleted'").fetchall()
        c.execute(
            "UPDATE jobs SET parts='[]' WHERE status IN ('cancelled','failed') AND parts!='[]'"
        )
        c.execute(
            "DELETE FROM jobs WHERE status IN ('expired','cancelled','failed') AND finished<?",
            (history_cutoff,),
        )
    for (j,) in jobs:
        shutil.rmtree(ROOT / j, ignore_errors=True)
        (ROOT / (j + ".mp3")).unlink(missing_ok=True)
    for (v,) in deleted:
        shutil.rmtree(ROOT / v, ignore_errors=True)


def cleanup():
    expire_audio()
    cleanup_history()


def audio_cleanup_loop():
    while True:
        try:
            expire_audio()
        except Exception:
            traceback.print_exc()
        time.sleep(60)


def heartbeat():
    import torch

    while True:
        free, total = torch.cuda.mem_get_info()
        with db(True) as c:
            c.execute(
                "INSERT OR REPLACE INTO monitor VALUES(1,?,?)",
                (
                    time.time(),
                    json.dumps(
                        {
                            "gpu": torch.cuda.get_device_name(),
                            "free_mb": free // 2**20,
                            "total_mb": total // 2**20,
                        }
                    ),
                ),
            )
        time.sleep(10)


def recover():
    with db(True) as c:
        c.execute("DELETE FROM monitor")
        c.execute("UPDATE jobs SET status='pending' WHERE status='processing'")


if __name__ == "__main__":
    import fcntl

    lock = (ROOT / "worker.lock").open("w")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    init()
    recover()
    threading.Thread(target=audio_cleanup_loop, daemon=True).start()
    engine = Engine()
    threading.Thread(target=heartbeat, daemon=True).start()
    next_gc = 0
    while True:
        if time.time() >= next_gc:
            cleanup_history()
            next_gc = time.time() + 60
        if not process(engine):
            time.sleep(0.35)
