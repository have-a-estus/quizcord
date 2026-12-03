
"""
Configuração central do LuminaChat.

Centraliza diretórios, conexão PostgreSQL,
caminhos SQLite legados e autenticação JWT.
"""

import os
import warnings
from pathlib import Path

from dotenv import load_dotenv


# ============================================================
# DIRETÓRIOS E ARQUIVO .ENV
# ============================================================

BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent

# Carrega o .env da raiz: F:\A\Lumina\.env
load_dotenv(PROJECT_ROOT / ".env")

STATIC_DIR = BASE_DIR / "static"
UPLOAD_DIR = STATIC_DIR / "uploads"
AVATAR_DIR = STATIC_DIR / "avatars"
DOWNLOAD_DIR = STATIC_DIR / "download"

# Cria os diretórios caso não existam
for directory in (UPLOAD_DIR, AVATAR_DIR, DOWNLOAD_DIR):
    directory.mkdir(parents=True, exist_ok=True)


# ============================================================
# SQLITE LEGADO
# ============================================================

# Mantidos temporariamente para as partes do disgarai.py
# que ainda não foram migradas para PostgreSQL.

USERS_DB = str(BASE_DIR / "quizcord_users.db")
CIRCLES_DB = str(BASE_DIR / "quizcord_circles.db")
MESSAGES_DB = str(BASE_DIR / "quizcord_messages.db")


# ============================================================
# POSTGRESQL
# ============================================================

# Utiliza as mesmas variáveis do .env que já foram
# usadas na migração dos bancos SQLite.

DB_HOST = os.getenv("DB_HOST", "127.0.0.1")
DB_PORT = int(os.getenv("DB_PORT", "5432"))
DB_NAME = os.getenv("DB_NAME", "lumina_dev")
DB_USER = os.getenv("DB_USER", "lumina_app")
DB_PASSWORD = os.getenv("DB_PASSWORD")

if not DB_PASSWORD:
    raise RuntimeError(
        "DB_PASSWORD não encontrada. "
        "Verifique o arquivo .env na raiz do projeto."
    )

# Importado por backend/database/connection.py
DB_CONFIG = {
    "host": DB_HOST,
    "port": DB_PORT,
    "dbname": DB_NAME,
    "user": DB_USER,
    "password": DB_PASSWORD,
    "connect_timeout": 10,
}


# ============================================================
# JWT / AUTENTICAÇÃO
# ============================================================

SECRET_KEY = os.getenv("LUMINA_SECRET_KEY")

if not SECRET_KEY:
    warnings.warn(
        "LUMINA_SECRET_KEY não definida! "
        "Usando chave de desenvolvimento. "
        "Configure uma chave segura antes da produção."
    )
    SECRET_KEY = "quizcord-secret-key-mude-em-producao"

ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_DAYS = 7
