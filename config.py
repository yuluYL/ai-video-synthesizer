"""配置模块：读取 .env，检测 ffmpeg/ffprobe。"""
import os
import shutil
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

# 常见 ffmpeg 安装目录（Windows / macOS / Linux）
_COMMON_DIRS = [
    Path("C:/ffmpeg/bin"),
    Path("C:/Program Files/ffmpeg/bin"),
    Path("/usr/local/bin"),
    Path("/opt/homebrew/bin"),
    Path("/usr/bin"),
    Path("/bin"),
]


def _find_binary(env_name: str, exe_name: str):
    """优先 .env 指定路径，其次 PATH，最后常见目录。返回路径字符串或 None。"""
    explicit = os.getenv(env_name, "").strip()
    if explicit:
        p = Path(explicit)
        if p.exists():
            return str(p)
    # PATH
    found = shutil.which(exe_name)
    if found:
        return found
    # 常见目录（包含 .exe 变体）
    candidates = [exe_name]
    if os.name == "nt":
        candidates = [exe_name + ".exe"]
    for d in _COMMON_DIRS:
        for c in candidates:
            p = d / c
            if p.exists():
                return str(p)
    return None


FFMPEG = _find_binary("FFMPEG_PATH", "ffmpeg")
FFPROBE = _find_binary("FFPROBE_PATH", "ffprobe")


def ffmpeg_available() -> bool:
    return bool(FFMPEG) and bool(FFPROBE)


class Config:
    MODEL_BASE_URL = os.getenv("MODEL_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    MODEL_API_KEY = os.getenv("MODEL_API_KEY", "")
    MODEL_NAME = os.getenv("MODEL_NAME", "gpt-4o-mini")
    EDGE_TTS_VOICE = os.getenv("EDGE_TTS_VOICE", "zh-CN-XiaoxiaoNeural")
    EDGE_TTS_RATE = os.getenv("EDGE_TTS_RATE", "+0%")
    EDGE_TTS_VOLUME = os.getenv("EDGE_TTS_VOLUME", "+0%")

    OUTPUT_DIR = BASE_DIR / "output"

    # 可用镜头模板（不含致谢页，结尾镜头按文案末尾句用正文模板制作）
    SHOT_TYPES = ["title", "kenburns", "infocard", "closeup"]

    # 输出视频参数
    FPS = 30
    WIDTH = 1920
    HEIGHT = 1080
    MIN_SHOT_SECONDS = 1.5


def ensure_output_dir():
    Config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
