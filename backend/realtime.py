"""
Tempo real do Lumina com python-socketio (mensagens de texto: círculos e DMs).

Arquivo único (backend/realtime.py). Substitui a parte de chat do WebSocket
`/ws/{room_id}` do monólito. Ficam para etapas seguintes: notificações
(`/ws/notifications`), edição/exclusão/reação ao vivo, voz e vídeo (LiveKit).

Reaproveita o messages.py (sem duplicar lógica):
    _require_room_access : valida participação em DM / membro do círculo (no join)
    _get_history         : histórico com avatares e reações (mesmo JSON do REST)

Garantias de envio (send_message), tudo em UMA transação PostgreSQL:
    1. a permissão é revalidada no banco, com lock (FOR SHARE) na linha de
       membro/DM. Remover o usuário só acontece depois do commit, e uma
       remoção já confirmada bloqueia o envio (403/404 no ack);
    2. INSERT da mensagem com RETURNING id, timestamp;
    3. `unread` incrementado para todos os destinatários (membros do círculo
       ou o outro participante da DM) que NÃO estão com a sala aberta.
    Qualquer falha -> rollback: nada é gravado.

CONTRATO DE EVENTOS
-------------------
Conexão:  io({ auth: { token: "<JWT>" } })   (ou header Authorization: Bearer <JWT>)
          Token inválido/ausente ou usuário inexistente -> conexão recusada.

Cliente -> servidor (todos respondem com ack {"ok": bool, ...}):
    join_room     {"room": "topic:<id>" | "dm:<id>"}   entra na sala (sai da anterior)
                                                       e zera o unread dessa sala
    leave_room    {}                                   sai da sala atual
    send_message  {"content", "file_url"?, "reply_to_id"?, "reply_to_user"?,
                   "reply_to_content"?, "room"?}
    typing        {}

Servidor -> cliente (o payload mantém o campo "type" do WebSocket original):
    handshake     {"type","user_id","user"}            1x, no primeiro join_room
    history       {"type","messages":[...]}
    users         {"type","users":[...]}
    user_joined   {"type","user","users"}
    user_left     {"type","user","users"}
    typing        {"type","user"}
    message       {"type","id","user","content","file_url","msg_type",
                   "reply_to_id","reply_to_user","reply_to_content","timestamp"}

`message.timestamp` é o horário gravado no PostgreSQL (UTC) no formato do
original: ISO 8601 com "Z". Erros no ack: {"ok": False, "error", "status"}.
"""

import asyncio
import json
import logging
import os
from datetime import date, datetime, timezone

import socketio
from fastapi import HTTPException

from backend.auth.security import decode_token
from backend.database.connection import dict_cursor, execute, fetchone, get_pg
from backend.routes.messages import _get_history, _require_room_access

logger = logging.getLogger("lumina.realtime")

DEFAULT_AVATAR = "/frontend/assets/alpacas/alpaca_gray.png"
HISTORY_LIMIT = 50
_MAX_BIGINT = 2**63 - 1


# ---------------------------------------------------------------------------
# Serialização JSON
# ---------------------------------------------------------------------------

def _json_default(value):
    """`_get_history` devolve datetime (PostgreSQL); o REST os serializa em
    ISO 8601 via FastAPI. Fazemos o mesmo aqui para manter formatos iguais."""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


class _Json:
    """Módulo-like aceito pelo parâmetro `json` do python-socketio."""

    @staticmethod
    def dumps(obj, *args, **kwargs):
        kwargs.pop("default", None)
        return json.dumps(obj, *args, default=_json_default, **kwargs)

    @staticmethod
    def loads(*args, **kwargs):
        return json.loads(*args, **kwargs)


def _iso_utc(ts):
    """timestamp (sem fuso, UTC) do PostgreSQL -> '2026-09-27T12:00:00.123456Z'."""
    if ts.tzinfo is not None:
        ts = ts.astimezone(timezone.utc).replace(tzinfo=None)
    return ts.isoformat() + "Z"


def _cors_origins():
    """Mesma origem por padrão. Para outras origens: LUMINA_CORS_ORIGINS='a,b' ou '*'."""
    raw = os.environ.get("LUMINA_CORS_ORIGINS", "").strip()
    if not raw:
        return []
    if raw == "*":
        return "*"
    return [o.strip() for o in raw.split(",") if o.strip()]


