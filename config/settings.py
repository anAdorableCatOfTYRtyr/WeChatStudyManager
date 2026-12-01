import os
import sys
from pathlib import Path


APP_VERSION = "1.0.0rc5"
SOURCE_ROOT = Path(__file__).resolve().parents[1]
if getattr(sys, "frozen", False):
    PROJECT_ROOT = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "WeChatStudyManager"
else:
    PROJECT_ROOT = SOURCE_ROOT
if os.environ.get("WSM_DATA_HOME"):
    PROJECT_ROOT = Path(os.environ["WSM_DATA_HOME"]).expanduser().resolve()
DEFAULT_INTAKE_DIR = PROJECT_ROOT / "data" / "intake"
GROUP_DATABASE = PROJECT_ROOT / "data" / "groups.sqlite3"
REPORTS_DIR = PROJECT_ROOT / "data" / "reports"
SUPPORTED_EXTENSIONS = frozenset({
    ".pdf", ".docx", ".pptx", ".xlsx", ".txt", ".png", ".jpg", ".jpeg",
})
