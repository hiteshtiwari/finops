import os
from pathlib import Path

from dotenv import load_dotenv

# APP_DIR is the folder that contains the `finops` package: backend/ in a checkout, /app in the
# container image, the site root in a Web App zip deploy. ROOT is the repository root in a checkout
# (the base for the default relative DB path and the .env file); elsewhere set DB_PATH explicitly.
APP_DIR = Path(__file__).resolve().parents[1]
ROOT = APP_DIR.parent
load_dotenv(ROOT / ".env")
load_dotenv(APP_DIR / ".env")


def _list(name: str) -> list[str]:
    return [x.strip() for x in os.getenv(name, "").split(",") if x.strip()]


AZURE_TENANT_ID = os.getenv("AZURE_TENANT_ID", "")
AZURE_CLIENT_ID = os.getenv("AZURE_CLIENT_ID", "")
AZURE_CLIENT_SECRET = os.getenv("AZURE_CLIENT_SECRET", "")
SUBSCRIPTION_IDS = _list("AZURE_SUBSCRIPTION_IDS")

TAG_VERTICAL = os.getenv("TAG_VERTICAL", "vertical")
TAG_TENANT = os.getenv("TAG_TENANT", "tenant")

EXPORT_BLOB_CONNECTION_STRING = os.getenv("EXPORT_BLOB_CONNECTION_STRING", "")
EXPORT_BLOB_CONTAINER = os.getenv("EXPORT_BLOB_CONTAINER", "")
EXPORT_LOCAL_DIR = os.getenv("EXPORT_LOCAL_DIR", "")

HIKE_MIN_PCT = float(os.getenv("HIKE_MIN_PCT", "20"))
HIKE_MIN_ABS = float(os.getenv("HIKE_MIN_ABS", "50"))  # in billing (local) currency
HIKE_MIN_ABS_USD = float(os.getenv("HIKE_MIN_ABS_USD", "50"))

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
AGENT_MODEL = os.getenv("AGENT_MODEL", "claude-sonnet-5-5")

DB_PATH = Path(os.getenv("DB_PATH", "data/finops.db"))
if not DB_PATH.is_absolute():
    DB_PATH = ROOT / DB_PATH

UNASSIGNED = "Unassigned"


def _flag(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


# --- Runtime / production settings ---
APP_ENV = os.getenv("APP_ENV", "development").lower()          # "production" enforces authentication
APP_USERNAME = os.getenv("APP_USERNAME", "finops")
APP_PASSWORD = os.getenv("APP_PASSWORD", "")                    # HTTP Basic auth for UI + API; empty = off
AUTH_DISABLED = _flag("AUTH_DISABLED")                          # explicit opt-out, e.g. behind App Service Easy Auth
ALLOWED_ORIGINS = _list("ALLOWED_ORIGINS") or ["http://localhost:5173", "http://127.0.0.1:5173"]
HOST = os.getenv("HOST", "127.0.0.1")
PORT = int(os.getenv("PORT", "8000"))
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

# Built-in daily ingest (for hosts without Task Scheduler/cron, e.g. containers and Web Apps).
SCHEDULER_ENABLED = _flag("SCHEDULER_ENABLED")
SCHEDULE_UTC = os.getenv("SCHEDULE_UTC", "08:30")               # HH:MM UTC; 08:30 UTC = 14:00 IST
BACKUP_DIR = os.getenv("BACKUP_DIR", "")                        # if set, back up the DB after each ingest
BACKUP_KEEP = int(os.getenv("BACKUP_KEEP", "7"))


def _static_dir() -> Path | None:
    explicit = os.getenv("STATIC_DIR")
    for p in ([Path(explicit)] if explicit else [APP_DIR / "static", ROOT / "frontend" / "dist"]):
        if (p / "index.html").is_file():
            return p
    return None


STATIC_DIR = _static_dir()
