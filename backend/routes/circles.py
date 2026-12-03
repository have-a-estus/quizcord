"""
Rotas REST de círculos, membros, convites e tópicos do Lumina.

Migrado de disgarai.py (SQLite) para PostgreSQL.

Endpoints:
    GET  /api/circles                      -> círculos do usuário
    POST /api/circles                      -> cria círculo (+ dono + tópico "geral")
    POST /api/circles/join                 -> entra por código de convite
    GET  /api/circles/by-invite/{code}     -> pré-visualização pública do convite
    GET  /api/circles/{circle_id}          -> círculo, membros e tópicos
    POST /api/circles/{circle_id}/topics   -> cria tópico (owner/mod)

Fora do escopo (tratado em outros módulos):
    - GET /api/topics/{topic_id}/history   -> routes/messages.py
    - Tempo real                           -> Socket.IO
    - Voz e vídeo                          -> LiveKit
"""

import uuid
from contextlib import contextmanager
from datetime import date, datetime

import psycopg2.errors
from fastapi import APIRouter, Depends, Form, HTTPException

from backend.auth.dependencies import require_user
from backend.database.connection import dict_cursor, get_pg

router = APIRouter(tags=["circles"])

DEFAULT_AVATAR = "/frontend/assets/alpacas/alpaca_gray.png"


# ---------------------------------------------------------------------------
# Infraestrutura local
# ---------------------------------------------------------------------------

def get_conn():
    """Dependência: uma conexão PostgreSQL por requisição, sempre fechada."""
    conn = get_pg()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction(conn):
    """Commit ao sair normalmente; rollback em qualquer exceção."""
    try:
        yield
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _serialize(row):
    """Converte a linha em dict JSON-friendly.

    No SQLite os TIMESTAMP eram strings 'YYYY-MM-DD HH:MM:SS'; o psycopg2
    devolve datetime. Mantemos o formato original para o frontend.
    """
    if row is None:
        return None
    out = {}
    for key, value in dict(row).items():
        if isinstance(value, datetime):
            value = value.strftime("%Y-%m-%d %H:%M:%S")
        elif isinstance(value, date):
            value = value.isoformat()
        out[key] = value
    return out


def _new_id(size: int = 8) -> str:
    return str(uuid.uuid4())[:size]


# ---------------------------------------------------------------------------
# Círculos
# ---------------------------------------------------------------------------

@router.get("/api/circles")
def list_circles(user: dict = Depends(require_user), conn=Depends(get_conn)):
    with dict_cursor(conn) as c:
        c.execute(
            """
            SELECT c.*
            FROM circles c
            JOIN circle_members m ON m.circle_id = c.id
            WHERE m.user_id = %s
            ORDER BY c.created_at DESC
            """,
            (user["id"],),
        )
        return [_serialize(r) for r in c.fetchall()]


