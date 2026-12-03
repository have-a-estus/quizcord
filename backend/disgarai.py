import json
import os
import sqlite3
import uuid
from datetime import datetime, timedelta
from typing import Dict, List, Optional
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, UploadFile, File, Form, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from passlib.context import CryptContext
import jwt


app = FastAPI()
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
USERS_DB = os.path.join(BASE_DIR, "quizcord_users.db")
CIRCLES_DB = os.path.join(BASE_DIR, "quizcord_circles.db")
MESSAGES_DB = os.path.join(BASE_DIR, "quizcord_messages.db")
STATIC_DIR = os.path.join(BASE_DIR, "static")
UPLOAD_DIR = os.path.join(STATIC_DIR, "uploads")
AVATAR_DIR = os.path.join(STATIC_DIR, "avatars")
DOWNLOAD_DIR = os.path.join(STATIC_DIR, "download")
os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(AVATAR_DIR, exist_ok=True)
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

SECRET_KEY = os.environ.get("LUMINA_SECRET_KEY")
if not SECRET_KEY:
    import warnings
    warnings.warn("LUMINA_SECRET_KEY não definida! Usando chave de desenvolvimento. DEFINA EM PRODUÇÃO!")
    SECRET_KEY = "quizcord-secret-key-mude-em-producao"
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_DAYS = 7

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def verify_password(plain, hashed):
    return pwd_context.verify(plain, hashed)


def get_password_hash(password):
    return pwd_context.hash(password)


def create_access_token(data: dict):
    to_encode = data.copy()
    expire = datetime.utcnow() + timedelta(days=ACCESS_TOKEN_EXPIRE_DAYS)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def decode_token(token: str) -> Optional[dict]:
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        return payload
    except:
        return None


