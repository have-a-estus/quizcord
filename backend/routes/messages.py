"""
Rotas de mensagens (REST): histórico de DMs e tópicos, não lidas,
reações, edição, exclusão e upload de arquivos.

Extraídas do disgarai.py com endpoints, parâmetros, permissões, formatos
JSON e códigos HTTP idênticos aos originais, agora no PostgreSQL via
database/connection.py.

Ajustes desta versão:
- delete_message: reações e mensagem apagadas na MESMA transação
  (rollback automático se qualquer etapa falhar);
- react_to_message: valida acesso à sala da mensagem (participante da
  DM ou membro do círculo do tópico) antes de adicionar/remover reação;
- `c.lastrowid` nao existe no psycopg2; usamos `RETURNING id` onde
  necessário;
- toggle de reacao: `ON CONFLICT (message_id, user_id, emoji) DO NOTHING`
  (mesma UNIQUE do schema migrado);
- `_get_history` faz JOIN com `users` no mesmo banco;
- verificadores `_require_dm_participant` / `_require_circle_member`
  replicados aqui temporariamente; serao extraidos para um modulo
  compartilhado na etapa dos circulos.

O WebSocket de mensagens (/ws/{room_id}) NAO esta neste arquivo —
fica para a etapa dos WebSockets.
"""

import os
import uuid

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile

from backend.auth.dependencies import require_user
from backend.config import UPLOAD_DIR
from backend.database.connection import execute, fetchall, fetchone, get_pg

router = APIRouter()


# ---------------------------------------------------------------------------
# Verificadores de permissão (replicados do monólito)
# ---------------------------------------------------------------------------

def _require_circle_member(circle_id: str, user_id: str):
    """Verifica se o usuário é membro do círculo. Levanta 403 se não for."""
    row = fetchone(
        "SELECT role FROM circle_members WHERE circle_id = %s AND user_id = %s",
        (circle_id, user_id),
    )
    if not row:
        raise HTTPException(status_code=403, detail="Acesso negado: voce nao e membro deste circulo")
    return row["role"]


def _require_dm_participant(chat_id: str, user_id: str):
    """Verifica se o usuário é participante da DM. Levanta 403 se não for."""
    row = fetchone(
        "SELECT user1_id, user2_id FROM direct_chats WHERE id = %s",
        (chat_id,),
    )
    if not row:
        raise HTTPException(status_code=404, detail="Chat nao encontrado")
    if row["user1_id"] != user_id and row["user2_id"] != user_id:
        raise HTTPException(status_code=403, detail="Acesso negado: voce nao participa desta conversa")


def _require_room_access(room_id: str, user_id: str):
    """Garante que o usuário tem acesso à sala (dm:<chat_id> ou topic:<topic_id>).
    Levanta 404 se a sala não existe e 403 se o usuário não tem acesso."""
    if room_id.startswith("dm:"):
        _require_dm_participant(room_id.split(":", 1)[1], user_id)
    elif room_id.startswith("topic:"):
        topic_id = room_id.split(":", 1)[1]
        topic_row = fetchone("SELECT circle_id FROM topics WHERE id = %s", (topic_id,))
        if not topic_row:
            raise HTTPException(status_code=404, detail="Topico nao encontrado")
        _require_circle_member(topic_row["circle_id"], user_id)
    else:
        raise HTTPException(status_code=404, detail="Sala nao encontrada")


# ---------------------------------------------------------------------------
# Histórico (mesmo shape JSON do monólito)
# ---------------------------------------------------------------------------

def _get_history(room_id: str, limit: int = 50):
    messages = fetchall(
        """SELECT id, room_id, user_id, user_name, user_color, content, msg_type, file_url,
                  reply_to_id, reply_to_user, reply_to_content, edited_at, timestamp
           FROM messages WHERE room_id = %s ORDER BY timestamp DESC LIMIT %s""",
        (room_id, limit),
    )
    msgs = []
    msg_ids = []
    user_ids = set()
    for r in messages:
        d = dict(r)
        uid = d.pop("user_id")
        user_ids.add(uid)
        d["user"] = {"id": uid, "name": d.pop("user_name"), "color": d.pop("user_color")}
        msg_ids.append(d["id"])
        msgs.append(d)

    # Avatares dos usuários (mesma tabela `users`, agora no PostgreSQL)
    if user_ids:
        placeholders = ", ".join(["%s"] * len(user_ids))
        avatar_rows = fetchall(
            f"SELECT id, avatar_image FROM users WHERE id IN ({placeholders})",
            tuple(user_ids),
        )
        avatar_map = {r["id"]: r["avatar_image"] for r in avatar_rows}
        for m in msgs:
            uid = m["user"]["id"]
            if uid and uid in avatar_map:
                m["user"]["avatar_image"] = avatar_map[uid]

    # Reações agregadas por mensagem
    if msg_ids:
        placeholders = ", ".join(["%s"] * len(msg_ids))
        reaction_rows = fetchall(
            f"SELECT message_id, user_id, emoji FROM reactions WHERE message_id IN ({placeholders})",
            tuple(msg_ids),
        )
        reactions = {}
        for r in reaction_rows:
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

    return list(reversed(msgs))


# ---------------------------------------------------------------------------
# DMs e tópicos
# ---------------------------------------------------------------------------

