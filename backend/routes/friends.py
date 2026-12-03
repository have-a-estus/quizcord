"""
Rotas de amizades: lista, solicitações, aceite/rejeição, notas, apelidos,
bloqueios e amigos em comum.

Extraídas do disgarai.py com endpoints, parâmetros, permissões, respostas
e códigos HTTP idênticos aos originais. Agora no PostgreSQL.

Adaptações mínimas do SQLite -> PostgreSQL:
- `INSERT ... ON CONFLICT` nos lugares dos blocos `try/except IntegrityError`
  e do `INSERT OR IGNORE` do monólito (colunas conferidas com as restrições
  UNIQUE do migrate_sqlite.py);
- `c.rowcount == 0` -> retorno do helper execute();
- `?` -> `%s`.

Integração com WebSocket (desacoplada):
- Quem possui o notif_manager (etapa dos WebSockets) registra o callback
  uma vez:  friends.set_notifier(notif_manager.send)
- Sem callback registrado, as notificações são simplesmente não enviadas;
  erros do callback NÃO são suprimidos (propagam para o log do uvicorn).
"""

import uuid

from fastapi import APIRouter, Form, HTTPException, Request

from backend.auth.dependencies import require_user
from backend.database.connection import execute, fetchall, fetchone, get_pg

router = APIRouter()

DEFAULT_AVATAR = "/frontend/assets/alpacas/alpaca_gray.png"

# ---------------------------------------------------------------------------
# Notificações (integração desacoplada com o futuro WebSocket)
# ---------------------------------------------------------------------------

_notifier = None


def set_notifier(callback):
    """Registra o enviador de notificações (ex.: notif_manager.send do
    backend/main.py na etapa dos WebSockets). Passe None para desativar."""
    global _notifier
    _notifier = callback


async def _notify(user_id: str, msg: dict):
    """Envia notificação se houver callback registrado.

    Não captura exceção alguma: se o callback falhar, o erro propaga
    (visível no log), diferente de um no-op silencioso.
    """
    if _notifier is not None:
        await _notifier(user_id, msg)


def _notification_user(user: dict) -> dict:
    """Mesmo shape de 'from'/'by' usado nas notificações do monólito."""
    return {
        "id": user["id"],
        "username": user["username"],
        "display_name": user.get("display_name") or user["username"],
        "avatar_color": user.get("avatar_color", "#ff7b72"),
        "avatar_image": user.get("avatar_image") or DEFAULT_AVATAR,
    }


# ---------------------------------------------------------------------------
# Amigos em comum / notas / apelidos
# ---------------------------------------------------------------------------

@router.get("/api/users/{user_id}/mutuals")
def get_mutuals(user_id: str, request: Request):
    me_user = require_user(request)
    # Meus amigos
    my_friend_ids = {
        r["fid"] for r in fetchall(
            """SELECT friend_id AS fid FROM friendships WHERE user_id = %s AND status = 'accepted'
               UNION
               SELECT user_id AS fid FROM friendships WHERE friend_id = %s AND status = 'accepted'""",
            (me_user["id"], me_user["id"]),
        )
    }
    # Amigos do target
    their_friend_ids = {
        r["fid"] for r in fetchall(
            """SELECT friend_id AS fid FROM friendships WHERE user_id = %s AND status = 'accepted'
               UNION
               SELECT user_id AS fid FROM friendships WHERE friend_id = %s AND status = 'accepted'""",
            (user_id, user_id),
        )
    }
    mutual_ids = list(my_friend_ids & their_friend_ids)
    mutual_friends = []
    if mutual_ids:
        placeholders = ", ".join(["%s"] * len(mutual_ids))
        mutual_friends = fetchall(
            f"SELECT id, username, display_name, avatar_color, avatar_image "
            f"FROM users WHERE id IN ({placeholders})",
            tuple(mutual_ids),
        )
    # Círculos mútuos
    mutual_circles = fetchall(
        """SELECT c.id, c.name, c.color, c.icon_url
           FROM circle_members m1
           JOIN circle_members m2 ON m1.circle_id = m2.circle_id
           JOIN circles c ON c.id = m1.circle_id
           WHERE m1.user_id = %s AND m2.user_id = %s""",
        (me_user["id"], user_id),
    )
    # Nota e apelido
    note_row = fetchone("SELECT note FROM friend_notes WHERE user_id = %s AND friend_id = %s",
                        (me_user["id"], user_id))
    note = note_row["note"] if note_row else ""
    nick_row = fetchone("SELECT nickname FROM friend_nicknames WHERE user_id = %s AND friend_id = %s",
                        (me_user["id"], user_id))
    nickname = nick_row["nickname"] if nick_row else ""
    return {"friends": mutual_friends, "circles": mutual_circles, "note": note, "nickname": nickname}


