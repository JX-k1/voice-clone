import json
import os
import secrets
import shutil
import time
from typing import Literal

from fastapi import APIRouter, Depends, FastAPI, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from core import MP3_TTL, ROOT, db, digest, enqueue, init, segments, uid
from expression import EMOTIONS, STYLES, split_text

init()
secret = os.environ["ADMIN_KEY"]
if len(secret) < 24:
    raise RuntimeError("ADMIN_KEY must have at least 24 characters")
app = FastAPI(title="声库", version="1.1")
r = APIRouter(prefix="/api/v1")


def check(ok, code=404, msg="记录不存在"):
    if not ok:
        raise HTTPException(code, msg)


bearer_dependency = Depends(HTTPBearer())


def user(auth=bearer_dependency):
    if secrets.compare_digest(digest(auth.credentials), digest(secret)):
        return "admin"
    with db() as c:
        row = c.execute(
            "SELECT id FROM keys WHERE token=?", (digest(auth.credentials),)
        ).fetchone()
        check(row, 401, "密钥无效")
        return row[0]


user_dependency = Depends(user)


def admin(u=user_dependency):
    check(u == "admin", 403, "需要管理员权限")
    return u


admin_dependency = Depends(admin)


@r.get("/keys")
def keys(u=admin_dependency):
    with db() as c:
        return c.execute("SELECT id,name FROM keys").fetchall()


@r.post("/keys")
def issue(name: str = Form(min_length=1, max_length=60), u=admin_dependency):
    token = secrets.token_urlsafe(32)
    with db(True) as c:
        c.execute("INSERT INTO keys VALUES(?,?,?)", (uid(), name, digest(token)))
    return {"token": token}


@r.delete("/keys/{key}")
def revoke(key: str, u=admin_dependency):
    with db(True) as c:
        c.execute("DELETE FROM keys WHERE id=?", (key,))
    return {"ok": True}


@r.get("/system/status")
def status(u=user_dependency):
    with db() as c:
        m = c.execute("SELECT stamp,info FROM monitor").fetchone()
        return {
            "admin": u == "admin",
            "emotions": {k: v[0] for k, v in EMOTIONS.items()},
            "styles": {k: v[0] for k, v in STYLES.items()},
            "worker": json.loads(m[1]) if m and time.time() - m[0] < 35 else None,
            "free_gb": round(shutil.disk_usage(ROOT).free / 1024**3, 1),
            "queued": c.execute(
                "SELECT count(*) FROM jobs WHERE status IN ('pending','processing')"
            ).fetchone()[0],
        }


def voice(c, v, u):
    row = c.execute(
        "SELECT * FROM voices WHERE id=? AND status!='deleted' AND (owner=? OR public=1 OR ?='admin')",
        (v, u, u),
    ).fetchone()
    check(row)
    return dict(row)


@r.get("/voices")
def voices(u=user_dependency):
    with db() as c:
        rows = c.execute(
            "SELECT id AS voice_id,name,status,public,created FROM voices WHERE id NOT IN (SELECT child FROM variants) AND status!='deleted' AND (public=1 OR owner=? OR ?='admin') ORDER BY created DESC",
            (u, u),
        ).fetchall()

        refs = {}
        for item in c.execute(
            "SELECT parent,child,emotion,status FROM variants JOIN voices ON voices.id=child WHERE owner=? OR public=1 OR ?='admin'",
            (u, u),
        ):
            refs.setdefault(item["parent"], []).append(dict(item))
        return [dict(row, references=refs.get(row["voice_id"], [])) for row in rows]


@r.post("/voices/clone", status_code=202)
def clone(
    audio: UploadFile,
    name: str = Form(min_length=1, max_length=60),
    reference_text: str = Form("", max_length=1000),
    public: bool = Form(False),
    parent_id: str = Form(""),
    emotion: str = Form(""),
    authorized: bool = Form(False),
    u=user_dependency,
):
    check(authorized and name.strip(), 422, "请确认声音授权并填写名称")
    check(not public or u == "admin", 403, "仅管理员可以共享")
    check(audio.size and audio.size <= 20 * 1024**2, 413, "录音应在 20MB 以内")
    check(bool(parent_id) == bool(emotion), 422, "请同时指定主音色和情绪")
    if parent_id:
        check(emotion in EMOTIONS and emotion != "custom", 422, "请选择具体情绪")
    v = uid()
    folder = ROOT / v
    folder.mkdir()
    try:
        with (folder / "source").open("wb") as f:
            shutil.copyfileobj(audio.file, f)
        with db(True) as c:
            owner = u
            if parent_id:
                parent = voice(c, parent_id, u)
                check(parent["owner"] == u or u == "admin", 403)
                check(
                    parent["status"] == "ready"
                    and not c.execute(
                        "SELECT 1 FROM variants WHERE child=?", (parent_id,)
                    ).fetchone(),
                    409,
                    "主音色尚未就绪或已是情绪录音",
                )
                check(
                    not c.execute(
                        "SELECT 1 FROM variants WHERE parent=? AND emotion=?",
                        (parent_id, emotion),
                    ).fetchone(),
                    409,
                    "该情绪已有录音，请先删除原录音",
                )
                public, owner = parent["public"], parent["owner"]
                c.execute("INSERT INTO variants VALUES(?,?,?)", (v, parent_id, emotion))
            c.execute(
                "INSERT INTO voices VALUES(?,?,?,?,?,'processing',?)",
                (v, name.strip(), owner, public, reference_text.strip(), time.time()),
            )
            j = enqueue(
                c, u, v, "clone", ["你好，这是我的声音。欢迎使用语音合成服务。"]
            )
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return {"voice_id": v, "task_id": j}


