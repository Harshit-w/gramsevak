import os
from pathlib import Path
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Load the project .env regardless of the process working directory.
load_dotenv(PROJECT_ROOT / ".env")

# ===============================
# CHROMADB
# ===============================
_chroma_path = Path(os.getenv("CHROMA_DB_PATH", "data/chromadb").strip())
CHROMA_DB_PATH = str(
    _chroma_path if _chroma_path.is_absolute() else PROJECT_ROOT / _chroma_path
)

# Optional: pin a collection when the attached database contains several.
CHROMA_COLLECTION_NAME = os.getenv("CHROMA_COLLECTION_NAME", "").strip()

# Public runtime uses a data-only export; Chroma remains an offline tool.
_scheme_store = Path(os.getenv("SCHEME_STORE_PATH", "data/schemes.sqlite3").strip())
SCHEME_STORE_PATH = str(_scheme_store if _scheme_store.is_absolute() else PROJECT_ROOT / _scheme_store)

# ===============================
# GROQ (LLM)
# ===============================
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b").strip()

# Web Based Assistant web verification. These values are server-side only.
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY", "").strip()


def _bounded_number(name, default, minimum, maximum, convert=float):
    try:
        value = convert(os.getenv(name, str(default)))
        return value if minimum <= value <= maximum else default
    except (TypeError, ValueError):
        return default


TAVILY_TIMEOUT_SECONDS = _bounded_number("TAVILY_TIMEOUT_SECONDS", 4.0, 1, 15)
TAVILY_MAX_RESULTS = _bounded_number("TAVILY_MAX_RESULTS", 4, 3, 5, int)
TAVILY_SEARCH_DEPTH = os.getenv("TAVILY_SEARCH_DEPTH", "fast").strip()
if TAVILY_SEARCH_DEPTH not in {"fast", "ultra-fast", "basic"}:
    TAVILY_SEARCH_DEPTH = "fast"
GENERAL_LLM_TIMEOUT_SECONDS = _bounded_number("GENERAL_LLM_TIMEOUT_SECONDS", 20.0, 2, 60)
GENERAL_MAX_COMPLETION_TOKENS = _bounded_number("GENERAL_MAX_COMPLETION_TOKENS", 2048, 256, 4096, int)

# ===============================
# NEO4J (GRAPH DB)
# ===============================
NEO4J_URI = os.getenv("NEO4J_URI", "").strip()
NEO4J_USER = os.getenv("NEO4J_USER", "").strip()
NEO4J_PASSWORD = os.getenv("NEO4J_PASSWORD", "").strip()

# ===============================
# DEBUG CHECK (WITHOUT SENSITIVE INFO)
# ===============================
print("[OK] Configuration loaded successfully")
print("[OK] CHROMA database path configured")
if GROQ_API_KEY:
    print("[OK] GROQ API key configured")
else:
    print("[WARN] GROQ API key not configured; LLM features will be disabled until set.")
print(f"[OK] Groq model configured: {GROQ_MODEL}")

if all([NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD]):
    print("[OK] Neo4j database connection parameters configured")
else:
    print("[WARN] Neo4j configuration incomplete; graph features will be disabled until configured.")
