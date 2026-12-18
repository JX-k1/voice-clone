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
        c.execute("UPDATE jobs SET finished=1 WHERE kind='tts'")
    cleanup()
    assert a.get("audio/" + url.split("/")[-1]).status_code == 404
    a.delete("voices/" + v)
    cleanup()
    assert not (ROOT / v).exists()