@r.get("/voices/{v}")
def detail(v: str, u=user_dependency):
    with db() as c:
        row = voice(c, v, u)
        if u not in ("admin", row["owner"]):
            row.pop("ref")
            row.pop("owner")
        return row


@r.get("/voices/{v}/preview")
def preview(v: str, u=user_dependency):
    with db() as c:
        check(voice(c, v, u)["status"] == "ready", 409, "音色尚未就绪")
    return FileResponse(ROOT / v / "preview.mp3", media_type="audio/mpeg")


@r.patch("/voices/{v}")
def rename(v: str, name: str = Form(min_length=1, max_length=60), u=user_dependency):
    with db(True) as c:
        check(voice(c, v, u)["owner"] == u or u == "admin", 403)
        c.execute("UPDATE voices SET name=? WHERE id=?", (name, v))
    return {"ok": True}


@r.delete("/voices/{v}")
def remove(v: str, u=user_dependency):
    with db(True) as c:
        check(voice(c, v, u)["owner"] == u or u == "admin", 403)
        ids = [v] + [
            r[0] for r in c.execute("SELECT child FROM variants WHERE parent=?", (v,))
        ]
        for vid in ids:
            c.execute(
                "UPDATE voices SET status='deleted',ref='',name='' WHERE id=?", (vid,)
            )
            c.execute(
                "UPDATE jobs SET status='cancelled',finished=? WHERE (voice=? OR json_extract(options,'$.reference_id')=?) AND status IN ('pending','processing')",
                (time.time(), vid, vid),
            )
        c.execute("DELETE FROM variants WHERE child=? OR parent=?", (v, v))
    return {"ok": True}