@router.post("/api/friends/{friend_id}/note")
def set_friend_note(friend_id: str, request: Request, note: str = Form("")):
    user = require_user(request)
    execute(
        """INSERT INTO friend_notes (id, user_id, friend_id, note) VALUES (%s, %s, %s, %s)
           ON CONFLICT (user_id, friend_id) DO UPDATE SET note = EXCLUDED.note""",
        (str(uuid.uuid4())[:8], user["id"], friend_id, note),
    )
    return {"ok": True}


@router.post("/api/friends/{friend_id}/nickname")
def set_friend_nickname(friend_id: str, request: Request, nickname: str = Form("")):
    user = require_user(request)
    execute(
        """INSERT INTO friend_nicknames (id, user_id, friend_id, nickname) VALUES (%s, %s, %s, %s)
           ON CONFLICT (user_id, friend_id) DO UPDATE SET nickname = EXCLUDED.nickname""",
        (str(uuid.uuid4())[:8], user["id"], friend_id, nickname),
    )
    return {"ok": True}


# ---------------------------------------------------------------------------
# Bloqueios
# ---------------------------------------------------------------------------

@router.post("/api/users/{user_id}/block")
def block_user(user_id: str, request: Request):
    user = require_user(request)
    if user_id == user["id"]:
        raise HTTPException(status_code=400, detail="Nao pode bloquear voce mesmo")
    execute(
        "DELETE FROM friendships WHERE (user_id = %s AND friend_id = %s) OR (user_id = %s AND friend_id = %s)",
        (user["id"], user_id, user_id, user["id"]),
    )
    execute(
        "INSERT INTO blocks (id, user_id, blocked_id) VALUES (%s, %s, %s) "
        "ON CONFLICT (user_id, blocked_id) DO NOTHING",
        (str(uuid.uuid4())[:8], user["id"], user_id),
    )
    return {"ok": True}


@router.post("/api/users/{user_id}/unblock")
def unblock_user(user_id: str, request: Request):
    user = require_user(request)
    execute("DELETE FROM blocks WHERE user_id = %s AND blocked_id = %s", (user["id"], user_id))
    return {"ok": True}


@router.get("/api/blocks")
def list_blocks(request: Request):
    user = require_user(request)
    rows = fetchall(
        """SELECT b.blocked_id AS id, u.username, u.display_name, u.avatar_color, u.avatar_image
           FROM blocks b JOIN users u ON u.id = b.blocked_id WHERE b.user_id = %s""",
        (user["id"],),
    )
    return rows


# ---------------------------------------------------------------------------
# Amizades
# ---------------------------------------------------------------------------

