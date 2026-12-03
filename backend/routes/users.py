"""
Rotas de usuários: perfil próprio, status, atualização de dados,
upload de avatar, busca e perfil público.

Extraídas do disgarai.py com endpoints, permissões (só o dono edita
o próprio perfil/avatar), códigos de erro e formatos de resposta
idênticos aos originais.

Agora consultando o PostgreSQL via database/connection.py.
"""

import os
import uuid

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile

from backend.auth.dependencies import require_user
from backend.config import AVATAR_DIR
from backend.database.connection import execute, fetchall, fetchone

router = APIRouter()


@router.get("/api/me")
def me(request: Request):
    return require_user(request)


@router.post("/api/status")
def update_status(request: Request, status: str = Form(...)):
    user = require_user(request)
    valid_statuses = ['online', 'busy', 'away', 'invisible']
    if status not in valid_statuses:
        raise HTTPException(status_code=400, detail="Status invalido")
    execute("UPDATE users SET status = %s WHERE id = %s", (status, user["id"]))
    return {"status": status}


@router.post("/api/me/update")
def update_profile(request: Request, display_name: str = Form(None), avatar_color: str = Form(None), bio: str = Form(None)):
    user = require_user(request)
    updates = []
    params = []
    if display_name is not None:
        updates.append("display_name = %s")
        params.append(display_name)
    if avatar_color is not None:
        updates.append("avatar_color = %s")
        params.append(avatar_color)
    if bio is not None:
        updates.append("bio = %s")
        params.append(bio)
    if updates:
        params.append(user["id"])
        execute(f"UPDATE users SET {', '.join(updates)} WHERE id = %s", tuple(params))
    row = fetchone(
        "SELECT id, username, display_name, avatar_color, avatar_image, bio, status FROM users WHERE id = %s",
        (user["id"],),
    )
    return row


@router.post("/api/me/avatar")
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
    execute("UPDATE users SET avatar_image = %s WHERE id = %s", (avatar_url, user["id"]))
    return {"avatar_image": avatar_url}


@router.get("/api/users/search")
def search_users(request: Request, q: str = ""):
    require_user(request)
    rows = fetchall(
        "SELECT id, username, display_name, avatar_color, avatar_image FROM users "
        "WHERE username LIKE %s OR display_name LIKE %s LIMIT 20",
        (f"%{q}%", f"%{q}%"),
    )
    return rows


@router.get("/api/users/{user_id}/profile")
def get_user_profile(user_id: str, request: Request):
    require_user(request)
    row = fetchone(
        "SELECT id, username, display_name, avatar_color, avatar_image, bio, status FROM users WHERE id = %s",
        (user_id,),
    )
    if not row:
        raise HTTPException(status_code=404, detail="Usuario nao encontrado")
    return row