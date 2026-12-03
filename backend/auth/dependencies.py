
"""
Dependências de autenticação do Lumina.
"""

from fastapi import HTTPException, Request

from backend.auth.security import decode_token
from backend.database.connection import fetchone


def get_token_from_request(request: Request) -> str:
    auth = request.headers.get("Authorization", "")

    if auth.lower().startswith("bearer "):
        return auth[7:].strip()

    return ""


def require_user(request: Request):
    token = get_token_from_request(request)
    payload = decode_token(token)

    if not payload or not payload.get("sub"):
        raise HTTPException(
            status_code=401,
            detail="Token invalido",
        )

    row = fetchone(
        """
        SELECT
            id,
            username,
            display_name,
            avatar_color,
            avatar_image,
            bio,
            status
        FROM users
        WHERE id = %s
        """,
        (payload["sub"],),
    )

    if not row:
        raise HTTPException(
            status_code=404,
            detail="Usuario nao encontrado",
        )

    return dict(row)
