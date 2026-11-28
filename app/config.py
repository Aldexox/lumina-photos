import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("LUMINA_DATA_DIR", str(BASE_DIR / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = Path(os.getenv("LUMINA_DB_PATH", str(DATA_DIR / "lumina.db")))
LOCAL_STORAGE_DIR = DATA_DIR / "local_storage"

# 50 GB lifetime quota per user (in bytes)
QUOTA_BYTES = int(os.getenv("LUMINA_QUOTA_BYTES", str(50 * 1024 * 1024 * 1024)))

# Persistent secret for signing auth tokens and OTP hashes
_SECRET_FILE = DATA_DIR / ".secret_key"
if os.getenv("LUMINA_SECRET_KEY"):
    SECRET_KEY = os.environ["LUMINA_SECRET_KEY"]
elif _SECRET_FILE.exists():
    SECRET_KEY = _SECRET_FILE.read_text(encoding="utf-8").strip()
else:
    SECRET_KEY = secrets.token_hex(32)
    _SECRET_FILE.write_text(SECRET_KEY, encoding="utf-8")

TOKEN_TTL_SECONDS = 60 * 60 * 24 * 30  # 30 days
OTP_TTL_SECONDS = 300  # 5 minutes

# Optional system-wide S3-compatible cloud storage
SYSTEM_S3_ENDPOINT = os.getenv("S3_ENDPOINT_URL", "").strip()
SYSTEM_S3_BUCKET = os.getenv("S3_BUCKET", "").strip()
SYSTEM_S3_ACCESS_KEY = os.getenv("S3_ACCESS_KEY_ID", "").strip()
SYSTEM_S3_SECRET_KEY = os.getenv("S3_SECRET_ACCESS_KEY", "").strip()
SYSTEM_S3_REGION = os.getenv("S3_REGION", "auto").strip() or "auto"

# Optional Email (SMTP) OTP delivery
SMTP_HOST = os.getenv("SMTP_HOST", "").strip()
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "").strip()
SMTP_PASS = os.getenv("SMTP_PASS", "").strip()
SMTP_FROM = os.getenv("SMTP_FROM", SMTP_USER or "noreply@luminaphotos.local").strip()

# Optional SMS (Twilio) OTP delivery
TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID", "").strip()
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "").strip()
TWILIO_FROM_NUMBER = os.getenv("TWILIO_FROM_NUMBER", "").strip()
