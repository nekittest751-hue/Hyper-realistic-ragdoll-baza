import os
import re
import sqlite3
import secrets
import string
import time
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = os.getenv("DATABASE_PATH", "/var/data/baza_rooms.sqlite3")
if not Path(DB_PATH).parent.exists():
    DB_PATH = str(BASE_DIR / "baza_rooms.sqlite3")

app = FastAPI(title="BAZA TEST RANGE 1.0 Multiplayer", version="1.0.0")


def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    return con


@app.on_event("startup")
def startup():
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS rooms (
            code TEXT PRIMARY KEY, name TEXT NOT NULL, is_public INTEGER NOT NULL,
            created REAL NOT NULL, last_active REAL NOT NULL
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS players (
            id TEXT NOT NULL, room_code TEXT NOT NULL, name TEXT NOT NULL,
            x REAL NOT NULL DEFAULT 0, y REAL NOT NULL DEFAULT 1.7,
            z REAL NOT NULL DEFAULT 13, yaw REAL NOT NULL DEFAULT 0,
            interior INTEGER NOT NULL DEFAULT 0, updated REAL NOT NULL,
            PRIMARY KEY(id, room_code),
            FOREIGN KEY(room_code) REFERENCES rooms(code) ON DELETE CASCADE
        )""")
        con.execute("CREATE INDEX IF NOT EXISTS idx_players_room ON players(room_code, updated)")


class CreateRoom(BaseModel):
    name: str = Field(default="Зимний сервер", max_length=24)
    public: bool = True
    player_id: str = Field(min_length=1, max_length=80)
    player_name: str = Field(default="Игрок", max_length=20)


class JoinRoom(BaseModel):
    id: str = Field(min_length=1, max_length=80)
    name: str = Field(default="Игрок", max_length=20)


class PlayerState(BaseModel):
    id: str = Field(min_length=1, max_length=80)
    name: str = Field(default="Игрок", max_length=20)
    x: float = Field(ge=-500, le=500)
    y: float = Field(ge=-100, le=300)
    z: float = Field(ge=-500, le=500)
    yaw: float = Field(ge=-1000, le=1000)
    interior: bool = False


def clean_name(value: str, default: str) -> str:
    value = re.sub(r"[<>\x00-\x1f]", "", value).strip()
    return (value or default)[:24]


def make_code(con):
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    for _ in range(30):
        code = "".join(secrets.choice(alphabet) for _ in range(6))
        if not con.execute("SELECT 1 FROM rooms WHERE code=?", (code,)).fetchone():
            return code
    raise HTTPException(503, "Не удалось создать код. Попробуй ещё раз.")


def room_payload(con, code):
    room = con.execute("SELECT * FROM rooms WHERE code=?", (code,)).fetchone()
    if not room:
        raise HTTPException(404, "Сервер не найден или уже закрыт")
    count = con.execute("SELECT COUNT(*) FROM players WHERE room_code=? AND updated> ?", (code, time.time()-20)).fetchone()[0]
    return {"code": room["code"], "name": room["name"], "public": bool(room["is_public"]), "players": count}


@app.get("/api/health")
def health():
    return {"ok": True, "game": "BAZA TEST RANGE 1.0"}


@app.get("/api/rooms")
def list_rooms():
    now = time.time()
    with db() as con:
        con.execute("DELETE FROM players WHERE updated<?", (now-45,))
        con.execute("DELETE FROM rooms WHERE last_active<?", (now-86400,))
        rows = con.execute("""SELECT r.code,r.name,COUNT(p.id) AS players
            FROM rooms r LEFT JOIN players p ON p.room_code=r.code AND p.updated>?
            WHERE r.is_public=1 AND r.last_active>? GROUP BY r.code
            ORDER BY r.last_active DESC LIMIT 30""", (now-20, now-86400)).fetchall()
        return {"rooms": [{"code":r["code"],"name":r["name"],"players":r["players"]} for r in rows]}


@app.post("/api/rooms")
def create_room(body: CreateRoom):
    now = time.time()
    with db() as con:
        code = make_code(con)
        name = clean_name(body.name, "Зимний сервер")
        con.execute("INSERT INTO rooms(code,name,is_public,created,last_active) VALUES(?,?,?,?,?)",
                    (code, name, int(body.public), now, now))
        con.execute("INSERT INTO players(id,room_code,name,updated) VALUES(?,?,?,?)",
                    (body.player_id, code, clean_name(body.player_name, "Игрок"), now))
        return {"room": room_payload(con, code)}


@app.post("/api/rooms/{code}/join")
def join_room(code: str, body: JoinRoom):
    code = code.upper()
    now = time.time()
    with db() as con:
        room = con.execute("SELECT code FROM rooms WHERE code=?", (code,)).fetchone()
        if not room:
            raise HTTPException(404, "Неверный код сервера")
        con.execute("DELETE FROM players WHERE room_code=? AND updated<?", (code, now-45))
        existing = con.execute("SELECT 1 FROM players WHERE room_code=? AND id=?", (code, body.id)).fetchone()
        count = con.execute("SELECT COUNT(*) FROM players WHERE room_code=?", (code,)).fetchone()[0]
        if not existing and count >= 16:
            raise HTTPException(409, "Сервер заполнен (максимум 16 игроков)")
        con.execute("INSERT INTO players(id,room_code,name,updated) VALUES(?,?,?,?) "
                    "ON CONFLICT(id,room_code) DO UPDATE SET name=excluded.name,updated=excluded.updated",
                    (body.id, code, clean_name(body.name, "Игрок"), now))
        con.execute("UPDATE rooms SET last_active=? WHERE code=?", (now, code))
        return {"room": room_payload(con, code)}


@app.post("/api/rooms/{code}/state")
def update_state(code: str, body: PlayerState):
    code = code.upper()
    now = time.time()
    with db() as con:
        if not con.execute("SELECT 1 FROM rooms WHERE code=?", (code,)).fetchone():
            raise HTTPException(404, "Сервер больше не существует")
        con.execute("""INSERT INTO players(id,room_code,name,x,y,z,yaw,interior,updated)
            VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id,room_code) DO UPDATE SET
            name=excluded.name,x=excluded.x,y=excluded.y,z=excluded.z,yaw=excluded.yaw,
            interior=excluded.interior,updated=excluded.updated""",
            (body.id, code, clean_name(body.name, "Игрок"), body.x, body.y, body.z,
             body.yaw, int(body.interior), now))
        con.execute("UPDATE rooms SET last_active=? WHERE code=?", (now, code))
        con.execute("DELETE FROM players WHERE room_code=? AND updated<?", (code, now-20))
        return {"ok": True}


@app.get("/api/rooms/{code}/state")
def get_state(code: str, player_id: Optional[str] = Query(default=None, alias="id")):
    code = code.upper()
    now = time.time()
    with db() as con:
        if not con.execute("SELECT 1 FROM rooms WHERE code=?", (code,)).fetchone():
            raise HTTPException(404, "Сервер не найден")
        con.execute("DELETE FROM players WHERE room_code=? AND updated<?", (code, now-20))
        rows = con.execute("SELECT id,name,x,y,z,yaw,interior FROM players WHERE room_code=? AND id<>? AND updated>?",
                           (code, player_id or "", now-20)).fetchall()
        con.execute("UPDATE rooms SET last_active=? WHERE code=?", (now, code))
        return {"players": [dict(r) for r in rows]}


@app.get("/")
def index():
    return FileResponse(BASE_DIR / "index.html")


app.mount("/assets", StaticFiles(directory=BASE_DIR), name="assets")