@router.get("/api/friends")
def list_friends(request: Request):
    user = require_user(request)
    sent = fetchall(
        """SELECT f.id, f.friend_id AS fid, f.status, u.display_name, u.username,
                  u.avatar_color, u.avatar_image, u.status AS user_status
           FROM friendships f JOIN users u ON u.id = f.friend_id
           WHERE f.user_id = %s AND f.status = 'accepted'""",
        (user["id"],),
    )
    received = fetchall(
        """SELECT f.id, f.user_id AS fid, f.status, u.display_name, u.username,
                  u.avatar_color, u.avatar_image, u.status AS user_status
           FROM friendships f JOIN users u ON u.id = f.user_id
           WHERE f.friend_id = %s AND f.status = 'accepted'""",
        (user["id"],),
    )
    pending_sent = fetchall(
        """SELECT f.id, f.friend_id AS fid, f.status, u.display_name, u.username,
                  u.avatar_color, u.avatar_image, u.status AS user_status
           FROM friendships f JOIN users u ON u.id = f.friend_id
           WHERE f.user_id = %s AND f.status = 'pending'""",
        (user["id"],),
    )
    pending_received = fetchall(
        """SELECT f.id, f.user_id AS fid, f.status, u.display_name, u.username,
                  u.avatar_color, u.avatar_image, u.status AS user_status
           FROM friendships f JOIN users u ON u.id = f.user_id
           WHERE f.friend_id = %s AND f.status = 'pending'""",
        (user["id"],),
    )
    return {"friends": sent + received, "pending_sent": pending_sent, "pending_received": pending_received}


@router.post("/api/friends/request")
async def add_friend(request: Request, username: str = Form(...)):
    user = require_user(request)
    target = fetchone(
        "SELECT id, username, display_name, avatar_color, avatar_image FROM users WHERE username = %s",
        (username.lower(),),
    )
    if not target:
        raise HTTPException(status_code=404, detail="Usuario nao encontrado")
    tid = target["id"]
    if tid == user["id"]:
        raise HTTPException(status_code=400, detail="Nao pode adicionar voce mesmo")
    if fetchone("SELECT * FROM friendships WHERE user_id = %s AND friend_id = %s", (user["id"], tid)):
        raise HTTPException(status_code=400, detail="Solicitacao ja existe")
    if fetchone("SELECT * FROM friendships WHERE user_id = %s AND friend_id = %s", (tid, user["id"])):
        raise HTTPException(status_code=400, detail="Solicitacao ja existe")
    execute(
        "INSERT INTO friendships (id, user_id, friend_id, status) VALUES (%s, %s, %s, 'pending')",
        (str(uuid.uuid4())[:8], user["id"], tid),
    )
    await _notify(tid, {"type": "friend_request", "from": _notification_user(user)})
    return {"ok": True}


@router.post("/api/friends/accept")
async def accept_friend(request: Request, friend_id: str = Form(...)):
    user = require_user(request)
    # Transação única: aceitar a solicitação E criar a DM.
    # Se qualquer etapa falhar, rollback total (nenhuma das duas persiste).
    conn = get_pg()
    try:
        with conn.cursor() as c:
            c.execute(
                "UPDATE friendships SET status = 'accepted' "
                "WHERE user_id = %s AND friend_id = %s AND status = 'pending'",
                (friend_id, user["id"]),
            )
            if c.rowcount == 0:
                raise HTTPException(status_code=400, detail="Solicitacao nao encontrada")
            dm_id = str(uuid.uuid4())[:8]
            u1, u2 = sorted([user["id"], friend_id])
            c.execute(
                "INSERT INTO direct_chats (id, user1_id, user2_id) VALUES (%s, %s, %s) "
                "ON CONFLICT (user1_id, user2_id) DO NOTHING",
                (dm_id, u1, u2),
            )
        conn.commit()
    except HTTPException:
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    await _notify(friend_id, {"type": "friend_accepted", "by": _notification_user(user)})
    return {"ok": True}


@router.post("/api/friends/reject")
def reject_friend(request: Request, friend_id: str = Form(...)):
    user = require_user(request)
    execute(
        "DELETE FROM friendships WHERE (user_id = %s AND friend_id = %s) OR (user_id = %s AND friend_id = %s)",
        (user["id"], friend_id, friend_id, user["id"]),
    )
    return {"ok": True}