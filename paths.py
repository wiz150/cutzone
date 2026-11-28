"""Lokasi lintas platform untuk CutZone."""
import os
import shutil
import sys

WIN = sys.platform == "win32"
APP = "CutZone"

if WIN:
    DATA_DIR = os.path.join(os.environ.get("APPDATA",
                                           os.path.expanduser("~")), APP)
else:
    DATA_DIR = os.path.expanduser("~/cutzone")
os.makedirs(DATA_DIR, exist_ok=True)

THUMB_DIR = os.path.join(DATA_DIR, "thumbs")
MODELS_DIR = os.path.join(DATA_DIR, "models")
PROJECT_FILE = os.path.join(DATA_DIR, "project.json")
SHORTCUT_FILE = os.path.join(DATA_DIR, "shortcuts.json")
TEMPLATE_DIR = os.path.join(DATA_DIR, "templates")
RECENT_FILE = os.path.join(DATA_DIR, "recent.json")
QUEUE_FILE = os.path.join(DATA_DIR, "queue.json")
for folder in (THUMB_DIR, MODELS_DIR, TEMPLATE_DIR):
    os.makedirs(folder, exist_ok=True)


def find_bin(name):
    exe = name + (".exe" if WIN else "")
    local = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "bin", exe)
    if os.path.isfile(local):
        return local
    return shutil.which(name) or name


FF = find_bin("ffmpeg")
FP = find_bin("ffprobe")

if WIN:
    windir = os.environ.get("WINDIR", r"C:\Windows")
    fonts = os.path.join(windir, "Fonts")
    FONT = os.path.join(fonts, "arial.ttf").replace("\\", "/")
    FONTS = {
        "Arial": FONT,
        "Segoe UI": os.path.join(fonts, "segoeui.ttf").replace("\\", "/"),
        "Consolas": os.path.join(fonts, "consola.ttf").replace("\\", "/"),
    }
else:
    FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    FONTS = {
        "DejaVu Sans": FONT,
        "DejaVu Serif": "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
        "DejaVu Mono": "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    }
