"""Configuration settings for MediSync AI platform."""

from pathlib import Path
import os

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
STATIC_DIR = Path(__file__).resolve().parent / "static"
DB_PATH = Path(os.environ.get("MEDISYNC_DB_PATH", str(DATA_DIR / "medisync.db")))

DEFAULT_HOST = os.environ.get("MEDISYNC_HOST", "127.0.0.1")
DEFAULT_PORT = int(os.environ.get("MEDISYNC_PORT", "8090"))

# Intelligence thresholds
STOCKOUT_CRITICAL_DAYS = 5
STOCKOUT_HIGH_DAYS = 10
STOCKOUT_MODERATE_DAYS = 18

EXPIRY_URGENT_DAYS = 15
EXPIRY_AT_RISK_DAYS = 35
EXPIRY_WATCH_DAYS = 60

DONOR_MIN_SAFETY_DAYS = 14
MIN_REMAINING_SHELF_LIFE_AFTER_TRANSIT_DAYS = 7
SERVICE_LEVEL_Z = 1.65  # ~95% service level for safety stock

# Optional Gemini API integration for natural-language executive reasoning
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