@router.get("/api/dm-chats")
def list_dm_chats(request: Request):
    user = require_user(request)
    chats = fetchall(
        """SELECT d.id, d.user1_id, d.user2_id,
                  CASE WHEN d.user1_id = %s THEN d.user2_id ELSE d.user1_id END AS peer_id,
                  u.display_name, u.username, u.avatar_color, u.avatar_image
           FROM direct_chats d
           JOIN users u ON u.id = CASE WHEN d.user1_id = %s THEN d.user2_id ELSE d.user1_id END
           WHERE d.user1_id = %s OR d.user2_id = %s""",
        (user["id"], user["id"], user["id"], user["id"]),
    )
    for ch in chats:
        row = fetchone(
            "SELECT count FROM unread WHERE user_id = %s AND room_id = %s",
            (user["id"], "dm:" + ch["id"]),
        )
        ch["unread"] = row["count"] if row else 0
    return chats


@router.get("/api/dm-chats/{chat_id}/history")
def dm_history(chat_id: str, request: Request, limit: int = 50):
    user = require_user(request)
    _require_dm_participant(chat_id, user["id"])
    execute(
        "DELETE FROM unread WHERE user_id = %s AND room_id = %s",
        (user["id"], "dm:" + chat_id),
    )
    return _get_history(f"dm:{chat_id}", limit)


@router.get("/api/topics/{topic_id}/history")
def topic_history(topic_id: str, request: Request, limit: int = 50):
    user = require_user(request)
    topic_row = fetchone("SELECT circle_id FROM topics WHERE id = %s", (topic_id,))
    if not topic_row:
        raise HTTPException(status_code=404, detail="Topico nao encontrado")
    _require_circle_member(topic_row["circle_id"], user["id"])
    execute(
        "DELETE FROM unread WHERE user_id = %s AND room_id = %s",
        (user["id"], "topic:" + topic_id),
    )
    return _get_history(f"topic:{topic_id}", limit)


@router.get("/api/unread")
def get_unread(request: Request):
    user = require_user(request)
    rows = fetchall("SELECT room_id, count FROM unread WHERE user_id = %s", (user["id"],))
    return {r["room_id"]: r["count"] for r in rows}


# ---------------------------------------------------------------------------
# Reações (com validação de acesso à sala da mensagem)
# ---------------------------------------------------------------------------

@router.post("/api/messages/{msg_id}/react")
def react_to_message(msg_id: int, request: Request, emoji: str = Form(...)):
    user = require_user(request)
    # A mensagem precisa existir e o usuário precisa ter acesso à sala
    msg = fetchone("SELECT id, room_id, user_id FROM messages WHERE id = %s", (msg_id,))
    if not msg:
        raise HTTPException(status_code=404, detail="Mensagem nao encontrada")
    _require_room_access(msg["room_id"], user["id"])
    # Toggle: tenta inserir; se já existir (UNIQUE), remove.
    inserted = execute(
        """INSERT INTO reactions (message_id, user_id, emoji) VALUES (%s, %s, %s)
           ON CONFLICT (message_id, user_id, emoji) DO NOTHING""",
        (msg_id, user["id"], emoji),
    )
    if inserted == 0:
        execute(
            "DELETE FROM reactions WHERE message_id = %s AND user_id = %s AND emoji = %s",
            (msg_id, user["id"], emoji),
        )
    # Retornar reações atualizadas (mesmo agregado do _get_history)
    reaction_rows = fetchall(
        "SELECT user_id, emoji FROM reactions WHERE message_id = %s",
        (msg_id,),
    )
    reactions = {}
    for r in reaction_rows:
        e = r["emoji"]
        if e not in reactions:
            reactions[e] = {"count": 0, "users": []}
        reactions[e]["count"] += 1
        reactions[e]["users"].append(r["user_id"])
    return {"reactions": reactions}


# ---------------------------------------------------------------------------
# Edição e exclusão
# ---------------------------------------------------------------------------

@router.patch("/api/messages/{msg_id}")
def edit_message(msg_id: int, request: Request, content: str = Form(...)):
    user = require_user(request)
    row = fetchone("SELECT user_id FROM messages WHERE id = %s", (msg_id,))
    if not row or row["user_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Sem permissao")
    execute(
        "UPDATE messages SET content = %s, edited_at = CURRENT_TIMESTAMP WHERE id = %s",
        (content, msg_id),
    )
    msg = fetchone(
        """SELECT id, room_id, user_id, user_name, user_color, content, msg_type, file_url,
                  reply_to_id, reply_to_user, reply_to_content, edited_at, timestamp
           FROM messages WHERE id = %s""",
        (msg_id,),
    )
    msg = dict(msg)
    msg["user"] = {"name": msg.pop("user_name"), "color": msg.pop("user_color")}
    return msg


@router.delete("/api/messages/{msg_id}")
def delete_message(msg_id: int, request: Request):
    user = require_user(request)
    row = fetchone("SELECT user_id FROM messages WHERE id = %s", (msg_id,))
    if not row or row["user_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Sem permissao")
    # Reações e mensagem na MESMA transação: se qualquer etapa falhar,
    # nada é apagado (sem operação parcial, sem dangling reference).
    conn = get_pg()
    try:
        with conn.cursor() as c:
            c.execute("DELETE FROM reactions WHERE message_id = %s", (msg_id,))
            c.execute("DELETE FROM messages WHERE id = %s", (msg_id,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Upload de arquivos
# ---------------------------------------------------------------------------

@router.post("/api/upload")
async def upload(request: Request, file: UploadFile = File(...)):
    user = require_user(request)
    # Validar tipo de arquivo (mesma lista do monólito)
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