def get_db(path: str):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def init_users_db():
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY,
        username TEXT UNIQUE NOT NULL,
        display_name TEXT,
        password_hash TEXT NOT NULL,
        avatar_color TEXT DEFAULT '#ff7b72',
        avatar_image TEXT DEFAULT '/static/cosmic_aero/alpacas/alpaca_gray.png',
        status TEXT DEFAULT 'online',
        bio TEXT DEFAULT '',
        last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS friendships (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        friend_id TEXT NOT NULL,
        status TEXT DEFAULT 'pending',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(user_id, friend_id)
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS direct_chats (
        id TEXT PRIMARY KEY,
        user1_id TEXT NOT NULL,
        user2_id TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(user1_id, user2_id)
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS friend_notes (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        friend_id TEXT NOT NULL,
        note TEXT DEFAULT '',
        UNIQUE(user_id, friend_id)
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS friend_nicknames (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        friend_id TEXT NOT NULL,
        nickname TEXT DEFAULT '',
        UNIQUE(user_id, friend_id)
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS blocks (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        blocked_id TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(user_id, blocked_id)
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS personas (
        id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, name TEXT NOT NULL,
        tag TEXT NOT NULL, avatar_image TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(owner_id, tag)
    )""")
    conn.commit()
    conn.close()


def migrate_users_db():
    """Adiciona colunas novas se não existirem"""
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("PRAGMA table_info(users)")
    cols = [col[1] for col in c.fetchall()]
    if 'avatar_image' not in cols:
        c.execute("ALTER TABLE users ADD COLUMN avatar_image TEXT DEFAULT '/static/cosmic_aero/alpacas/alpaca_gray.png'")
        conn.commit()
    if 'bio' not in cols:
        c.execute("ALTER TABLE users ADD COLUMN bio TEXT DEFAULT ''")
        conn.commit()
    conn.close()


def _require_circle_member(circle_id: str, user_id: str):
    """Verifica se o usuário é membro do círculo. Levanta 403 se não for."""
    conn = get_db(CIRCLES_DB)
    c = conn.cursor()
    c.execute("SELECT role FROM circle_members WHERE circle_id = ? AND user_id = ?", (circle_id, user_id))
    row = c.fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=403, detail="Acesso negado: voce nao e membro deste circulo")
    return row["role"]


def _require_dm_participant(chat_id: str, user_id: str):
    """Verifica se o usuário é participante da DM. Levanta 403 se não for."""
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("SELECT user1_id, user2_id FROM direct_chats WHERE id = ?", (chat_id,))
    row = c.fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Chat nao encontrado")
    if row["user1_id"] != user_id and row["user2_id"] != user_id:
        raise HTTPException(status_code=403, detail="Acesso negado: voce nao participa desta conversa")



def init_circles_db():
    conn = sqlite3.connect(CIRCLES_DB)
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS circles (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        owner_id TEXT NOT NULL,
        color TEXT DEFAULT '#a78bfa',
        icon_url TEXT,
        invite_code TEXT UNIQUE,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS circle_members (
        id TEXT PRIMARY KEY,
        circle_id TEXT NOT NULL,
        user_id TEXT NOT NULL,
        role TEXT DEFAULT 'member',
        joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(circle_id, user_id)
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS topics (
        id TEXT PRIMARY KEY,
        circle_id TEXT NOT NULL,
        name TEXT NOT NULL,
        type TEXT DEFAULT 'text',
        position INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    conn.commit()
    conn.close()


def init_messages_db():
    conn = get_db(MESSAGES_DB)
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        room_id TEXT NOT NULL,
        user_id TEXT,
        user_name TEXT NOT NULL,
        user_color TEXT,
        content TEXT NOT NULL,
        msg_type TEXT DEFAULT 'text',
        file_url TEXT,
        reply_to_id INTEGER,
        reply_to_user TEXT,
        reply_to_content TEXT,
        edited_at TIMESTAMP,
        timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute("PRAGMA table_info(messages)")
    message_columns = {row[1] for row in c.fetchall()}
    for column, definition in (("persona_id", "TEXT"), ("persona_name", "TEXT"), ("persona_tag", "TEXT"), ("persona_avatar", "TEXT")):
        if column not in message_columns:
            c.execute("ALTER TABLE messages ADD COLUMN " + column + " " + definition)
    c.execute("""CREATE TABLE IF NOT EXISTS reactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        message_id INTEGER NOT NULL,
        user_id TEXT NOT NULL,
        emoji TEXT NOT NULL,
        timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(message_id, user_id, emoji)
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS unread (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        room_id TEXT NOT NULL,
        count INTEGER DEFAULT 1,
        last_message_id INTEGER,
        UNIQUE(user_id, room_id)
    )""")
    conn.commit()
    conn.close()


init_users_db()
init_circles_db()
init_messages_db()
migrate_users_db()


def init_reports_db():
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS reports (
        id TEXT PRIMARY KEY,
        reporter_id TEXT NOT NULL,
        target_id TEXT,
        target_type TEXT DEFAULT 'message',
        room_id TEXT,
        message_id INTEGER,
        reason TEXT NOT NULL,
        details TEXT DEFAULT '',
        status TEXT DEFAULT 'open',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        resolved_at TIMESTAMP,
        resolved_by TEXT
    )""")
    conn.commit()
    conn.close()

init_reports_db()



def _get_history(room_id: str, limit: int = 50):
    conn = get_db(MESSAGES_DB)
    c = conn.cursor()
    c.execute("""SELECT id, room_id, user_id, user_name, user_color, content, msg_type, file_url,
        reply_to_id, reply_to_user, reply_to_content, edited_at, timestamp,
        persona_id, persona_name, persona_tag, persona_avatar
        FROM messages WHERE room_id = ? ORDER BY timestamp DESC LIMIT ?""", (room_id, limit))
    rows = c.fetchall()
    msgs = []
    msg_ids = []
    user_ids = set()
    for r in rows:
        d = dict(r)
        uid = d.pop("user_id")
        user_ids.add(uid)
        account_name = d.pop("user_name")
        account_color = d.pop("user_color")
        persona_id = d.pop("persona_id", None)
        persona_name = d.pop("persona_name", None)
        persona_tag = d.pop("persona_tag", None)
        persona_avatar = d.pop("persona_avatar", None)
        d["user"] = {"id": uid, "name": persona_name or account_name, "color": account_color}
        if persona_avatar:
            d["user"]["avatar_image"] = persona_avatar
        if persona_id:
            d["persona"] = {"id": persona_id, "tag": persona_tag, "name": persona_name, "avatar_image": persona_avatar}
        msg_ids.append(d["id"])
        msgs.append(d)
    # Buscar avatares dos usuários (banco separado)
    if user_ids:
        conn2 = get_db(USERS_DB)
        c2 = conn2.cursor()
        placeholders = ','.join('?' * len(user_ids))
        c2.execute(f"SELECT id, avatar_image FROM users WHERE id IN ({placeholders})", list(user_ids))
        avatar_map = {r["id"]: r["avatar_image"] for r in c2.fetchall()}
        conn2.close()
        for m in msgs:
            uid = m["user"]["id"]
            if uid and uid in avatar_map and not m["user"].get("avatar_image"):
                m["user"]["avatar_image"] = avatar_map[uid]
    # Buscar reações
    if msg_ids:
        placeholders = ','.join('?' * len(msg_ids))
        c.execute(f"SELECT message_id, user_id, emoji FROM reactions WHERE message_id IN ({placeholders})", msg_ids)
        reactions = {}
        for r in c.fetchall():
            mid = r["message_id"]
            if mid not in reactions:
                reactions[mid] = {}
            emoji = r["emoji"]
            if emoji not in reactions[mid]:
                reactions[mid][emoji] = {"count": 0, "users": []}
            reactions[mid][emoji]["count"] += 1
            reactions[mid][emoji]["users"].append(r["user_id"])
        for m in msgs:
            m["reactions"] = reactions.get(m["id"], {})
    conn.close()
    return list(reversed(msgs))


class RoomManager:
    def __init__(self):
        self.rooms = {}
        self.user_info = {}
        self.ws_by_user = {}
        self.voice_users = {}
        self.screen_sharers = {}

    def connect(self, room_id, ws, user):
        self.rooms.setdefault(room_id, []).append(ws)
        self.user_info[ws] = user
        self.ws_by_user.setdefault(user["id"], []).append(ws)

    def disconnect(self, room_id, ws):
        if room_id in self.rooms and ws in self.rooms[room_id]:
            self.rooms[room_id].remove(ws)
        user = self.user_info.pop(ws, {})
        uid = user.get("id")
        if uid and uid in self.ws_by_user:
            self.ws_by_user[uid] = [w for w in self.ws_by_user[uid] if w != ws]
            if not self.ws_by_user[uid]:
                del self.ws_by_user[uid]
        # Só remove de voice_users se o usuário não tem mais nenhum WS neste room
        if uid and room_id in self.voice_users and uid in self.voice_users.get(room_id, {}):
            still_connected = any(self.user_info.get(w, {}).get("id") == uid for w in self.rooms.get(room_id, []))
            if not still_connected:
                del self.voice_users[room_id][uid]
                if not self.voice_users[room_id]:
                    del self.voice_users[room_id]
        if room_id in self.rooms and not self.rooms[room_id]:
            del self.rooms[room_id]
        return user

    async def broadcast(self, room_id, msg, exclude=None):
        if room_id not in self.rooms:
            return
        text = json.dumps(msg)
        for conn in self.rooms[room_id][:]:
            if conn == exclude:
                continue
            try:
                await conn.send_text(text)
            except:
                pass

    async def send_to_user(self, user_id, msg):
        for ws in self.ws_by_user.get(user_id, []):
            try:
                await ws.send_text(json.dumps(msg))
            except:
                pass

    def leave_room(self, room_id, ws):
        if room_id in self.rooms and ws in self.rooms[room_id]:
            self.rooms[room_id].remove(ws)
            if not self.rooms[room_id]:
                del self.rooms[room_id]

    def get_users(self, room_id):
        if room_id not in self.rooms:
            return []
        return [self.user_info[ws] for ws in self.rooms[room_id] if ws in self.user_info]

    def get_voice_users(self, room_id):
        return list(self.voice_users.get(room_id, {}).values())


class NotifManager:
    def __init__(self):
        self.conns = {}

    def connect(self, user_id, ws):
        self.conns[user_id] = ws

    def disconnect(self, user_id):
        self.conns.pop(user_id, None)

    async def send(self, user_id, msg):
        ws = self.conns.get(user_id)
        if ws:
            try:
                await ws.send_text(json.dumps(msg))
            except:
                pass


manager = RoomManager()
notif_manager = NotifManager()


def get_token_from_request(request: Request) -> str:
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:]
    return ""


def require_user(request: Request):
    token = get_token_from_request(request)
    payload = decode_token(token)
    if not payload:
        raise HTTPException(status_code=401, detail="Token invalido")
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("SELECT id, username, display_name, avatar_color, avatar_image, bio, status FROM users WHERE id = ?", (payload["sub"],))
    row = c.fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Usuario nao encontrado")
    return dict(row)


def _persona_fields(data):
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Dados do personagem invalidos")
    name = str(data.get("name") or "").strip()
    tag = str(data.get("tag") or "").strip().lower().lstrip("@")
    avatar_image = str(data.get("avatar_image") or "").strip() or None
    if not name or len(name) > 40:
        raise HTTPException(status_code=400, detail="O nome deve ter entre 1 e 40 caracteres")
    if not tag or len(tag) > 24 or not all(ch.isalnum() or ch in "_-" for ch in tag):
        raise HTTPException(status_code=400, detail="Tag invalida")
    if avatar_image and not (avatar_image.startswith("https://") or avatar_image.startswith("/static/")):
        raise HTTPException(status_code=400, detail="Avatar deve ser URL HTTPS ou caminho /static/")
    return name, tag, avatar_image


@app.get("/api/personas")
def list_personas(request: Request):
    user = require_user(request)
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("SELECT id, name, tag, avatar_image FROM personas WHERE owner_id = ? ORDER BY name COLLATE NOCASE", (user["id"],))
    rows = [dict(row) for row in c.fetchall()]
    conn.close()
    return rows


@app.post("/api/personas")
async def create_persona(request: Request):
    user = require_user(request)
    data = await request.json()
    name, tag, avatar_image = _persona_fields(data)
    persona_id = uuid.uuid4().hex[:12]
    conn = get_db(USERS_DB)
    c = conn.cursor()
    try:
        c.execute("INSERT INTO personas (id, owner_id, name, tag, avatar_image) VALUES (?, ?, ?, ?, ?)",
                  (persona_id, user["id"], name, tag, avatar_image))
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(status_code=409, detail="Tag ja utilizada por voce")
    conn.close()
    return {"id": persona_id, "name": name, "tag": tag, "avatar_image": avatar_image}


@app.put("/api/personas/{persona_id}")
async def update_persona(persona_id: str, request: Request):
    user = require_user(request)
    data = await request.json()
    name, tag, avatar_image = _persona_fields(data)
    conn = get_db(USERS_DB)
    c = conn.cursor()
    try:
        c.execute("UPDATE personas SET name=?, tag=?, avatar_image=?, updated_at=CURRENT_TIMESTAMP WHERE id=? AND owner_id=?",
                  (name, tag, avatar_image, persona_id, user["id"]))
        if c.rowcount == 0:
            conn.close()
            raise HTTPException(status_code=404, detail="Personagem nao encontrado")
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(status_code=409, detail="Tag ja utilizada por voce")
    conn.close()
    return {"id": persona_id, "name": name, "tag": tag, "avatar_image": avatar_image}


@app.delete("/api/personas/{persona_id}")
def delete_persona(persona_id: str, request: Request):
    user = require_user(request)
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("DELETE FROM personas WHERE id=? AND owner_id=?", (persona_id, user["id"]))
    deleted = c.rowcount
    conn.commit()
    conn.close()
    if not deleted:
        raise HTTPException(status_code=404, detail="Personagem nao encontrado")
    return {"ok": True}


@app.get("/", response_class=FileResponse)
def home():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


@app.post("/api/status")
def update_status(request: Request, status: str = Form(...)):
    user = require_user(request)
    valid_statuses = ['online', 'busy', 'away', 'invisible']
    if status not in valid_statuses:
        raise HTTPException(status_code=400, detail="Status invalido")
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("UPDATE users SET status = ? WHERE id = ?", (status, user["id"]))
    conn.commit()
    conn.close()
    return {"status": status}


@app.post("/api/me/update")
def update_profile(request: Request, display_name: str = Form(None), avatar_color: str = Form(None), bio: str = Form(None)):
    user = require_user(request)
    conn = get_db(USERS_DB)
    c = conn.cursor()
    updates = []
    params = []
    if display_name is not None:
        updates.append("display_name = ?")
        params.append(display_name)
    if avatar_color is not None:
        updates.append("avatar_color = ?")
        params.append(avatar_color)
    if bio is not None:
        updates.append("bio = ?")
        params.append(bio)
    if updates:
        params.append(user["id"])
        c.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = ?", params)
        conn.commit()
    c.execute("SELECT id, username, display_name, avatar_color, avatar_image, bio, status FROM users WHERE id = ?", (user["id"],))
    row = dict(c.fetchone())
    conn.close()
    return row


@app.post("/api/me/avatar")
async def upload_avatar(request: Request, file: UploadFile = File(...)):
    user = require_user(request)
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in ['.png', '.jpg', '.jpeg', '.gif', '.webp']:
        raise HTTPException(status_code=400, detail="Formato invalido. Use PNG, JPG, GIF ou WEBP")
    fname = f"avatar_{user['id']}_{uuid.uuid4().hex[:8]}{ext}"
    path = os.path.join(AVATAR_DIR, fname)
    with open(path, "wb") as f:
        f.write(await file.read())
    avatar_url = f"/static/avatars/{fname}"
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("UPDATE users SET avatar_image = ? WHERE id = ?", (avatar_url, user["id"]))
    conn.commit()
    conn.close()
    return {"avatar_image": avatar_url}


@app.get("/api/users/{user_id}/mutuals")
def get_mutuals(user_id: str, request: Request):
    me_user = require_user(request)
    conn = get_db(USERS_DB)
    c = conn.cursor()
    # Meus amigos
    c.execute("""SELECT friend_id as fid FROM friendships WHERE user_id = ? AND status = 'accepted'
        UNION
        SELECT user_id as fid FROM friendships WHERE friend_id = ? AND status = 'accepted'""", (me_user["id"], me_user["id"]))
    my_friend_ids = {r["fid"] for r in c.fetchall()}
    # Amigos do target
    c.execute("""SELECT friend_id as fid FROM friendships WHERE user_id = ? AND status = 'accepted'
        UNION
        SELECT user_id as fid FROM friendships WHERE friend_id = ? AND status = 'accepted'""", (user_id, user_id))
    their_friend_ids = {r["fid"] for r in c.fetchall()}
    mutual_ids = list(my_friend_ids & their_friend_ids)
    mutual_friends = []
    if mutual_ids:
        placeholders = ','.join('?' * len(mutual_ids))
        c.execute(f"SELECT id, username, display_name, avatar_color, avatar_image FROM users WHERE id IN ({placeholders})", mutual_ids)
        mutual_friends = [dict(r) for r in c.fetchall()]
    # Círculos mútuos
    c.execute("""SELECT c.id, c.name, c.color, c.icon_url 
        FROM circle_members m1 
        JOIN circle_members m2 ON m1.circle_id = m2.circle_id
        JOIN circles c ON c.id = m1.circle_id
        WHERE m1.user_id = ? AND m2.user_id = ?""", (me_user["id"], user_id))
    mutual_circles = [dict(r) for r in c.fetchall()]
    # Nota e apelido
    c.execute("SELECT note FROM friend_notes WHERE user_id = ? AND friend_id = ?", (me_user["id"], user_id))
    note_row = c.fetchone()
    note = note_row["note"] if note_row else ""
    c.execute("SELECT nickname FROM friend_nicknames WHERE user_id = ? AND friend_id = ?", (me_user["id"], user_id))
    nick_row = c.fetchone()
    nickname = nick_row["nickname"] if nick_row else ""
    conn.close()
    return {"friends": mutual_friends, "circles": mutual_circles, "note": note, "nickname": nickname}


@app.post("/api/friends/{friend_id}/note")
def set_friend_note(friend_id: str, request: Request, note: str = Form("")):
    user = require_user(request)
    conn = get_db(USERS_DB)
    c = conn.cursor()
    try:
        c.execute("""INSERT INTO friend_notes (id, user_id, friend_id, note) VALUES (?, ?, ?, ?)""",
            (str(uuid.uuid4())[:8], user["id"], friend_id, note))
    except sqlite3.IntegrityError:
        c.execute("UPDATE friend_notes SET note = ? WHERE user_id = ? AND friend_id = ?", (note, user["id"], friend_id))
    conn.commit()
    conn.close()
    return {"ok": True}


@app.post("/api/friends/{friend_id}/nickname")
def set_friend_nickname(friend_id: str, request: Request, nickname: str = Form("")):
    user = require_user(request)
    conn = get_db(USERS_DB)
    c = conn.cursor()
    try:
        c.execute("""INSERT INTO friend_nicknames (id, user_id, friend_id, nickname) VALUES (?, ?, ?, ?)""",
            (str(uuid.uuid4())[:8], user["id"], friend_id, nickname))
    except sqlite3.IntegrityError:
        c.execute("UPDATE friend_nicknames SET nickname = ? WHERE user_id = ? AND friend_id = ?", (nickname, user["id"], friend_id))
    conn.commit()
    conn.close()
    return {"ok": True}


@app.post("/api/users/{user_id}/block")
def block_user(user_id: str, request: Request):
    user = require_user(request)
    if user_id == user["id"]:
        raise HTTPException(status_code=400, detail="Nao pode bloquear voce mesmo")
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("DELETE FROM friendships WHERE (user_id = ? AND friend_id = ?) OR (user_id = ? AND friend_id = ?)",
        (user["id"], user_id, user_id, user["id"]))
    try:
        c.execute("INSERT INTO blocks (id, user_id, blocked_id) VALUES (?, ?, ?)",
            (str(uuid.uuid4())[:8], user["id"], user_id))
    except sqlite3.IntegrityError:
        pass
    conn.commit()
    conn.close()
    return {"ok": True}


@app.post("/api/users/{user_id}/unblock")
def unblock_user(user_id: str, request: Request):
    user = require_user(request)
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("DELETE FROM blocks WHERE user_id = ? AND blocked_id = ?", (user["id"], user_id))
    conn.commit()
    conn.close()
    return {"ok": True}


@app.get("/api/blocks")
def list_blocks(request: Request):
    user = require_user(request)
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("""SELECT b.blocked_id as id, u.username, u.display_name, u.avatar_color, u.avatar_image 
        FROM blocks b JOIN users u ON u.id = b.blocked_id WHERE b.user_id = ?""", (user["id"],))
    rows = [dict(r) for r in c.fetchall()]
    conn.close()
    return rows


@app.get("/api/version")
def get_version():
    return {
        "version": "1.2.0-beta",
        "download_url": "https://luminachat.duckdns.org/static/download/LuminaChat.zip",
        "release_notes": "Settings panel, avatar upload, Cosmic Aero theme"
    }


@app.post("/api/register")
def register(username: str = Form(...), password: str = Form(...), display_name: str = Form(None), color: str = Form("#ff7b72")):
    ALPACA_POOL = [
        '/static/cosmic_aero/alpacas/alpaca_gray.png',
        '/static/cosmic_aero/alpacas/alpaca_pink.png',
        '/static/cosmic_aero/alpacas/alpaca_blue.png',
        '/static/cosmic_aero/alpacas/alpaca_green.png',
        '/static/cosmic_aero/alpacas/alpaca_purple.png',
        '/static/cosmic_aero/alpacas/alpaca_cyan.png',
        '/static/cosmic_aero/alpacas/alpaca_red.png',
        '/static/cosmic_aero/alpacas/alpaca_orange.png',
        '/static/cosmic_aero/alpacas/alpaca_yellow.png',
        '/static/cosmic_aero/alpacas/alpaca_emerald.png',
        '/static/cosmic_aero/alpacas/alpaca_violet.png',
        '/static/cosmic_aero/alpacas/alpaca_indigo.png',
        '/static/cosmic_aero/alpacas/alpaca_lime.png',
        '/static/cosmic_aero/alpacas/alpaca_magenta.png',
        '/static/cosmic_aero/alpacas/alpaca_rose.png',
        '/static/cosmic_aero/alpacas/alpaca_sky.png',
        '/static/cosmic_aero/alpacas/alpaca_teal.png',
        '/static/cosmic_aero/alpacas/alpaca_fuchsia.png',
        '/static/cosmic_aero/alpacas/alpaca_amber.png',
    ]
    import random
    alpaca_img = random.choice(ALPACA_POOL)

    uid = str(uuid.uuid4())[:8]
    conn = get_db(USERS_DB)
    c = conn.cursor()
    try:
        c.execute("INSERT INTO users (id, username, display_name, password_hash, avatar_color, avatar_image) VALUES (?, ?, ?, ?, ?, ?)",
            (uid, username.lower(), display_name or username, get_password_hash(password), color, alpaca_img))
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(status_code=400, detail="Username ja existe")
    conn.close()
    token = create_access_token({"sub": uid, "username": username.lower()})
    return {"token": token, "user": {"id": uid, "username": username, "display_name": display_name or username, "color": color, "avatar_image": alpaca_img}}


@app.post("/api/login")
def login(username: str = Form(...), password: str = Form(...)):
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("SELECT * FROM users WHERE username = ?", (username.lower(),))
    row = c.fetchone()
    conn.close()
    if not row or not verify_password(password, row["password_hash"]):
        raise HTTPException(status_code=401, detail="Usuario ou senha invalidos")
    user = dict(row)
    token = create_access_token({"sub": user["id"], "username": user["username"]})
    return {"token": token, "user": {"id": user["id"], "username": user["username"], "display_name": user["display_name"] or user["username"], "color": user["avatar_color"], "avatar_image": user.get("avatar_image", "/static/cosmic_aero/alpacas/alpaca_gray.png")}}


@app.get("/api/me")
def me(request: Request):
    return require_user(request)


@app.get("/api/users/search")
def search_users(request: Request, q: str = ""):
    require_user(request)
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("SELECT id, username, display_name, avatar_color, avatar_image FROM users WHERE username LIKE ? OR display_name LIKE ? LIMIT 20",
        (f"%{q}%", f"%{q}%"))
    rows = [dict(r) for r in c.fetchall()]
    conn.close()
    return rows


@app.get("/api/friends")
def list_friends(request: Request):
    user = require_user(request)
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("SELECT f.id, f.friend_id as fid, f.status, u.display_name, u.username, u.avatar_color, u.avatar_image, u.status as user_status FROM friendships f JOIN users u ON u.id = f.friend_id WHERE f.user_id = ? AND f.status = 'accepted'", (user["id"],))
    sent = [dict(r) for r in c.fetchall()]
    c.execute("SELECT f.id, f.user_id as fid, f.status, u.display_name, u.username, u.avatar_color, u.avatar_image, u.status as user_status FROM friendships f JOIN users u ON u.id = f.user_id WHERE f.friend_id = ? AND f.status = 'accepted'", (user["id"],))
    received = [dict(r) for r in c.fetchall()]
    c.execute("SELECT f.id, f.friend_id as fid, f.status, u.display_name, u.username, u.avatar_color, u.avatar_image, u.status as user_status FROM friendships f JOIN users u ON u.id = f.friend_id WHERE f.user_id = ? AND f.status = 'pending'", (user["id"],))
    pending_sent = [dict(r) for r in c.fetchall()]
    c.execute("SELECT f.id, f.user_id as fid, f.status, u.display_name, u.username, u.avatar_color, u.avatar_image, u.status as user_status FROM friendships f JOIN users u ON u.id = f.user_id WHERE f.friend_id = ? AND f.status = 'pending'", (user["id"],))
    pending_received = [dict(r) for r in c.fetchall()]
    conn.close()
    return {"friends": sent + received, "pending_sent": pending_sent, "pending_received": pending_received}


@app.post("/api/friends/request")
async def add_friend(request: Request, username: str = Form(...)):
    user = require_user(request)
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("SELECT id, username, display_name, avatar_color, avatar_image FROM users WHERE username = ?", (username.lower(),))
    target = c.fetchone()
    if not target:
        conn.close()
        raise HTTPException(status_code=404, detail="Usuario nao encontrado")
    tid = target["id"]
    if tid == user["id"]:
        conn.close()
        raise HTTPException(status_code=400, detail="Nao pode adicionar voce mesmo")
    c.execute("SELECT * FROM friendships WHERE user_id = ? AND friend_id = ?", (user["id"], tid))
    if c.fetchone():
        conn.close()
        raise HTTPException(status_code=400, detail="Solicitacao ja existe")
    c.execute("SELECT * FROM friendships WHERE user_id = ? AND friend_id = ?", (tid, user["id"]))
    if c.fetchone():
        conn.close()
        raise HTTPException(status_code=400, detail="Solicitacao ja existe")
    fid = str(uuid.uuid4())[:8]
    c.execute("INSERT INTO friendships (id, user_id, friend_id, status) VALUES (?, ?, ?, 'pending')", (fid, user["id"], tid))
    conn.commit()
    conn.close()
    await notif_manager.send(tid, {
        "type": "friend_request",
        "from": {"id": user["id"], "username": user["username"], "display_name": user.get("display_name") or user["username"], "avatar_color": user.get("avatar_color", "#ff7b72"), "avatar_image": user.get("avatar_image", "/static/cosmic_aero/alpacas/alpaca_gray.png")}
    })
    return {"ok": True}


@app.post("/api/friends/accept")
async def accept_friend(request: Request, friend_id: str = Form(...)):
    user = require_user(request)
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("UPDATE friendships SET status = 'accepted' WHERE user_id = ? AND friend_id = ? AND status = 'pending'", (friend_id, user["id"]))
    if c.rowcount == 0:
        conn.close()
        raise HTTPException(status_code=400, detail="Solicitacao nao encontrada")
    dm_id = str(uuid.uuid4())[:8]
    u1, u2 = sorted([user["id"], friend_id])
    c.execute("INSERT OR IGNORE INTO direct_chats (id, user1_id, user2_id) VALUES (?, ?, ?)", (dm_id, u1, u2))
    conn.commit()
    conn.close()
    await notif_manager.send(friend_id, {
        "type": "friend_accepted",
        "by": {"id": user["id"], "username": user["username"], "display_name": user.get("display_name") or user["username"], "avatar_color": user.get("avatar_color", "#ff7b72"), "avatar_image": user.get("avatar_image", "/static/cosmic_aero/alpacas/alpaca_gray.png")}
    })
    return {"ok": True}


@app.post("/api/friends/reject")
def reject_friend(request: Request, friend_id: str = Form(...)):
    user = require_user(request)
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("DELETE FROM friendships WHERE (user_id = ? AND friend_id = ?) OR (user_id = ? AND friend_id = ?)",
        (user["id"], friend_id, friend_id, user["id"]))
    conn.commit()
    conn.close()
    return {"ok": True}


@app.get("/api/circles")
def list_circles(request: Request):
    user = require_user(request)
    conn = get_db(CIRCLES_DB)
    c = conn.cursor()
    c.execute("SELECT c.* FROM circles c JOIN circle_members m ON m.circle_id = c.id WHERE m.user_id = ? ORDER BY c.created_at DESC", (user["id"],))
    circles = [dict(r) for r in c.fetchall()]
    conn.close()
    return circles


@app.post("/api/circles")
def create_circle(request: Request, name: str = Form(...), color: str = Form("#a78bfa")):
    user = require_user(request)
    cid = str(uuid.uuid4())[:8]
    invite = str(uuid.uuid4())[:12]
    conn = get_db(CIRCLES_DB)
    c = conn.cursor()
    c.execute("INSERT INTO circles (id, name, owner_id, color, invite_code) VALUES (?, ?, ?, ?, ?)", (cid, name, user["id"], color, invite))
    mid = str(uuid.uuid4())[:8]
    c.execute("INSERT INTO circle_members (id, circle_id, user_id, role) VALUES (?, ?, ?, 'owner')", (mid, cid, user["id"]))
    tid = str(uuid.uuid4())[:8]
    c.execute("INSERT INTO topics (id, circle_id, name, type, position) VALUES (?, ?, ?, 'text', 0)", (tid, cid, "geral"))
    conn.commit()
    conn.close()
    return {"id": cid, "name": name, "color": color, "invite_code": invite}


@app.post("/api/circles/join")
def join_circle(request: Request, code: str = Form(...)):
    user = require_user(request)
    conn = get_db(CIRCLES_DB)
    c = conn.cursor()
    c.execute("SELECT * FROM circles WHERE invite_code = ?", (code,))
    circle = c.fetchone()
    if not circle:
        conn.close()
        raise HTTPException(status_code=404, detail="Codigo invalido")
    c.execute("SELECT * FROM circle_members WHERE circle_id = ? AND user_id = ?", (circle["id"], user["id"]))
    if c.fetchone():
        conn.close()
        raise HTTPException(status_code=400, detail="Ja esta no circulo")
    mid = str(uuid.uuid4())[:8]
    c.execute("INSERT INTO circle_members (id, circle_id, user_id, role) VALUES (?, ?, ?, 'member')", (mid, circle["id"], user["id"]))
    conn.commit()
    conn.close()
    return {"id": circle["id"], "name": circle["name"]}


@app.get("/api/circles/by-invite/{code}")
def get_circle_by_invite(code: str):
    conn = get_db(CIRCLES_DB)
    c = conn.cursor()
    c.execute("SELECT id, name, color, icon_url, invite_code FROM circles WHERE invite_code = ?", (code,))
    circle = c.fetchone()
    conn.close()
    if not circle:
        raise HTTPException(status_code=404, detail="Codigo invalido")
    return dict(circle)


@app.get("/api/circles/{circle_id}")
def get_circle(circle_id: str, request: Request):
    user = require_user(request)
    conn = get_db(CIRCLES_DB)
    c = conn.cursor()
    c.execute("SELECT * FROM circles WHERE id = ?", (circle_id,))
    circle = c.fetchone()
    if not circle:
        conn.close()
        raise HTTPException(status_code=404, detail="Circulo nao encontrado")
    c.execute("SELECT * FROM circle_members WHERE circle_id = ? AND user_id = ?", (circle_id, user["id"]))
    if not c.fetchone():
        conn.close()
        raise HTTPException(status_code=403, detail="Nao e membro")
    c.execute("SELECT user_id, role FROM circle_members WHERE circle_id = ?", (circle_id,))
    member_rows = c.fetchall()
    c.execute("SELECT * FROM topics WHERE circle_id = ? ORDER BY position", (circle_id,))
    topics = [dict(r) for r in c.fetchall()]
    conn.close()
    user_ids = [m["user_id"] for m in member_rows]
    members = []
    if user_ids:
        conn2 = get_db(USERS_DB)
        c2 = conn2.cursor()
        placeholders = ','.join('?' * len(user_ids))
        c2.execute(f"SELECT id, username, display_name, avatar_color, avatar_image FROM users WHERE id IN ({placeholders})", user_ids)
        user_map = {u["id"]: dict(u) for u in c2.fetchall()}
        conn2.close()
        for m in member_rows:
            u = user_map.get(m["user_id"], {})
            members.append({
                "id": m["user_id"],
                "username": u.get("username", ""),
                "display_name": u.get("display_name", ""),
                "avatar_color": u.get("avatar_color", "#888"),
                "avatar_image": u.get("avatar_image", "/static/cosmic_aero/alpacas/alpaca_gray.png"),
                "role": m["role"]
            })
    return {"circle": dict(circle), "members": members, "topics": topics}


@app.post("/api/circles/{circle_id}/topics")
def create_topic(circle_id: str, request: Request, name: str = Form(...), type: str = Form("text")):
    user = require_user(request)
    conn = get_db(CIRCLES_DB)
    c = conn.cursor()
    c.execute("SELECT role FROM circle_members WHERE circle_id = ? AND user_id = ?", (circle_id, user["id"]))
    row = c.fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=403, detail="Acesso negado: voce nao e membro deste circulo")
    if row["role"] not in ("owner", "mod"):
        conn.close()
        raise HTTPException(status_code=403, detail="Sem permissao")
    tid = str(uuid.uuid4())[:8]
    c.execute("SELECT MAX(position) as mp FROM topics WHERE circle_id = ?", (circle_id,))
    pos = (c.fetchone()["mp"] or 0) + 1
    c.execute("INSERT INTO topics (id, circle_id, name, type, position) VALUES (?, ?, ?, ?, ?)", (tid, circle_id, name, type, pos))
    conn.commit()
    conn.close()
    return {"id": tid, "name": name, "type": type}


@app.get("/api/dm-chats")
def list_dm_chats(request: Request):
    user = require_user(request)
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("""SELECT d.id, d.user1_id, d.user2_id,
        CASE WHEN d.user1_id = ? THEN d.user2_id ELSE d.user1_id END as peer_id,
        u.display_name, u.username, u.avatar_color, u.avatar_image
        FROM direct_chats d
        JOIN users u ON u.id = CASE WHEN d.user1_id = ? THEN d.user2_id ELSE d.user1_id END
        WHERE d.user1_id = ? OR d.user2_id = ?""", (user["id"], user["id"], user["id"], user["id"]))
    chats = [dict(r) for r in c.fetchall()]
    conn.close()
    conn2 = get_db(MESSAGES_DB)
    c2 = conn2.cursor()
    for ch in chats:
        c2.execute("SELECT count FROM unread WHERE user_id = ? AND room_id = ?", (user["id"], "dm:" + ch["id"]))
        row = c2.fetchone()
        ch["unread"] = row["count"] if row else 0
    conn2.close()
    return chats


@app.get("/api/dm-chats/{chat_id}/history")
def dm_history(chat_id: str, request: Request, limit: int = 50):
    user = require_user(request)
    _require_dm_participant(chat_id, user["id"])
    conn = get_db(MESSAGES_DB)
    c = conn.cursor()
    c.execute("DELETE FROM unread WHERE user_id = ? AND room_id = ?", (user["id"], "dm:" + chat_id))
    conn.commit()
    conn.close()
    return _get_history(f"dm:{chat_id}", limit)


@app.get("/api/topics/{topic_id}/history")
def topic_history(topic_id: str, request: Request, limit: int = 50):
    user = require_user(request)
    # Verificar se o usuário é membro do círculo ao qual o tópico pertence
    conn = get_db(CIRCLES_DB)
    c = conn.cursor()
    c.execute("SELECT circle_id FROM topics WHERE id = ?", (topic_id,))
    topic_row = c.fetchone()
    conn.close()
    if not topic_row:
        raise HTTPException(status_code=404, detail="Topico nao encontrado")
    _require_circle_member(topic_row["circle_id"], user["id"])
    conn = get_db(MESSAGES_DB)
    c = conn.cursor()
    c.execute("DELETE FROM unread WHERE user_id = ? AND room_id = ?", (user["id"], "topic:" + topic_id))
    conn.commit()
    conn.close()
    return _get_history(f"topic:{topic_id}", limit)


@app.get("/api/unread")
def get_unread(request: Request):
    user = require_user(request)
    conn = get_db(MESSAGES_DB)
    c = conn.cursor()
    c.execute("SELECT room_id, count FROM unread WHERE user_id = ?", (user["id"],))
    rows = {r["room_id"]: r["count"] for r in c.fetchall()}
    conn.close()
    return rows


@app.post("/api/messages/{msg_id}/react")
def react_to_message(msg_id: int, request: Request, emoji: str = Form(...)):
    user = require_user(request)
    conn = get_db(MESSAGES_DB)
    c = conn.cursor()
    try:
        c.execute("INSERT INTO reactions (message_id, user_id, emoji) VALUES (?, ?, ?)", (msg_id, user["id"], emoji))
        conn.commit()
    except sqlite3.IntegrityError:
        c.execute("DELETE FROM reactions WHERE message_id = ? AND user_id = ? AND emoji = ?", (msg_id, user["id"], emoji))
        conn.commit()
    # Retornar reações atualizadas
    c.execute("SELECT user_id, emoji FROM reactions WHERE message_id = ?", (msg_id,))
    reactions = {}
    for r in c.fetchall():
        emoji = r["emoji"]
        if emoji not in reactions:
            reactions[emoji] = {"count": 0, "users": []}
        reactions[emoji]["count"] += 1
        reactions[emoji]["users"].append(r["user_id"])
    conn.close()
    return {"reactions": reactions}


@app.patch("/api/messages/{msg_id}")
def edit_message(msg_id: int, request: Request, content: str = Form(...)):
    user = require_user(request)
    conn = get_db(MESSAGES_DB)
    c = conn.cursor()
    c.execute("SELECT user_id FROM messages WHERE id = ?", (msg_id,))
    row = c.fetchone()
    if not row or row["user_id"] != user["id"]:
        conn.close()
        raise HTTPException(status_code=403, detail="Sem permissao")
    c.execute("UPDATE messages SET content = ?, edited_at = CURRENT_TIMESTAMP WHERE id = ?", (content, msg_id))
    conn.commit()
    c.execute("SELECT id, room_id, user_id, user_name, user_color, content, msg_type, file_url, reply_to_id, reply_to_user, reply_to_content, edited_at, timestamp FROM messages WHERE id = ?", (msg_id,))
    msg = dict(c.fetchone())
    msg["user"] = {"name": msg.pop("user_name"), "color": msg.pop("user_color")}
    conn.close()
    return msg


@app.delete("/api/messages/{msg_id}")
def delete_message(msg_id: int, request: Request):
    user = require_user(request)
    conn = get_db(MESSAGES_DB)
    c = conn.cursor()
    c.execute("SELECT user_id FROM messages WHERE id = ?", (msg_id,))
    row = c.fetchone()
    if not row or row["user_id"] != user["id"]:
        conn.close()
        raise HTTPException(status_code=403, detail="Sem permissao")
    c.execute("DELETE FROM messages WHERE id = ?", (msg_id,))
    c.execute("DELETE FROM reactions WHERE message_id = ?", (msg_id,))
    conn.commit()
    conn.close()
    return {"ok": True}


@app.get("/api/users/{user_id}/profile")
def get_user_profile(user_id: str, request: Request):
    require_user(request)
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("SELECT id, username, display_name, avatar_color, avatar_image, bio, status FROM users WHERE id = ?", (user_id,))
    row = c.fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Usuario nao encontrado")
    return dict(row)


@app.post("/api/upload")
async def upload(request: Request, file: UploadFile = File(...)):
    user = require_user(request)
    # Validar tipo de arquivo
    allowed_exts = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.mp4', '.webm', '.mov', '.mp3', '.ogg', '.wav', '.pdf', '.txt', '.zip'}
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in allowed_exts:
        raise HTTPException(status_code=400, detail=f"Tipo de arquivo nao permitido. Extensoes aceitas: {', '.join(allowed_exts)}")
    # Limite de tamanho: 25MB
    content = await file.read()
    if len(content) > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Arquivo muito grande. Limite: 25MB")
    # Nome seguro
    fname = f"{uuid.uuid4().hex}{ext}"
    path = os.path.join(UPLOAD_DIR, fname)
    with open(path, "wb") as f:
        f.write(content)
    return {"url": f"/static/uploads/{fname}"}




@app.post("/api/reports")
def create_report(request: Request, target_id: str = Form(None), target_type: str = Form("message"),
                  room_id: str = Form(None), message_id: int = Form(None),
                  reason: str = Form(...), details: str = Form("")):
    user = require_user(request)
    valid_reasons = ['spam', 'harassment', 'nsfw', 'hate', 'doxxing', 'other']
    if reason not in valid_reasons:
        raise HTTPException(status_code=400, detail="Motivo invalido")
    if not room_id:
        raise HTTPException(status_code=400, detail="room_id obrigatorio")
    rid = str(uuid.uuid4())[:8]
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("""INSERT INTO reports (id, reporter_id, target_id, target_type, room_id, message_id, reason, details)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (rid, user["id"], target_id, target_type, room_id, message_id, reason, details))
    conn.commit()
    conn.close()
    return {"ok": True, "id": rid}


@app.get("/api/reports")
def list_reports(request: Request, status: str = "open"):
    user = require_user(request)
    # Por enquanto, qualquer usuário pode ver as próprias denúncias
    # Em produção, isso deve ser restrito a mods/admins
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("""SELECT r.*, u.username as reporter_name, tu.username as target_name
        FROM reports r
        LEFT JOIN users u ON u.id = r.reporter_id
        LEFT JOIN users tu ON tu.id = r.target_id
        WHERE r.reporter_id = ? AND r.status = ?
        ORDER BY r.created_at DESC""", (user["id"], status))
    rows = [dict(r) for r in c.fetchall()]
    conn.close()
    return rows


@app.post("/api/reports/{report_id}/resolve")
def resolve_report(report_id: str, request: Request):
    user = require_user(request)
    # Verificar se o usuário é moderador/admin (owner ou mod de algum círculo)
    conn = get_db(CIRCLES_DB)
    c = conn.cursor()
    c.execute("SELECT role FROM circle_members WHERE user_id = ? AND role IN ('owner', 'mod') LIMIT 1", (user["id"],))
    mod_row = c.fetchone()
    conn.close()
    if not mod_row:
        raise HTTPException(status_code=403, detail="Acesso negado: apenas moderadores podem resolver denuncias")
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("UPDATE reports SET status = 'resolved', resolved_at = CURRENT_TIMESTAMP, resolved_by = ? WHERE id = ?",
        (user["id"], report_id))
    conn.commit()
    conn.close()
    return {"ok": True}


@app.websocket("/ws/notifications")
async def notif_ws(ws: WebSocket):
    await ws.accept()
    raw = await ws.receive_text()
    try:
        data = json.loads(raw)
    except:
        await ws.close(); return
    token = data.get("token")
    if not token:
        await ws.close(); return
    payload = decode_token(token)
    if not payload:
        await ws.close(); return
    user_id = payload["sub"]
    conn = get_db(USERS_DB)
    c = conn.cursor()
    c.execute("UPDATE users SET status = 'online', last_seen = CURRENT_TIMESTAMP WHERE id = ?", (user_id,))
    conn.commit()
    conn.close()
    notif_manager.connect(user_id, ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        notif_manager.disconnect(user_id)
        # NÃO seta offline aqui — o status persiste entre reinicios do servidor
        # O usuário pode estar com status 'busy' ou 'away' e não queremos perder isso
        conn = get_db(USERS_DB)
        c = conn.cursor()
        c.execute("UPDATE users SET last_seen = CURRENT_TIMESTAMP WHERE id = ?", (user_id,))
        conn.commit()
        conn.close()


@app.websocket("/ws/{room_id}")
async def ws_endpoint(room_id: str, ws: WebSocket):
    await ws.accept()
    raw = await ws.receive_text()
    try:
        data = json.loads(raw)
    except:
        await ws.close(); return

    user = None
    token = data.get("token")
    if token:
        payload = decode_token(token)
        if payload:
            conn = get_db(USERS_DB)
            c = conn.cursor()
            c.execute("SELECT id, username, display_name, avatar_color, avatar_image FROM users WHERE id = ?", (payload["sub"],))
            row = c.fetchone()
            conn.close()
            if row:
                user = {"id": row["id"], "name": row["display_name"] or row["username"], "color": row["avatar_color"], "avatar_image": row["avatar_image"] or "/static/cosmic_aero/alpacas/alpaca_gray.png", "is_guest": False}

    if not user:
        await ws.close()
        return

    # Validar permissão para o room_id
    if room_id.startswith("topic:"):
        topic_id = room_id.split(":", 1)[1]
        conn = get_db(CIRCLES_DB)
        c = conn.cursor()
        c.execute("SELECT circle_id FROM topics WHERE id = ?", (topic_id,))
        topic_row = c.fetchone()
        conn.close()
        if not topic_row:
            await ws.close()
            return
        try:
            _require_circle_member(topic_row["circle_id"], user["id"])
        except HTTPException:
            await ws.close()
            return
    elif room_id.startswith("dm:"):
        chat_id = room_id.split(":", 1)[1]
        try:
            _require_dm_participant(chat_id, user["id"])
        except HTTPException:
            await ws.close()
            return

    manager.connect(room_id, ws, user)

    await ws.send_text(json.dumps({"type": "handshake", "user_id": user["id"], "user": user}))
    await manager.broadcast(room_id, {"type": "user_joined", "user": user, "users": manager.get_users(room_id)}, exclude=ws)
    await ws.send_text(json.dumps({"type": "history", "messages": _get_history(room_id, 50)}))
    await ws.send_text(json.dumps({"type": "users", "users": manager.get_users(room_id)}))
    # Sync: envia estado atual da call de voz para quem acabou de conectar
    voice_users_list = manager.get_voice_users(room_id)
    if voice_users_list:
        payload = {"type": "voice_users", "voice_users": voice_users_list}
        if room_id in manager.screen_sharers:
            payload["screen_sharer"] = manager.screen_sharers[room_id]
        await ws.send_text(json.dumps(payload))

    try:
        while True:
            raw = await ws.receive_text()
            data = json.loads(raw)
            mtype = data.get("type", "message")

            if mtype == "typing":
                await manager.broadcast(room_id, {"type": "typing", "user": user}, exclude=ws)
                continue

            if mtype == "voice_join":
                manager.voice_users.setdefault(room_id, {})[user["id"]] = user
                payload = {"type": "voice_user_joined", "user": user, "voice_users": manager.get_voice_users(room_id)}
                if room_id in manager.screen_sharers:
                    payload["screen_sharer"] = manager.screen_sharers[room_id]
                await manager.broadcast(room_id, payload)
                continue

            if mtype == "voice_leave":
                if room_id in manager.voice_users and user["id"] in manager.voice_users[room_id]:
                    del manager.voice_users[room_id][user["id"]]
                    if not manager.voice_users[room_id]:
                        del manager.voice_users[room_id]
                await manager.broadcast(room_id, {"type": "voice_user_left", "user": user, "voice_users": manager.get_voice_users(room_id)})
                continue

            if mtype == "voice_offer":
                target = data.get("target")
                # Só permite signaling para usuários no mesmo room
                room_users_ids = {u["id"] for u in manager.get_users(room_id)}
                if target and target in room_users_ids and target != user["id"]:
                    await manager.send_to_user(target, {"type": "voice_offer", "from": user["id"], "offer": data["offer"]})
                continue

            if mtype == "voice_answer":
                target = data.get("target")
                room_users_ids = {u["id"] for u in manager.get_users(room_id)}
                if target and target in room_users_ids and target != user["id"]:
                    await manager.send_to_user(target, {"type": "voice_answer", "from": user["id"], "answer": data["answer"]})
                continue

            if mtype == "voice_ice":
                target = data.get("target")
                room_users_ids = {u["id"] for u in manager.get_users(room_id)}
                if target and target in room_users_ids and target != user["id"]:
                    await manager.send_to_user(target, {"type": "voice_ice", "from": user["id"], "candidate": data["candidate"]})
                continue

            if mtype == "screen_share_started":
                # Apenas um screen share por room
                existing = manager.screen_sharers.get(room_id)
                if existing and existing != user["id"]:
                    await ws.send_text(json.dumps({"type": "screen_share_rejected", "reason": "another_user_sharing"}))
                else:
                    manager.screen_sharers[room_id] = user["id"]
                    await manager.broadcast(room_id, {"type": "screen_share_started", "user_id": user["id"], "user": user})
                continue

            if mtype == "screen_share_stopped":
                if room_id in manager.screen_sharers and manager.screen_sharers[room_id] == user["id"]:
                    del manager.screen_sharers[room_id]
                await manager.broadcast(room_id, {"type": "screen_share_stopped", "user_id": user["id"]})
                continue

            if mtype == "ping":
                try:
                    await ws.send_text(json.dumps({"type": "pong"}))
                except:
                    pass
                continue

            if mtype == "subscribe":
                new_room = data.get("room")
                if new_room and new_room != room_id:
                    # Validar permissão para o novo room
                    if new_room.startswith("topic:"):
                        new_topic_id = new_room.split(":", 1)[1]
                        conn = get_db(CIRCLES_DB)
                        c = conn.cursor()
                        c.execute("SELECT circle_id FROM topics WHERE id = ?", (new_topic_id,))
                        new_topic_row = c.fetchone()
                        conn.close()
                        if not new_topic_row:
                            continue
                        try:
                            _require_circle_member(new_topic_row["circle_id"], user["id"])
                        except HTTPException:
                            continue
                    elif new_room.startswith("dm:"):
                        new_chat_id = new_room.split(":", 1)[1]
                        try:
                            _require_dm_participant(new_chat_id, user["id"])
                        except HTTPException:
                            continue
                    manager.leave_room(room_id, ws)
                    room_id = new_room
                    manager.connect(room_id, ws, user)
                    await ws.send_text(json.dumps({"type": "history", "messages": _get_history(room_id, 50)}))
                    await ws.send_text(json.dumps({"type": "users", "users": manager.get_users(room_id)}))
                    await manager.broadcast(room_id, {"type": "user_joined", "user": user, "users": manager.get_users(room_id)}, exclude=ws)
                    # Sync: envia estado atual da call de voz no novo room
                    voice_users_list = manager.get_voice_users(room_id)
                    if voice_users_list:
                        payload = {"type": "voice_users", "voice_users": voice_users_list}
                        if room_id in manager.screen_sharers:
                            payload["screen_sharer"] = manager.screen_sharers[room_id]
                        await ws.send_text(json.dumps(payload))
                continue

            if mtype == "edit_message":
                msg_id = data.get("msg_id")
                new_content = data.get("content", "")
                conn = get_db(MESSAGES_DB)
                c = conn.cursor()
                c.execute("SELECT user_id FROM messages WHERE id = ?", (msg_id,))
                row = c.fetchone()
                if row and row["user_id"] == user["id"]:
                    c.execute("UPDATE messages SET content = ?, edited_at = CURRENT_TIMESTAMP WHERE id = ?", (new_content, msg_id))
                    conn.commit()
                    await manager.broadcast(room_id, {"type": "message_edited", "msg_id": msg_id, "content": new_content})
                conn.close()
                continue

            if mtype == "delete_message":
                msg_id = data.get("msg_id")
                conn = get_db(MESSAGES_DB)
                c = conn.cursor()
                c.execute("SELECT user_id FROM messages WHERE id = ?", (msg_id,))
                row = c.fetchone()
                if row and row["user_id"] == user["id"]:
                    c.execute("DELETE FROM messages WHERE id = ?", (msg_id,))
                    c.execute("DELETE FROM reactions WHERE message_id = ?", (msg_id,))
                    conn.commit()
                    await manager.broadcast(room_id, {"type": "message_deleted", "msg_id": msg_id})
                conn.close()
                continue

            if mtype == "reaction":
                msg_id = data.get("msg_id")
                emoji = data.get("emoji")
                conn = get_db(MESSAGES_DB)
                c = conn.cursor()
                try:
                    c.execute("INSERT INTO reactions (message_id, user_id, emoji) VALUES (?, ?, ?)", (msg_id, user["id"], emoji))
                    conn.commit()
                    added = True
                except sqlite3.IntegrityError:
                    c.execute("DELETE FROM reactions WHERE message_id = ? AND user_id = ? AND emoji = ?", (msg_id, user["id"], emoji))
                    conn.commit()
                    added = False
                c.execute("SELECT user_id, emoji FROM reactions WHERE message_id = ?", (msg_id,))
                reactions = {}
                for r in c.fetchall():
                    e = r["emoji"]
                    if e not in reactions:
                        reactions[e] = {"count": 0, "users": []}
                    reactions[e]["count"] += 1
                    reactions[e]["users"].append(r["user_id"])
                conn.close()
                await manager.broadcast(room_id, {"type": "reaction_update", "msg_id": msg_id, "reactions": reactions})
                continue

            content = data.get("content", "")
            file_url = data.get("file_url")
            if (not content or not content.strip()) and not file_url:
                continue
            db_type = "image" if file_url else "text"

            persona_id = data.get("persona_id") or None
            persona = None
            if persona_id:
                if not isinstance(persona_id, str):
                    await ws.send_text(json.dumps({"type": "error", "message": "Personagem invalido"}))
                    continue
                persona_conn = get_db(USERS_DB)
                persona_cursor = persona_conn.cursor()
                persona_cursor.execute("SELECT id, name, tag, avatar_image FROM personas WHERE id = ? AND owner_id = ?",
                                       (persona_id, user["id"]))
                persona_row = persona_cursor.fetchone()
                persona_conn.close()
                if not persona_row:
                    await ws.send_text(json.dumps({"type": "error", "message": "Personagem nao pertence a sua conta"}))
                    continue
                persona = dict(persona_row)

            display_user = dict(user)
            if persona:
                display_user.update({"name": persona["name"], "avatar_image": persona["avatar_image"] or user.get("avatar_image"),
                                     "persona_id": persona["id"], "persona_tag": persona["tag"], "is_persona": True})

            conn = get_db(MESSAGES_DB)
            c = conn.cursor()
            reply_to_id = data.get("reply_to_id")
            reply_to_user = data.get("reply_to_user")
            reply_to_content = data.get("reply_to_content")
            c.execute("""INSERT INTO messages (
                room_id, user_id, user_name, user_color, content, msg_type, file_url,
                reply_to_id, reply_to_user, reply_to_content, persona_id, persona_name, persona_tag, persona_avatar
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (room_id, user["id"] if not user.get("is_guest") else None, user["name"], user["color"],
                 content, db_type, file_url, reply_to_id, reply_to_user, reply_to_content,
                 persona["id"] if persona else None, persona["name"] if persona else None,
                 persona["tag"] if persona else None, persona["avatar_image"] if persona else None))
            msg_id = c.lastrowid
            conn.commit()
            conn.close()

            room_users = manager.get_users(room_id)
            conn = get_db(MESSAGES_DB)
            c = conn.cursor()
            for u in room_users:
                if u["id"] != user["id"]:
                    c.execute("INSERT INTO unread (user_id, room_id, count, last_message_id) VALUES (?, ?, 1, ?) ON CONFLICT(user_id, room_id) DO UPDATE SET count = count + 1, last_message_id = excluded.last_message_id",
                        (u["id"], room_id, msg_id))
            conn.commit()
            conn.close()

            msg_broadcast = {"type": "message", "id": msg_id, "user": display_user, "content": content,
                "file_url": file_url, "msg_type": db_type,
                "reply_to_id": reply_to_id, "reply_to_user": reply_to_user, "reply_to_content": reply_to_content,
                "persona": ({"id": persona["id"], "name": persona["name"], "tag": persona["tag"],
                             "avatar_image": persona["avatar_image"]} if persona else None),
                "timestamp": datetime.utcnow().isoformat() + "Z"}
            await manager.broadcast(room_id, msg_broadcast)

    except WebSocketDisconnect:
        pass
    finally:
        user_left = manager.disconnect(room_id, ws)
        await manager.broadcast(room_id, {"type": "user_left", "user": user_left, "users": manager.get_users(room_id)})
        if room_id in manager.voice_users and user_left.get("id") in manager.voice_users.get(room_id, {}):
            del manager.voice_users[room_id][user_left["id"]]
            if not manager.voice_users[room_id]:
                del manager.voice_users[room_id]
            await manager.broadcast(room_id, {"type": "voice_user_left", "user": user_left, "voice_users": manager.get_voice_users(room_id)})
        # Se o usuário que saiu estava compartilhando tela, limpa
        if room_id in manager.screen_sharers and manager.screen_sharers.get(room_id) == user_left.get("id"):
            del manager.screen_sharers[room_id]
            await manager.broadcast(room_id, {"type": "screen_share_stopped", "user_id": user_left.get("id")})
