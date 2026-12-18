import json
import os
import secrets
import shutil
import time
from typing import Literal

from fastapi import APIRouter, Depends, FastAPI, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from core import ROOT, db, digest, enqueue, init, segments, uid

init()
secret = os.environ["ADMIN_KEY"]
if len(secret) < 24:
    raise RuntimeError("ADMIN_KEY must have at least 24 characters")
app = FastAPI(title="声库", version="1.0")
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
        return c.execute(
            "SELECT id AS voice_id,name,status,public,created FROM voices WHERE status!='deleted' AND (public=1 OR owner=? OR ?='admin') ORDER BY created DESC",
            (u, u),
        ).fetchall()


@r.post("/voices/clone", status_code=202)
def clone(
    audio: UploadFile,
    name: str = Form(min_length=1, max_length=60),
    reference_text: str = Form("", max_length=1000),
    public: bool = Form(False),
    authorized: bool = Form(False),
    u=user_dependency,
):
    check(authorized and name.strip(), 422, "请确认声音授权并填写名称")
    check(not public or u == "admin", 403, "仅管理员可以共享")
    check(audio.size and audio.size <= 20 * 1024**2, 413, "录音应在 20MB 以内")
    v = uid()
    folder = ROOT / v
    folder.mkdir()
    try:
        with (folder / "source").open("wb") as f:
            shutil.copyfileobj(audio.file, f)
        with db(True) as c:
            c.execute(
                "INSERT INTO voices VALUES(?,?,?,?,?,'processing',?)",
                (v, name.strip(), u, public, reference_text.strip(), time.time()),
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
        c.execute("UPDATE voices SET status='deleted',ref='',name='' WHERE id=?", (v,))
        c.execute(
            "UPDATE jobs SET status='cancelled',finished=? WHERE voice=? AND status IN ('pending','processing')",
            (time.time(), v),
        )
    return {"ok": True}


class Speech(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    voice_id: str
    text: str = Field(min_length=1, max_length=20000)
    speed: float = Field(default=1, ge=0.5, le=2)
    volume: float = Field(default=1, ge=0, le=2)


@r.post("/tts/tasks", status_code=202)
def submit(body: Speech, u=user_dependency):
    with db(True) as c:
        check(voice(c, body.voice_id, u)["status"] == "ready", 409, "音色尚未就绪")
        parts = segments(body.text)
        cached = c.execute(
            "SELECT id FROM jobs WHERE owner=? AND voice=? AND kind='tts' AND status='completed' AND parts=? AND speed=? AND volume=? AND finished>? ORDER BY finished DESC LIMIT 1",
            (
                u,
                body.voice_id,
                json.dumps(parts, ensure_ascii=False),
                body.speed,
                body.volume,
                time.time() - 86400,
            ),
        ).fetchone()
        if cached and (ROOT / (cached[0] + ".mp3")).is_file():
            return {"task_id": cached[0], "cached": True}
        return {
            "task_id": enqueue(
                c, u, body.voice_id, "tts", parts, body.speed, body.volume
            )
        }


def describe(row):
    d = dict(row)
    d["task_id"] = d.pop("id")
    d["progress"] = 100 * d["done"] // d["total"]
    if d["status"] == "completed":
        d["url"] = (
            "/api/v1/audio/" + d["task_id"] + ".mp3"
            if d["kind"] == "tts"
            else "/api/v1/voices/" + d["voice"] + "/preview"
        )
    return d


query = "SELECT id,owner,voice,kind,status,done,total,error,created FROM jobs WHERE (owner=? OR ?='admin')"


@r.get("/tts/tasks")
def history(u=user_dependency):
    with db() as c:
        return [
            describe(x)
            for x in c.execute(
                query
                + " ORDER BY status IN ('pending','processing') DESC,created DESC LIMIT 150",
                (u, u),
            )
        ]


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
