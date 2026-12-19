import tempfile, os, io, wave, threading, time

tmp = tempfile.TemporaryDirectory()
os.environ.update(DATA_DIR=tmp.name, ADMIN_KEY="test-" + "x" * 30, MIN_FREE_GB="0")
from fastapi.testclient import TestClient
from api import app
from worker import process, recover, cleanup
from core import db, ROOT


class Stub:
    sr = 24000

    def recognize(self, path):
        return "测试录音"

    def render(self, folder, text):
        return bytes(48000)


def client(token):
    return TestClient(
        app,
        base_url="http://testserver/api/v1/",
        headers={"Authorization": "Bearer " + token},
    )


def test_flow():
    a = client(os.environ["ADMIN_KEY"])
    assert client("bad").get("voices").status_code == 401
    b = client(a.post("keys", data={"name": "张"}).json()["token"])
    f = io.BytesIO()
    with wave.open(f, "wb") as w:
        w.setparams((1, 2, 24000, 0, "NONE", ""))
        w.writeframes(bytes(24000 * 8))

    def clone(public):
        return a.post(
            "voices/clone",
            files={"audio": ("test.wav", f.getvalue())},
            data={"authorized": "true", "name": "普通话", "public": public},
        ).json()["voice_id"]

    v = clone(False)
    assert process(Stub())
    assert b.get("voices/" + v + "/preview").status_code == 404
    assert a.get("voices/" + v + "/preview").content.startswith(b"ID3")
    v = clone(True)
    process(Stub())
    assert len(b.get("voices").json()) == 1
    assert b.delete("voices/" + v).status_code == 403
    data = {"voice_id": v, "text": "语音。" * 120}
    j = "tts/tasks/" + a.post("tts/tasks", json=data).json()["task_id"]
    data["text"] = "你好"
    k = "tts/tasks/" + b.post("tts/tasks", json=data).json()["task_id"]
    process(Stub())
    assert a.get(j).json()["done"] == 1
    assert b.get(j).status_code == 404
    first = a.get("tts/tasks?page=1&page_size=2").json()
    second = a.get("tts/tasks?page=2&page_size=2").json()
    assert first["total"] == 4
    assert first["items"] + second["items"] == a.get("tts/tasks").json()
    assert b.get("tts/tasks?page=1").json()["total"] == 1
    assert a.get("tts/tasks?page=0").status_code == 422
    process(Stub())
    assert b.get(k).json()["status"] == "completed"
    with db(True) as c:
        c.execute("UPDATE jobs SET status='processing' WHERE status='pending'")
    recover()
    while process(Stub()):
        pass
    url = a.get(j).json()["url"]
    assert b.get("audio/" + url.split("/")[-1]).status_code == 404
    assert a.get("audio/" + url.split("/")[-1]).content.startswith(b"ID3")
    x = a.post("tts/tasks", json=data).json()["task_id"]
    assert a.delete("tts/tasks/" + x).is_success

    def run():
        for i in range(50):
            if process(Stub()):
                return
            time.sleep(0.05)

    t = threading.Thread(target=run)
    t.start()
    assert a.post("tts", json=data).content.startswith(b"ID3")
    t.join()
    assert a.post("tts/tasks", json=data).json()["cached"]
    assert a.post("tts", json={**data, "text": " " * 50}).status_code == 422
    assert b.post("tts", json={**data, "text": "语" * 301}).status_code == 422
    with db(True) as c:
        c.execute("UPDATE jobs SET finished=? WHERE kind='tts'", (time.time() - 86401,))
    assert a.get(j).json()["status"] == "expired"
    assert "url" not in a.get(j).json()
    assert a.get("audio/" + url.split("/")[-1]).status_code == 404
    assert (ROOT / url.split("/")[-1]).exists()
    cleanup()
    assert not (ROOT / url.split("/")[-1]).exists()
    assert a.get("voices/" + v + "/preview").is_success
    with db(True) as c:
        c.execute("UPDATE jobs SET finished=1 WHERE kind='tts'")
    cleanup()
    assert a.get("audio/" + url.split("/")[-1]).status_code == 404
    a.delete("voices/" + v)
    cleanup()
    assert not (ROOT / v).exists()


