import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(os.getenv("DATA_DIR", "data")).resolve()
ROOT.mkdir(exist_ok=True, parents=True)
MP3_TTL = 24 * 60 * 60


def uid():
    return uuid.uuid4().hex


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


@contextmanager
def db(write=False):
    c = sqlite3.connect(ROOT / "voice.db", timeout=15)
    c.row_factory = sqlite3.Row
    try:
        if write:
            c.execute("BEGIN IMMEDIATE")
        yield c
        c.commit()
    finally:
        c.close()


def init():
    with db() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS keys(id TEXT PRIMARY KEY,name TEXT,token TEXT UNIQUE);
        CREATE TABLE IF NOT EXISTS voices(id TEXT PRIMARY KEY,name TEXT,owner TEXT,public INTEGER,ref TEXT,status TEXT,created REAL);
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,owner TEXT,voice TEXT,kind TEXT,parts TEXT,speed REAL,volume REAL,status TEXT,done INTEGER,total INTEGER,tries INTEGER,error TEXT,created REAL,turn REAL,finished REAL);
        CREATE INDEX IF NOT EXISTS queue ON jobs(status,turn);
        CREATE TABLE IF NOT EXISTS monitor(id INTEGER PRIMARY KEY,stamp REAL,info TEXT);
        CREATE TABLE IF NOT EXISTS variants(child TEXT PRIMARY KEY,parent TEXT,emotion TEXT);
        CREATE UNIQUE INDEX IF NOT EXISTS by_emotion ON variants(parent,emotion);
        """)
        c.execute("BEGIN IMMEDIATE")
        if "options" not in {row[1] for row in c.execute("PRAGMA table_info(jobs)")}:
            c.execute("ALTER TABLE jobs ADD COLUMN options TEXT NOT NULL DEFAULT '{}'")


def segments(s):
    out = []
    while len(s) > 150:
        ends = list(re.finditer(r"[。！？；\n.!?]", s[:150])) or list(
            re.finditer("[，, ]", s[:150])
        )
        n = ends[-1].end() if ends else 150
        if s[:n].strip():
            out.append(s[:n].strip())
        s = s[n:].lstrip()
    if s:
        out.append(s)
    return out


def low_disk():
    return shutil.disk_usage(ROOT).free < float(os.getenv("MIN_FREE_GB", "1")) * 1024**3


def enqueue(c, owner, voice, kind, parts, speed=1, volume=1, options="{}"):
    from fastapi import HTTPException

    if low_disk():
        raise HTTPException(507, "磁盘空间不足")
    count, mine = c.execute(
        "SELECT count(*),sum(owner=?) FROM jobs WHERE status IN ('pending','processing')",
        (owner,),
    ).fetchone()
    if count >= 100 or (mine or 0) >= 10:
        raise HTTPException(429, "排队任务过多")
    j = uid()
    now = time.time()
    c.execute(
        "INSERT INTO jobs VALUES(?,?,?,?,?,?,?,'pending',0,?,0,'',?,?,NULL,?)",
        (
            j,
            owner,
            voice,
            kind,
            json.dumps(parts, ensure_ascii=False),
            speed,
            volume,
            len(parts),
            now,
            now,
            options,
        ),
    )
    return j
