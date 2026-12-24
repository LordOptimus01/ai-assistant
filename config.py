import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

# Paths (portable default for anyone cloning the repo; uses D:\Projects if set in .env)
PROJECTS_DIR = Path(os.getenv("JARVIS_PROJECTS_DIR", str(Path.home() / "JarvisWorkspace"))).expanduser()
BUILDS_DIR = PROJECTS_DIR / "JarvisBuilds"
STUDY_DIR = PROJECTS_DIR / "JarvisStudy"
LOG_FILE = BASE_DIR / "jarvis.log"
ICON_PATH = BASE_DIR / "jarvis.ico"

# Gemini Models
LIVE_MODEL = os.getenv("JARVIS_LIVE_MODEL", "gemini-4-live")
FAST_MODEL = os.getenv("JARVIS_FAST_MODEL", "gemini-3.8-flash")
FALLBACK_MODEL = os.getenv("JARVIS_FALLBACK_MODEL", "gemini-3.5-flash-lite")

# Voice & HUD
VOICE_NAME = os.getenv("JARVIS_VOICE", "Charon")
HUD_HOST = os.getenv("JARVIS_HUD_HOST", "127.0.0.1")
HUD_PORT = int(os.getenv("JARVIS_HUD_PORT", "8765"))