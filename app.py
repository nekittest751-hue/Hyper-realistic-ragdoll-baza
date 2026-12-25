from __future__ import annotations

import io
import os
import secrets
import sqlite3
import time
import urllib.request
import zipfile
from typing import Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field

ASSET_URL = os.getenv(
    "ASSET_ARCHIVE_URL",
    "https://662946bd-8207-4c2e-869e-9c9f00c7bb80.sandbox.floot.app/_cdn/static/c0249d64-b353-4806-8e91-555a789b8dc9-baza_test_range_assets.zip",
)
DB_PATH = os.getenv("DATABASE_PATH", "/tmp/baza_test_range.sqlite3")
MAX_PLAYERS = 16
PLAYER_TTL = 18
ROOM_TTL = 60 * 60 * 12
ASSETS: dict[str, bytes] = {}

app = FastAPI(title="BAZA TEST RANGE 1.0 API", version="1.0.0")


def db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS rooms (
            code TEXT PRIMARY KEY, name TEXT NOT NULL, is_public INTEGER NOT NULL,
            created_at REAL NOT NULL, updated_at REAL NOT NULL
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS players (
            room_code TEXT NOT NULL, player_id TEXT NOT NULL, name TEXT NOT NULL,
            x REAL NOT NULL DEFAULT 0, y REAL NOT NULL DEFAULT 1.7,
            z REAL NOT NULL DEFAULT 0, yaw REAL NOT NULL DEFAULT 0,
            interior INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL,
            PRIMARY KEY(room_code, player_id),
            FOREIGN KEY(room_code) REFERENCES rooms(code) ON DELETE CASCADE
        )""")
        c.execute("CREATE INDEX IF NOT EXISTS idx_players_updated ON players(updated_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_rooms_public ON rooms(is_public, updated_at)")


def load_assets():
    request = urllib.request.Request(ASSET_URL, headers={"User-Agent": "BAZA-TEST-RANGE/1.0"})
    with urllib.request.urlopen(request, timeout=45) as response:
        archive_bytes = response.read()
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        ASSETS["index.html"] = archive.read("index.html")
        ASSETS["logo.webp"] = archive.read("logo.webp")


def cleanup(c):
    now = time.time()
    c.execute("DELETE FROM players WHERE updated_at < ?", (now - PLAYER_TTL,))
    c.execute("DELETE FROM rooms WHERE updated_at < ?", (now - ROOM_TTL,))


def room_payload(c, code):
    room = c.execute("SELECT * FROM rooms WHERE code=?", (code,)).fetchone()
    if not room:
        return None
    players = c.execute(
        "SELECT COUNT(*) AS n FROM players WHERE room_code=? AND updated_at>=?",
        (code, time.time() - PLAYER_TTL),
    ).fetchone()["n"]
    return {"code": room["code"], "name": room["name"], "public": bool(room["is_public"]), "players": players}


def new_code(c):
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    for _ in range(30):
        code = "".join(secrets.choice(alphabet) for _ in range(6))
        if not c.execute("SELECT 1 FROM rooms WHERE code=?", (code,)).fetchone():
            return code
    raise HTTPException(503, "Не удалось создать код сервера. Попробуй ещё раз.")


class CreateRoom(BaseModel):
    name: str = Field(default="Зимний сервер", max_length=24)
    public: bool = True
    player_id: str = Field(min_length=1, max_length=80)
    player_name: str = Field(default="Игрок", max_length=24)


class JoinRoom(BaseModel):
    id: str = Field(min_length=1, max_length=80)
    name: str = Field(default="Игрок", max_length=24)


class PlayerState(BaseModel):
    id: str = Field(min_length=1, max_length=80)
    name: str = Field(default="Игрок", max_length=24)
    x: float = Field(default=0, ge=-10000, le=10000)
    y: float = Field(default=1.7, ge=-1000, le=10000)
    z: float = Field(default=0, ge=-10000, le=10000)
    yaw: float = Field(default=0, ge=-100000, le=100000)
    interior: bool = False


@app.on_event("startup")
def startup():
    init_db()
    load_assets()


@app.get("/healthz")
def health():
    return {"ok": True, "service": "baza-test-range", "version": "1.0.0", "assets_loaded": bool(ASSETS)}


@app.get("/api/rooms")
def list_rooms():
    with db() as c:
        cleanup(c)
        rows = c.execute("SELECT code FROM rooms WHERE is_public=1 ORDER BY updated_at DESC LIMIT 50").fetchall()
        rooms = [room_payload(c, r["code"]) for r in rows]
        return {"rooms": [r for r in rooms if r and r["players"] > 0]}


@app.post("/api/rooms")
def create_room(data: CreateRoom):
    with db() as c:
        cleanup(c)
        code = new_code(c)
        now = time.time()
        name = data.name.strip() or "Зимний сервер"
        c.execute(
            "INSERT INTO rooms(code,name,is_public,created_at,updated_at) VALUES(?,?,?,?,?)",
            (code, name, int(data.public), now, now),
        )
        c.execute(
            "INSERT INTO players(room_code,player_id,name,updated_at) VALUES(?,?,?,?)",
            (code, data.player_id, data.player_name, now),
        )
        return {"room": room_payload(c, code)}


@app.post("/api/rooms/{code}/join")
def join_room(code: str, data: JoinRoom):
    code = code.upper()
    with db() as c:
        cleanup(c)
        room = c.execute("SELECT code FROM rooms WHERE code=?", (code,)).fetchone()
        if not room:
            raise HTTPException(404, "Сервер не найден или уже закрыт.")
        active = c.execute(
            "SELECT COUNT(*) AS n FROM players WHERE room_code=? AND updated_at>=? AND player_id<>?",
            (code, time.time() - PLAYER_TTL, data.id),
        ).fetchone()["n"]
        if active >= MAX_PLAYERS:
            raise HTTPException(409, "На сервере уже 16 игроков.")
        now = time.time()
        c.execute(
            "INSERT INTO players(room_code,player_id,name,updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(room_code,player_id) DO UPDATE SET name=excluded.name,updated_at=excluded.updated_at",
            (code, data.id, data.name, now),
        )
        c.execute("UPDATE rooms SET updated_at=? WHERE code=?", (now, code))
        return {"room": room_payload(c, code)}


@app.post("/api/rooms/{code}/state")
def update_state(code: str, data: PlayerState):
    code = code.upper()
    with db() as c:
        cleanup(c)
        if not c.execute("SELECT 1 FROM rooms WHERE code=?", (code,)).fetchone():
            raise HTTPException(404, "Сервер больше не существует.")
        now = time.time()
        c.execute(
            """INSERT INTO players(room_code,player_id,name,x,y,z,yaw,interior,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(room_code,player_id) DO UPDATE SET
            name=excluded.name,x=excluded.x,y=excluded.y,z=excluded.z,yaw=excluded.yaw,
            interior=excluded.interior,updated_at=excluded.updated_at""",
            (code, data.id, data.name, data.x, data.y, data.z, data.yaw, int(data.interior), now),
        )
        c.execute("UPDATE rooms SET updated_at=? WHERE code=?", (now, code))
        return {"ok": True}


@app.get("/api/rooms/{code}/state")
def get_state(code: str, id: Optional[str] = Query(default=None, max_length=80)):
    code = code.upper()
    with db() as c:
        cleanup(c)
        if not c.execute("SELECT 1 FROM rooms WHERE code=?", (code,)).fetchone():
            raise HTTPException(404, "Сервер больше не существует.")
        rows = c.execute(
            "SELECT player_id,name,x,y,z,yaw,interior FROM players WHERE room_code=? AND updated_at>=?",
            (code, time.time() - PLAYER_TTL),
        ).fetchall()
        return {
            "players": [
                {"id": r["player_id"], "name": r["name"], "x": r["x"], "y": r["y"],
                 "z": r["z"], "yaw": r["yaw"], "interior": bool(r["interior"])}
                for r in rows
            ]
        }


@app.get("/")
def index():
    if "index.html" not in ASSETS:
        raise HTTPException(503, "Игра загружается. Обнови страницу через несколько секунд.")
    return HTMLResponse(ASSETS["index.html"].decode("utf-8"))


@app.get("/logo.webp")
def logo():
    if "logo.webp" not in ASSETS:
        raise HTTPException(503, "Логотип ещё загружается.")
    return Response(ASSETS["logo.webp"], media_type="image/webp")
