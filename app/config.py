import os
from pathlib import Path

from dotenv import load_dotenv

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"
load_dotenv(ENV_FILE, override=False, interpolate=False, encoding="utf-8-sig")

DATA = Path(os.getenv("DATA_DIR", "data")).resolve()
ZONE = os.getenv("APP_TIMEZONE", "Asia/Shanghai")