sio = socketio.AsyncServer(
    async_mode="asgi",
    cors_allowed_origins=_cors_origins(),
    json=_Json,
    logger=False,
    engineio_logger=False,
)


def create_socket_app(fastapi_app):
    """Envolve o app FastAPI: /socket.io/* -> Socket.IO; o resto -> FastAPI."""
    return socketio.ASGIApp(sio, other_asgi_app=fastapi_app, socketio_path="socket.io")


# ---------------------------------------------------------------------------
# Estado em memória (por processo)
# ---------------------------------------------------------------------------

# sid -> {"user": {...}, "room": str | None, "handshake_sent": bool}
_sessions = {}
# room_id -> {sid, ...}
_rooms = {}


def _room_users(room_id):
    """Usuários na sala, sem repetir quem está com várias abas/conexões."""
    seen, users = set(), []
    for sid in _rooms.get(room_id, ()):
        sess = _sessions.get(sid)
        if sess and sess["user"]["id"] not in seen:
            seen.add(sess["user"]["id"])
            users.append(sess["user"])
    return users


def _viewer_ids(room_id):
    """IDs de quem está com a sala aberta agora (qualquer aba)."""
    return {u["id"] for u in _room_users(room_id)}


def _user_has_other_sid(room_id, user_id, except_sid):
    return any(
        s != except_sid and _sessions.get(s, {}).get("user", {}).get("id") == user_id
        for s in _rooms.get(room_id, ())
    )


# ---------------------------------------------------------------------------
# Acesso ao banco (síncrono -> executado em thread)
# ---------------------------------------------------------------------------

class _RoomAccessError(Exception):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _load_user(user_id):
    row = fetchone(
        """
        SELECT id, username, display_name, avatar_color, avatar_image
        FROM users
        WHERE id = %s
        """,
        (user_id,),
    )
    if not row:
        return None
    return {
        "id": row["id"],
        "name": row["display_name"] or row["username"],
        "color": row["avatar_color"],
        "avatar_image": row["avatar_image"] or DEFAULT_AVATAR,
        "is_guest": False,
    }


def _mark_read(user_id, room_id):
    """Quem abre a sala leu tudo (mesmo efeito dos históricos REST)."""
    execute(
        "DELETE FROM unread WHERE user_id = %s AND room_id = %s",
        (user_id, room_id),
    )


def _lock_access_and_list_members(c, room_id, user_id):
    """Revalida a permissão DENTRO da transação e devolve os IDs que devem
    receber a mensagem (todos os membros do círculo ou os 2 participantes da DM).

    O FOR SHARE na linha do remetente impede que uma remoção concorrente seja
    confirmada antes do commit desta transação; se a remoção já foi confirmada,
    a linha não existe mais e o envio é negado.
    Mensagens de erro iguais às do messages.py.
    """
    kind, _, key = room_id.partition(":")

    if kind == "topic":
        c.execute("SELECT circle_id FROM topics WHERE id = %s", (key,))
        topic = c.fetchone()
        if not topic:
            raise _RoomAccessError(404, "Topico nao encontrado")
        circle_id = topic["circle_id"]
        c.execute(
            """
            SELECT 1 FROM circle_members
            WHERE circle_id = %s AND user_id = %s
            FOR SHARE
            """,
            (circle_id, user_id),
        )
        if not c.fetchone():
            raise _RoomAccessError(403, "Acesso negado: voce nao e membro deste circulo")
        c.execute("SELECT user_id FROM circle_members WHERE circle_id = %s", (circle_id,))
        return [r["user_id"] for r in c.fetchall()]

    if kind == "dm":
        c.execute(
            "SELECT user1_id, user2_id FROM direct_chats WHERE id = %s FOR SHARE",
            (key,),
        )
        chat = c.fetchone()
        if not chat:
            raise _RoomAccessError(404, "Chat nao encontrado")
        if user_id not in (chat["user1_id"], chat["user2_id"]):
            raise _RoomAccessError(403, "Acesso negado: voce nao participa desta conversa")
        return [chat["user1_id"], chat["user2_id"]]

    raise _RoomAccessError(404, "Sala nao encontrada")