def test_expression():
    from expression import EMOTIONS, STYLES, gap, split_text
    from worker import Engine

    a = client(os.environ["ADMIN_KEY"])
    assert len(EMOTIONS) == 12 and len(STYLES) == 10
    calls = []

    class Recorded(Stub):
        def render(self, folder, text, instruction=""):
            calls.append((folder.name, text, instruction))
            return super().render(folder, text)

    engine = Recorded()
    audio = io.BytesIO()
    with wave.open(audio, "wb") as w:
        w.setparams((1, 2, 24000, 0, "NONE", ""))
        w.writeframes(bytes(192000))

    def add(**fields):
        return a.post(
            "voices/clone",
            files={"audio": ("test.wav", audio.getvalue())},
            data=dict(authorized=True, name="例", **fields),
        )

    v = add().json()["voice_id"]
    assert process(engine)

    def post(**fields):
        return a.post("tts/tasks", json=dict(voice_id=v, text="试试看。", **fields))

    assert post(emotion="unknown").status_code == 422
    assert post(emotion="custom").status_code == 422
    assert post(emotion="happy", mode="reference").status_code == 409
    for params in [
        dict(emotion="happy"),
        dict(emotion="happy", emotion_level="high", style="friend"),
        dict(emotion="custom", instruction="疲惫地说"),
    ]:
        assert not post(**params).json().get("cached")
        assert process(engine)
        assert calls[-1][2].endswith("<|endofprompt|>")
        assert post(**params).json()["cached"]
    tip = calls[-1][2]
    assert "疲惫" in tip
    variant = add(parent_id=v, emotion="happy").json()["voice_id"]
    assert process(engine)
    assert add(parent_id=v, emotion="happy").status_code == 409
    assert any(x["references"] for x in a.get("voices").json())
    assert not post(emotion="happy").json().get("cached")
    assert process(engine)
    assert calls[-1] == (variant, "试试看。", "")
    assert post(emotion="happy", mode="instruct").json()["cached"]
    j = post(emotion="happy", smart_pause=False).json()["task_id"]
    assert a.delete("voices/" + variant).is_success
    assert a.get("tts/tasks/" + j).json()["status"] == "cancelled"
    assert post(emotion="happy").json()["cached"]
    assert len(split_text("第一段。\n下一段。")) == 2
    assert max(map(len, split_text("长" * 401))) <= 150
    pcm = ROOT / "silence.pcm"
    pcm.write_bytes(bytes(2400 * 2))
    assert gap(pcm, pcm, "。", 24000, 1) == 3360
    assert gap(pcm, pcm, "，", 24000, 1) == 0

    class Model:
        def inference_instruct2(self, *args, **kwargs):
            assert args[1] == tip and args[2].endswith("reference.wav")
            assert kwargs == dict(stream=False)
            return "frames"

    real = Engine.__new__(Engine)
    real.model = Model()
    real.pcm = lambda frames: frames
    assert real.render(ROOT / v, "试试看。", tip) == "frames"
    a.delete("voices/" + v)
    cleanup()


def test_legacy_database(tmp_path, monkeypatch):
    import core
    import sqlite3

    monkeypatch.setattr(core, "ROOT", tmp_path)
    with sqlite3.connect(tmp_path / "voice.db") as c:
        c.executescript("""
        CREATE TABLE voices(id TEXT PRIMARY KEY,name TEXT,owner TEXT,public INTEGER,ref TEXT,status TEXT,created REAL);
        CREATE TABLE jobs(id TEXT PRIMARY KEY,owner TEXT,voice TEXT,kind TEXT,parts TEXT,speed REAL,volume REAL,status TEXT,done INTEGER,total INTEGER,tries INTEGER,error TEXT,created REAL,turn REAL,finished REAL);
        INSERT INTO voices VALUES('old','旧音色','admin',1,'原文','ready',1);
        INSERT INTO jobs VALUES('oldjob','admin','old','tts','["你好"]',1,1,'pending',0,1,0,'',1,1,NULL);
        """)
    c.close()
    core.init()
    core.init()
    a = client(os.environ["ADMIN_KEY"])
    assert a.get("tts/tasks/oldjob").json()["expression"] == {}
    assert a.get("voices").json()[0]["references"] == []
    assert (
        a.post(
            "tts/tasks", json={"voice_id": "old", "text": "你好", "emotion": "gentle"}
        ).status_code
        == 202
    )