@router.post("/api/circles")
def create_circle(
    name: str = Form(...),
    color: str = Form("#a78bfa"),
    user: dict = Depends(require_user),
    conn=Depends(get_conn),
):
    cid = _new_id(8)
    invite = _new_id(12)
    mid = _new_id(8)
    tid = _new_id(8)

    with transaction(conn):
        with conn.cursor() as c:
            c.execute(
                """
                INSERT INTO circles (id, name, owner_id, color, invite_code)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (cid, name, user["id"], color, invite),
            )
            c.execute(
                """
                INSERT INTO circle_members (id, circle_id, user_id, role)
                VALUES (%s, %s, %s, 'owner')
                """,
                (mid, cid, user["id"]),
            )
            c.execute(
                """
                INSERT INTO topics (id, circle_id, name, type, position)
                VALUES (%s, %s, %s, 'text', 0)
                """,
                (tid, cid, "geral"),
            )

    return {"id": cid, "name": name, "color": color, "invite_code": invite}


# ---------------------------------------------------------------------------
# Convites
# (rotas estáticas ANTES de /api/circles/{circle_id})
# ---------------------------------------------------------------------------

@router.post("/api/circles/join")
def join_circle(
    code: str = Form(...),
    user: dict = Depends(require_user),
    conn=Depends(get_conn),
):
    with transaction(conn):
        with dict_cursor(conn) as c:
            c.execute("SELECT id, name FROM circles WHERE invite_code = %s", (code,))
            circle = c.fetchone()
            if not circle:
                raise HTTPException(status_code=404, detail="Codigo invalido")

            c.execute(
                "SELECT 1 FROM circle_members WHERE circle_id = %s AND user_id = %s",
                (circle["id"], user["id"]),
            )
            if c.fetchone():
                raise HTTPException(status_code=400, detail="Ja esta no circulo")

            try:
                c.execute(
                    """
                    INSERT INTO circle_members (id, circle_id, user_id, role)
                    VALUES (%s, %s, %s, 'member')
                    """,
                    (_new_id(8), circle["id"], user["id"]),
                )
            except psycopg2.errors.UniqueViolation:
                # Corrida entre duas requisições simultâneas do mesmo usuário.
                raise HTTPException(status_code=400, detail="Ja esta no circulo")

    return {"id": circle["id"], "name": circle["name"]}


@router.get("/api/circles/by-invite/{code}")
def get_circle_by_invite(code: str, conn=Depends(get_conn)):
    with dict_cursor(conn) as c:
        c.execute(
            """
            SELECT id, name, color, icon_url, invite_code
            FROM circles
            WHERE invite_code = %s
            """,
            (code,),
        )
        circle = c.fetchone()
    if not circle:
        raise HTTPException(status_code=404, detail="Codigo invalido")
    return _serialize(circle)


# ---------------------------------------------------------------------------
# Detalhe do círculo (círculo + membros + tópicos)
# ---------------------------------------------------------------------------

@router.get("/api/circles/{circle_id}")
def get_circle(
    circle_id: str,
    user: dict = Depends(require_user),
    conn=Depends(get_conn),
):
    with dict_cursor(conn) as c:
        c.execute("SELECT * FROM circles WHERE id = %s", (circle_id,))
        circle = c.fetchone()
        if not circle:
            raise HTTPException(status_code=404, detail="Circulo nao encontrado")

        c.execute(
            "SELECT 1 FROM circle_members WHERE circle_id = %s AND user_id = %s",
            (circle_id, user["id"]),
        )
        if not c.fetchone():
            raise HTTPException(status_code=403, detail="Nao e membro")

        c.execute(
            "SELECT user_id, role FROM circle_members WHERE circle_id = %s",
            (circle_id,),
        )
        member_rows = c.fetchall()

        c.execute(
            "SELECT * FROM topics WHERE circle_id = %s ORDER BY position",
            (circle_id,),
        )
        topics = [_serialize(r) for r in c.fetchall()]

        user_map = {}
        user_ids = [m["user_id"] for m in member_rows]
        if user_ids:
            c.execute(
                """
                SELECT id, username, display_name, avatar_color, avatar_image
                FROM users
                WHERE id = ANY(%s)
                """,
                (user_ids,),
            )
            user_map = {u["id"]: u for u in c.fetchall()}

    members = []
    for m in member_rows:
        u = user_map.get(m["user_id"], {})
        members.append(
            {
                "id": m["user_id"],
                "username": u.get("username", ""),
                "display_name": u.get("display_name", ""),
                "avatar_color": u.get("avatar_color", "#888"),
                "avatar_image": u.get("avatar_image", DEFAULT_AVATAR),
                "role": m["role"],
            }
        )

    return {"circle": _serialize(circle), "members": members, "topics": topics}


# ---------------------------------------------------------------------------
# Tópicos
# ---------------------------------------------------------------------------

@router.post("/api/circles/{circle_id}/topics")
def create_topic(
    circle_id: str,
    name: str = Form(...),
    type: str = Form("text"),
    user: dict = Depends(require_user),
    conn=Depends(get_conn),
):
    tid = _new_id(8)

    with transaction(conn):
        with dict_cursor(conn) as c:
            c.execute(
                "SELECT role FROM circle_members WHERE circle_id = %s AND user_id = %s",
                (circle_id, user["id"]),
            )
            row = c.fetchone()
            if not row:
                raise HTTPException(
                    status_code=403,
                    detail="Acesso negado: voce nao e membro deste circulo",
                )
            if row["role"] not in ("owner", "mod"):
                raise HTTPException(status_code=403, detail="Sem permissao")

            # Serializa criações simultâneas no mesmo círculo (evita position duplicada).
            c.execute("SELECT id FROM circles WHERE id = %s FOR UPDATE", (circle_id,))

            c.execute(
                "SELECT MAX(position) AS mp FROM topics WHERE circle_id = %s",
                (circle_id,),
            )
            pos = (c.fetchone()["mp"] or 0) + 1

            c.execute(
                """
                INSERT INTO topics (id, circle_id, name, type, position)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (tid, circle_id, name, type, pos),
            )

    return {"id": tid, "name": name, "type": type}