def _persist_message(room_id, user, content, msg_type, file_url,
                     reply_to_id, reply_to_user, reply_to_content, viewer_ids):
    """Uma transação: revalida acesso, grava a mensagem e atualiza `unread`."""
    conn = get_pg()
    try:
        with dict_cursor(conn) as c:
            member_ids = _lock_access_and_list_members(c, room_id, user["id"])
            recipients = sorted(
                {uid for uid in member_ids if uid != user["id"] and uid not in viewer_ids}
            )

            # messages.reply_to_id tem FK para messages(id): só mantém se a
            # mensagem citada existir nesta mesma sala.
            if reply_to_id is not None:
                c.execute(
                    "SELECT 1 FROM messages WHERE id = %s AND room_id = %s",
                    (reply_to_id, room_id),
                )
                if not c.fetchone():
                    reply_to_id = None

            # clock_timestamp() em UTC: independe do TimeZone do servidor e
            # mantém o mesmo padrão (UTC sem fuso) das mensagens já migradas.
            c.execute(
                """
                INSERT INTO messages
                    (room_id, user_id, user_name, user_color, content, msg_type,
                     file_url, reply_to_id, reply_to_user, reply_to_content, timestamp)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        (clock_timestamp() AT TIME ZONE 'UTC'))
                RETURNING id, timestamp
                """,
                (room_id, user["id"], user["name"], user["color"], content, msg_type,
                 file_url, reply_to_id, reply_to_user, reply_to_content),
            )
            saved = c.fetchone()

            if recipients:
                c.execute(
                    """
                    INSERT INTO unread (user_id, room_id, count, last_message_id)
                    SELECT uid, %s, 1, %s FROM unnest(%s::text[]) AS uid
                    ON CONFLICT (user_id, room_id)
                    DO UPDATE SET count = COALESCE(unread.count, 0) + 1,
                                  last_message_id = EXCLUDED.last_message_id
                    """,
                    (room_id, saved["id"], recipients),
                )
        conn.commit()
        return {
            "id": saved["id"],
            "timestamp": saved["timestamp"],
            "reply_to_id": reply_to_id,
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Helpers de evento
# ---------------------------------------------------------------------------

def _error(detail, status):
    return {"ok": False, "error": detail, "status": status}


def _token_from(environ, auth):
    if isinstance(auth, dict) and auth.get("token"):
        return str(auth["token"]).strip()
    header = environ.get("HTTP_AUTHORIZATION", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return ""


def _room_from(data):
    if isinstance(data, str):
        return data
    if isinstance(data, dict):
        room = data.get("room")
        return room if isinstance(room, str) else None
    return None


def _opt_str(value):
    return value if isinstance(value, str) else None


def _opt_bigint(value):
    try:
        number = int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None
    return number if number is not None and 0 < number <= _MAX_BIGINT else None


async def _leave_current_room(sid):
    """Tira o sid da sala ativa e avisa os demais se foi a última conexão do usuário."""
    sess = _sessions.get(sid)
    if not sess or not sess["room"]:
        return
    room_id, user = sess["room"], sess["user"]
    sess["room"] = None

    members = _rooms.get(room_id)
    if members:
        members.discard(sid)
        if not members:
            del _rooms[room_id]
    try:
        await sio.leave_room(sid, room_id)
    except Exception:
        pass  # conexão já encerrada

    if not _user_has_other_sid(room_id, user["id"], sid):
        await sio.emit(
            "user_left",
            {"type": "user_left", "user": user, "users": _room_users(room_id)},
            room=room_id,
        )


# ---------------------------------------------------------------------------
# Eventos
# ---------------------------------------------------------------------------

@sio.on("connect")
async def on_connect(sid, environ, auth=None):
    payload = decode_token(_token_from(environ, auth))
    if not payload or not payload.get("sub"):
        raise socketio.exceptions.ConnectionRefusedError("unauthorized")

    user = await asyncio.to_thread(_load_user, payload["sub"])
    if not user:
        raise socketio.exceptions.ConnectionRefusedError("unauthorized")

    _sessions[sid] = {"user": user, "room": None, "handshake_sent": False}


@sio.on("disconnect")
async def on_disconnect(sid, *args):
    await _leave_current_room(sid)
    _sessions.pop(sid, None)


@sio.on("join_room")
async def on_join_room(sid, data=None):
    sess = _sessions.get(sid)
    if not sess:
        return _error("Nao autenticado", 401)
    room_id = _room_from(data)
    if not room_id:
        return _error("Sala invalida", 400)
    user = sess["user"]

    try:
        await asyncio.to_thread(_require_room_access, room_id, user["id"])
    except HTTPException as exc:
        return _error(exc.detail, exc.status_code)

    try:
        history = await asyncio.to_thread(_get_history, room_id, HISTORY_LIMIT)
    except Exception:
        logger.exception("Erro ao carregar historico de %s", room_id)
        return _error("Erro ao carregar historico", 500)

    # A conexão pode ter caído enquanto consultávamos o banco.
    if sid not in _sessions:
        return _error("Conexao encerrada", 400)

    if sess["room"] != room_id:
        await _leave_current_room(sid)
        is_new_user = not any(
            _sessions.get(s, {}).get("user", {}).get("id") == user["id"]
            for s in _rooms.get(room_id, ())
        )
        _rooms.setdefault(room_id, set()).add(sid)
        sess["room"] = room_id
        await sio.enter_room(sid, room_id)
        if is_new_user:
            await sio.emit(
                "user_joined",
                {"type": "user_joined", "user": user, "users": _room_users(room_id)},
                room=room_id,
                skip_sid=sid,
            )

    # Já é "visualizador" (acima); agora zera o unread. Feito depois de entrar
    # para que mensagens em trânsito não deixem contagem residual.
    try:
        await asyncio.to_thread(_mark_read, user["id"], room_id)
    except Exception:
        logger.exception("Erro ao zerar unread de %s em %s", user["id"], room_id)

    if not sess["handshake_sent"]:
        sess["handshake_sent"] = True
        await sio.emit(
            "handshake", {"type": "handshake", "user_id": user["id"], "user": user}, to=sid
        )
    await sio.emit("history", {"type": "history", "messages": history}, to=sid)
    await sio.emit("users", {"type": "users", "users": _room_users(room_id)}, to=sid)
    return {"ok": True, "room": room_id}


@sio.on("leave_room")
async def on_leave_room(sid, data=None):
    sess = _sessions.get(sid)
    if not sess:
        return _error("Nao autenticado", 401)
    room_id = _room_from(data)
    if room_id and room_id != sess["room"]:
        return {"ok": True}  # já não está nessa sala
    await _leave_current_room(sid)
    return {"ok": True}


@sio.on("typing")
async def on_typing(sid, data=None):
    sess = _sessions.get(sid)
    if not sess or not sess["room"]:
        return _error("Entre em uma sala primeiro", 400)
    await sio.emit(
        "typing", {"type": "typing", "user": sess["user"]}, room=sess["room"], skip_sid=sid
    )
    return {"ok": True}


@sio.on("send_message")
async def on_send_message(sid, data=None):
    sess = _sessions.get(sid)
    if not sess:
        return _error("Nao autenticado", 401)
    if not isinstance(data, dict):
        return _error("Payload invalido", 400)

    room_id = _room_from(data) or sess["room"]
    if not room_id or room_id != sess["room"]:
        return _error("Entre na sala antes de enviar mensagens", 403)
    user = sess["user"]

    content = data.get("content", "")
    file_url = data.get("file_url") or None
    if not isinstance(content, str):
        return _error("Mensagem invalida", 400)
    if file_url is not None and not isinstance(file_url, str):
        return _error("Arquivo invalido", 400)
    # Rejeita mensagens vazias (sem conteúdo e sem arquivo)
    if not content.strip() and not file_url:
        return _error("Mensagem vazia", 400)
    db_type = "image" if file_url else "text"

    reply_to_id = _opt_bigint(data.get("reply_to_id"))
    reply_to_user = _opt_str(data.get("reply_to_user"))
    reply_to_content = _opt_str(data.get("reply_to_content"))

    try:
        saved = await asyncio.to_thread(
            _persist_message, room_id, user, content, db_type, file_url,
            reply_to_id, reply_to_user, reply_to_content, _viewer_ids(room_id),
        )
    except _RoomAccessError as exc:
        # Perdeu o acesso (removido do círculo / DM inexistente): tira da sala.
        await _leave_current_room(sid)
        return _error(exc.detail, exc.status)
    except Exception:
        logger.exception("Erro ao salvar mensagem em %s", room_id)
        return _error("Erro ao salvar mensagem", 500)

    await sio.emit(
        "message",
        {
            "type": "message",
            "id": saved["id"],
            "user": user,
            "content": content,
            "file_url": file_url,
            "msg_type": db_type,
            "reply_to_id": saved["reply_to_id"],
            "reply_to_user": reply_to_user,
            "reply_to_content": reply_to_content,
            "timestamp": _iso_utc(saved["timestamp"]),
        },
        room=room_id,
    )
    return {"ok": True, "id": saved["id"]}
