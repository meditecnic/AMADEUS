import os
from pathlib import Path
import re
from dotenv import load_dotenv
from app.db import get_data_root

# Resolve paths
backend_dir = Path(__file__).resolve().parent.parent
env_path = backend_dir / ".env"
# Isolated runtimes set PYTHON_DOTENV_DISABLED before importing this module.
# The flag is checked here so config import cannot scrub or inherit a real .env.
_DOTENV_DISABLED = os.environ.get("PYTHON_DOTENV_DISABLED", "").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
if not _DOTENV_DISABLED:
    load_dotenv(dotenv_path=env_path)

# Load variables
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-flash")
SOVITS_URL = os.getenv("SOVITS_URL", "http://127.0.0.1:9880").rstrip("/")
_frontend_port = os.getenv("AMADEUS_FRONTEND_PORT", "1420")
if not re.fullmatch(r"\d+", _frontend_port, flags=re.ASCII) or not 1 <= int(_frontend_port) <= 65535:
    raise ValueError("AMADEUS_FRONTEND_PORT must be an integer between 1 and 65535")
FRONTEND_PORT = int(_frontend_port)
ASSETS_DIR = Path(os.getenv("ASSETS_DIR", str(backend_dir.parent / "desktop" / "public" / "assets")))
# The most one request may carry: a 50-page document and the talk about it. A model whose window is not
# known gets the smaller one only after it has refused a request above it.
REQUEST_INPUT_BUDGET = int(os.getenv("REQUEST_INPUT_BUDGET", "128000"))
SMALL_WINDOW_INPUT_BUDGET = 32000
# Past the first size the older part of a conversation becomes a summary, down to the second.
HISTORY_COMPRESS_TOKENS = int(os.getenv("HISTORY_COMPRESS_TOKENS", "16000"))
HISTORY_KEEP_TOKENS = 8000
# How long a model that turned tools down is asked without them before they are offered again.
TOOLS_REFUSED_SECONDS = 3600

PROMPTS_DIR = backend_dir / "prompts"
CHARACTERS_DIR = backend_dir / "characters"

# Memory and prompt compiler invariants
EMBEDDING_MODEL = "jinaai/jina-embeddings-v5-text-nano-retrieval"
EMBEDDING_DIMENSION = 768
PROMPT_INPUT_BUDGET = int(os.getenv("AMADEUS_PROMPT_INPUT_BUDGET", "18000"))
PROMPT_OUTPUT_RESERVE = int(os.getenv("AMADEUS_PROMPT_OUTPUT_RESERVE", "2000"))

# Voice endpoint defaults
VAD_SILENCE_MS = int(os.getenv("AMADEUS_VAD_SILENCE_MS", "600"))
VAD_MIN_SPEECH_MS = int(os.getenv("AMADEUS_VAD_MIN_SPEECH_MS", "250"))
VAD_SPEECH_PAD_MS = int(os.getenv("AMADEUS_VAD_SPEECH_PAD_MS", "120"))
VAD_MAX_UTTERANCE_S = int(os.getenv("AMADEUS_VAD_MAX_UTTERANCE_S", "30"))
VAD_THRESHOLD = float(os.getenv("AMADEUS_VAD_THRESHOLD", "0.5"))

if not 300 <= VAD_SILENCE_MS <= 2000:
    raise ValueError("AMADEUS_VAD_SILENCE_MS must be between 300 and 2000")

# A source run that names no data directory stops here, before it can reach the user's own.
get_data_root()

# TTS timeout (seconds)
TTS_TIMEOUT = float(os.getenv("AMADEUS_TTS_TIMEOUT", "60.0"))
