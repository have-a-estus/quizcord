
"""
Rotas de autenticação: registro e login.

Mantém os endpoints e formatos de resposta originais,
utilizando PostgreSQL.

Os avatares padrão agora ficam em:
frontend/assets/alpacas/
"""

import random
import uuid

import psycopg2
from fastapi import APIRouter, Form, HTTPException

from backend.auth.security import (
    create_access_token,
    get_password_hash,
    verify_password,
)
from backend.database.connection import execute, fetchone


router = APIRouter()


# ============================================================
# AVATARES
# ============================================================

ALPACA_POOL = [
    "/frontend/assets/alpacas/alpaca_gray.png",
    "/frontend/assets/alpacas/alpaca_pink.png",
    "/frontend/assets/alpacas/alpaca_blue.png",
    "/frontend/assets/alpacas/alpaca_green.png",
    "/frontend/assets/alpacas/alpaca_purple.png",
    "/frontend/assets/alpacas/alpaca_cyan.png",
    "/frontend/assets/alpacas/alpaca_red.png",
    "/frontend/assets/alpacas/alpaca_orange.png",
    "/frontend/assets/alpacas/alpaca_yellow.png",
    "/frontend/assets/alpacas/alpaca_emerald.png",
    "/frontend/assets/alpacas/alpaca_violet.png",
    "/frontend/assets/alpacas/alpaca_indigo.png",
    "/frontend/assets/alpacas/alpaca_lime.png",
    "/frontend/assets/alpacas/alpaca_magenta.png",
    "/frontend/assets/alpacas/alpaca_rose.png",
    "/frontend/assets/alpacas/alpaca_sky.png",
    "/frontend/assets/alpacas/alpaca_teal.png",
    "/frontend/assets/alpacas/alpaca_fuchsia.png",
    "/frontend/assets/alpacas/alpaca_amber.png",
]

DEFAULT_AVATAR = ALPACA_POOL[0]


# ============================================================
# REGISTRO
# ============================================================

@router.post("/api/register")
def register(
    username: str = Form(...),
    password: str = Form(...),
    display_name: str = Form(None),
    color: str = Form("#ff7b72"),
):
    alpaca_img = random.choice(ALPACA_POOL)
    uid = str(uuid.uuid4())[:8]

    try:
        execute(
            """
            INSERT INTO users (
                id,
                username,
                display_name,
                password_hash,
                avatar_color,
                avatar_image
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                uid,
                username.lower(),
                display_name or username,
                get_password_hash(password),
                color,
                alpaca_img,
            ),
        )

    except psycopg2.errors.UniqueViolation:
        raise HTTPException(
            status_code=400,
            detail="Username ja existe",
        )

    token = create_access_token({
        "sub": uid,
        "username": username.lower(),
    })

    return {
        "token": token,
        "user": {
            "id": uid,
            "username": username,
            "display_name": display_name or username,
            "color": color,
            "avatar_image": alpaca_img,
        },
    }


# ============================================================
# LOGIN
# ============================================================

@router.post("/api/login")
def login(
    username: str = Form(...),
    password: str = Form(...),
):
    row = fetchone(
        "SELECT * FROM users WHERE username = %s",
        (username.lower(),),
    )

    if not row or not verify_password(
        password,
        row["password_hash"],
    ):
        raise HTTPException(
            status_code=401,
            detail="Usuario ou senha invalidos",
        )

    token = create_access_token({
        "sub": row["id"],
        "username": row["username"],
    })

    return {
        "token": token,
        "user": {
            "id": row["id"],
            "username": row["username"],
            "display_name": (
                row["display_name"] or row["username"]
            ),
            "color": row["avatar_color"],
            "avatar_image": (
                row.get("avatar_image") or DEFAULT_AVATAR
            ),
        },
    }
