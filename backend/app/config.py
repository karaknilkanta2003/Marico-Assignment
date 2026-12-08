"""Central configuration: paths, environment variables and business constants."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_DIR = BACKEND_DIR.parent

load_dotenv(BACKEND_DIR / ".env")


def _path_from_env(name: str, default: Path) -> Path:
    value = os.getenv(name)
    if not value:
        return default
    path = Path(value)
    return path if path.is_absolute() else (BACKEND_DIR / path).resolve()


# --- Paths -----------------------------------------------------------------
EXCEL_PATH = _path_from_env("EXCEL_PATH", PROJECT_DIR / "Marico_Synthetic_Data.xlsx")
DB_PATH = _path_from_env("DB_PATH", BACKEND_DIR / "data" / "marico.db")
OUTPUTS_DIR = BACKEND_DIR / "outputs"
DOCS_DIR = PROJECT_DIR / "docs"

# --- Gemini (used from Phase 4) -------------------------------------------
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_LIVE_MODEL = os.getenv("GEMINI_LIVE_MODEL", "")
GEMINI_TEXT_MODEL = os.getenv("GEMINI_TEXT_MODEL", "")      # text chat mode (terminal development)
GEMINI_VOICE = os.getenv("GEMINI_VOICE", "")                # optional prebuilt voice name
# Native-audio models detect the language themselves; set to 1 to force the retailer's language code.
GEMINI_SET_LANGUAGE_CODE = os.getenv("GEMINI_SET_LANGUAGE_CODE", "0").strip().lower() in {"1", "true", "yes"}

# --- Call reliability --------------------------------------------------------
SILENCE_TIMEOUT_S = float(os.getenv("SILENCE_TIMEOUT_S", "10"))        # retailer silent after the agent spoke
TYPED_SILENCE_TIMEOUT_S = float(os.getenv("TYPED_SILENCE_TIMEOUT_S", "90"))  # typed modes: people type slowly
AGENT_TURN_TIMEOUT_S = float(os.getenv("AGENT_TURN_TIMEOUT_S", "30"))  # one typed-mode agent reply

# --- Business constants ----------------------------------------------------
# Stock status thresholds inferred from the data (verified by the loader):
#   0 units -> Out of stock, 1..15 -> Low stock, >=16 -> Available
LOW_STOCK_MAX_UNITS = 15

CURRENCY = "INR"

# Retailer preferred language -> BCP-47 code for Gemini Live speech config.
LANGUAGE_CODES = {
    "Hindi": "hi-IN",
    "English": "en-IN",
    "Tamil": "ta-IN",
    "Telugu": "te-IN",
    "Kannada": "kn-IN",
    "Malayalam": "ml-IN",
    "Marathi": "mr-IN",
    "Gujarati": "gu-IN",
    "Bengali": "bn-IN",
    "Odia": "or-IN",
    "Assamese": "as-IN",
}