class Speech(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    voice_id: str
    emotion: str = "original"
    style: str = "default"
    emotion_level: Literal["low", "medium", "high"] = "medium"
    instruction: str = Field("", max_length=200)
    smart_pause: bool = True
    mode: Literal["auto", "instruct", "reference"] = "auto"
    text: str = Field(min_length=1, max_length=20000)
    speed: float = Field(default=1, ge=0.5, le=2)
    volume: float = Field(default=1, ge=0, le=2)


@r.post("/tts/tasks", status_code=202)
def submit(body: Speech, u=user_dependency):
    with db(True) as c:
        check(voice(c, body.voice_id, u)["status"] == "ready", 409, "音色尚未就绪")
        check(
            not c.execute(
                "SELECT 1 FROM variants WHERE child=?", (body.voice_id,)
            ).fetchone(),
            422,
            "请使用主音色 ID",
        )
        check(body.emotion == "original" or body.emotion in EMOTIONS, 422, "未知情绪")
        check(body.style == "default" or body.style in STYLES, 422, "未知风格")
        check(
            body.emotion != "custom" or body.instruction, 422, "自定义情绪需要填写指令"
        )
        check("<|" not in body.instruction, 422, "指令不能包含模型控制符")
        check(
            body.mode != "reference"
            or (
                not body.instruction
                and body.style == "default"
                and body.emotion != "custom"
                and body.emotion_level == "medium"
            ),
            422,
            "仅录音模式不接受指令、风格或强度",
        )
        ref = c.execute(
            "SELECT child FROM variants JOIN voices ON id=child WHERE parent=? AND emotion=? AND status='ready'",
            (body.voice_id, body.emotion),
        ).fetchone()
        if body.mode == "reference" and body.emotion != "original":
            check(ref, 409, "该情绪尚无可用录音")
        use_ref = ref and body.mode != "instruct"
        use_prompt = body.mode != "reference" and (
            body.instruction
            or body.style != "default"
            or body.emotion_level != "medium"
            or (body.emotion != "original" and not use_ref)
        )
        check(
            body.emotion != "original" or body.emotion_level == "medium",
            422,
            "原始模式不支持情绪强度",
        )
        check(body.mode != "instruct" or use_prompt, 422, "请选择情绪、风格或填写指令")
        opts = {
            "emotion": body.emotion,
            "style": body.style,
            "emotion_level": body.emotion_level,
            "instruction": body.instruction,
            "smart_pause": body.smart_pause,
            "mode": "instruct" if use_prompt else "reference",
            "reference_id": ref[0] if use_ref else body.voice_id,
        }
        options = json.dumps(opts, ensure_ascii=False, sort_keys=True)
        parts = split_text(body.text) if body.smart_pause else segments(body.text)
        check(len(parts) <= 500, 422, "分段超过 500，请减少换行或关闭智能停顿")
        cached = c.execute(
            "SELECT id FROM jobs WHERE owner=? AND voice=? AND kind='tts' AND status='completed' AND parts=? AND speed=? AND volume=? AND options=? AND finished>? ORDER BY finished DESC LIMIT 1",
            (
                u,
                body.voice_id,
                json.dumps(parts, ensure_ascii=False),
                body.speed,
                body.volume,
                options,
                time.time() - MP3_TTL,
            ),
        ).fetchone()
        if cached and (ROOT / (cached[0] + ".mp3")).is_file():
            return {"task_id": cached[0], "cached": True}
        return {
            "task_id": enqueue(
                c, u, body.voice_id, "tts", parts, body.speed, body.volume, options
            )
        }


def describe(row):
    d = dict(row)
    d["expression"] = json.loads(d.pop("options"))
    d["task_id"] = d.pop("id")
    d["progress"] = 100 * d["done"] // d["total"]
    finished = d.pop("finished")
    if (
        d["kind"] == "tts"
        and d["status"] == "completed"
        and finished <= time.time() - MP3_TTL
    ):
        d["status"] = "expired"
    if d["status"] == "completed":
        d["url"] = (
            "/api/v1/audio/" + d["task_id"] + ".mp3"
            if d["kind"] == "tts"
            else "/api/v1/voices/" + d["voice"] + "/preview"
        )
    return d


visible_jobs = " FROM jobs WHERE (owner=? OR ?='admin')"
query = (
    "SELECT id,options,owner,voice,kind,status,done,total,error,created,finished"
    + visible_jobs
)


@r.get("/tts/tasks")
def history(
    page: int | None = Query(None, ge=1),
    page_size: int = Query(20, ge=1, le=150),
    u=user_dependency,
):
    with db() as c:
        # Preserve the original array response for clients without pagination.
        if page is None:
            page_size, offset = 150, 0
        else:
            c.execute("BEGIN")
            total = c.execute("SELECT count(*)" + visible_jobs, (u, u)).fetchone()[0]
            page = min(page, max(1, (total + page_size - 1) // page_size))
            offset = (page - 1) * page_size
        items = [
            describe(x)
            for x in c.execute(
                query
                + " ORDER BY status IN ('pending','processing') DESC,created DESC,id DESC LIMIT ? OFFSET ?",
                (u, u, page_size, offset),
            )
        ]
        if page is None:
            return items
        return {"items": items, "total": total, "page": page, "page_size": page_size}


@r.get("/tts/tasks/{j}")
def task(j: str, u=user_dependency):
    with db() as c:
        row = c.execute(query + " AND id=?", (u, u, j)).fetchone()
        check(row)
        d = describe(row)
        if d["status"] == "pending":
            d["queue_position"] = c.execute(
                "SELECT count(*) FROM jobs WHERE status='processing' OR (status='pending' AND turn<=(SELECT turn FROM jobs WHERE id=?))",
                (j,),
            ).fetchone()[0]
        return d


@r.delete("/tts/tasks/{j}")
def cancel(j: str, u=user_dependency):
    with db(True) as c:
        row = c.execute(query + " AND id=?", (u, u, j)).fetchone()
        check(row)
        check(row["status"] in ("pending", "processing"), 409, "任务已经结束")
        c.execute(
            "UPDATE jobs SET status='cancelled',finished=? WHERE id=?", (time.time(), j)
        )
        if row["kind"] == "clone":
            c.execute("UPDATE voices SET status='failed' WHERE id=?", (row["voice"],))
    return {"ok": True}


@r.get("/audio/{j}.mp3")
def download(j: str, u=user_dependency):
    d = task(j, u)
    check(d["status"] == "completed" and d["kind"] == "tts")
    return FileResponse(
        ROOT / (j + ".mp3"), media_type="audio/mpeg", filename=j + ".mp3"
    )


class Sync(Speech):
    text: str = Field(min_length=1, max_length=300)
    response_format: Literal["url", "mp3"] = "mp3"


@r.post("/tts")
async def sync(body: Sync, u=user_dependency):
    import asyncio

    j = await asyncio.to_thread(submit, body, u)
    for _ in range(240):
        d = await asyncio.to_thread(task, j["task_id"], u)
        if d["status"] == "completed":
            return d if body.response_format == "url" else download(d["task_id"], u)
        if d["status"] in ("failed", "cancelled"):
            return JSONResponse(d, 409)
        await asyncio.sleep(0.5)
    return JSONResponse(j, 202)


app.include_router(r)
