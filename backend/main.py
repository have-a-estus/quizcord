
"""
Ponto de entrada do backend modular do Lumina.

- API com PostgreSQL
- Frontend separado
- Arquivos estáticos do backend
- Autenticação e usuários

O disgarai.py original permanece intacto.
"""

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend.config import PROJECT_ROOT, STATIC_DIR
from backend.routes.auth import router as auth_router
from backend.routes.users import router as users_router
from backend.routes.friends import router as friends_router
from backend.routes.messages import router as messages_router
from backend.routes import circles
from backend.realtime import create_socket_app


# ============================================================
# DIRETÓRIOS
# ============================================================

FRONTEND_DIR = PROJECT_ROOT / "frontend"


# ============================================================
# APLICAÇÃO
# ============================================================

app = FastAPI(title="Lumina API")


# ============================================================
# ARQUIVOS ESTÁTICOS
# ============================================================

# Avatares enviados, uploads e recursos antigos.
app.mount(
    "/static",
    StaticFiles(directory=str(STATIC_DIR)),
    name="static",
)

# CSS, JavaScript, alpacas, sons e outros recursos do frontend.
app.mount(
    "/frontend",
    StaticFiles(directory=str(FRONTEND_DIR)),
    name="frontend",
)


# ============================================================
# ROTAS
# ============================================================

app.include_router(auth_router)
app.include_router(users_router)
app.include_router(friends_router)
app.include_router(messages_router)
app.include_router(circles.router)


# ============================================================
# PÁGINA INICIAL
# ============================================================

@app.get("/")
def home():
    return FileResponse(FRONTEND_DIR / "index.html")


# ============================================================
# SOCKET.IO
# IMPORTANTE: DEVE SER A ÚLTIMA LINHA DE CONFIGURAÇÃO
# ============================================================

app = create_socket_app(app)
