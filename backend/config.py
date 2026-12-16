from pathlib import Path
import os

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("SCANNER_DATA_DIR", ROOT / "data"))
DB_PATH = Path(os.getenv("SCANNER_DB_PATH", DATA_DIR / "scanner.sqlite3"))
HISTORY_DIR = Path(os.getenv("SCANNER_HISTORY_DIR", DATA_DIR / "historical"))
HISTORY_BATCH_SIZE = int(os.getenv("SCANNER_HISTORY_BATCH_SIZE", "10"))
HISTORY_BATCH_PAUSE = float(os.getenv("SCANNER_HISTORY_BATCH_PAUSE_SECONDS", "1"))
HISTORY_DEFAULT_YEARS = int(os.getenv("SCANNER_HISTORY_YEARS", "1"))
UNIVERSE_PATH = Path(os.getenv("SCANNER_UNIVERSE_PATH", DATA_DIR / "universe.csv"))
UNIVERSE_SOURCE_URL = os.getenv("SCANNER_UNIVERSE_SOURCE_URL", "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv")
UNIVERSE_FALLBACK_PATH = Path(os.getenv("SCANNER_UNIVERSE_FALLBACK_CSV", UNIVERSE_PATH))
NIFTY200_SOURCE_URL = os.getenv("SCANNER_NIFTY200_SOURCE_URL", "https://nsearchives.nseindia.com/content/indices/ind_nifty200list.csv")
NIFTY200_FALLBACK_PATH = Path(os.getenv("SCANNER_NIFTY200_FALLBACK_CSV", DATA_DIR / "nifty200.csv"))
CORS_ORIGINS = [x.strip() for x in os.getenv("CORS_ORIGINS", "http://localhost:5173").split(",") if x.strip()]
API_KEY = os.getenv("SCANNER_API_KEY", "")
