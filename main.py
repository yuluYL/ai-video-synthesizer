"""AI 视频合成 - FastAPI 单进程入口。
托管前端页面 + 提供四步 API。
"""
import json
import logging
import uuid
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import pipeline
from config import Config, FFPROBE, FFMPEG, ensure_output_dir, ffmpeg_available

# 让各模块的 logger 输出到控制台（用于排查 LLM 返回、解析等）
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
log = logging.getLogger("main")

app = FastAPI(title="AI 视频合成")

# 内存作业存储：session_id -> {images:[path], shots:[...]}
JOBS: dict[str, dict] = {}

# 挂载静态前端
_STATIC = Path(__file__).resolve().parent / "app"
app.mount("/static", StaticFiles(directory=str(_STATIC)), name="static")


@app.get("/")
def index():
    return FileResponse(str(_STATIC / "index.html"))


@app.get("/api/config-state")
def config_state():
    return {
        "ffmpeg": ffmpeg_available(),
        "ffmpeg_path": FFMPEG,
        "ffprobe_path": FFPROBE,
        "model_configured": bool(Config.MODEL_API_KEY),
        "model_base_url": Config.MODEL_BASE_URL,
        "model_name": Config.MODEL_NAME,
        "voice": Config.EDGE_TTS_VOICE,
        "shot_types": Config.SHOT_TYPES,
    }


def _get_job(session: str) -> dict:
    """获取会话。优先内存；若内存缺失（如服务器曾重启），尝试从磁盘恢复。"""
    if not session:
        raise HTTPException(400, "会话不存在或已过期，请重新开始。")
    job = JOBS.get(session)
    if job:
        return job
    # 磁盘恢复：该会话的上传图片目录存在则重建
    img_dir = Config.OUTPUT_DIR / "uploads" / session
    if img_dir.exists():
        paths = [str(p) for p in sorted(img_dir.iterdir()) if p.is_file()]
        if paths:
            job = {"images": paths, "polished": "", "sentences": [], "shots": None}
            JOBS[session] = job
            return job
    raise HTTPException(400, "会话不存在或已过期，请重新开始。")


# ---------------------------------------------------------------
# 上传图片（供"跳过润色"等场景单独上传）
# ---------------------------------------------------------------
@app.post("/api/upload-images")
async def api_upload_images(session: str = Form(""), files: list[UploadFile] = File(default=[])):
    ensure_output_dir()
    log.info("[API] upload-images: 收到 %d 张图, session=%r", len(files), session)
    if not files:
        raise HTTPException(400, "请至少上传 1 张截图")
    if not session:
        session = uuid.uuid4().hex[:12]
    img_dir = Config.OUTPUT_DIR / "uploads" / session
    img_dir.mkdir(parents=True, exist_ok=True)
    for old in img_dir.glob("*"):
        old.unlink()
    paths = []
    for f in files:
        if not f.filename:
            continue
        ext = Path(f.filename).suffix or ".png"
        dest = img_dir / f"img_{len(paths)}{ext}"
        dest.write_bytes(await f.read())
        paths.append(str(dest))
    JOBS[session] = {"images": paths, "polished": "", "sentences": [], "shots": None}
    log.info("[API] upload-images 完成: session=%s, 保存 %d 张图", session, len(paths))
    return {"session": session, "images": [Path(p).name for p in paths]}


# ---------------------------------------------------------------
# 第 1 步：润色 + 文本↔截图匹配
# ---------------------------------------------------------------
@app.post("/api/polish")
async def api_polish(
    session: str = Form(""),
    text: str = Form(""),
    files: list[UploadFile] = File(default=[]),
):
    ensure_output_dir()
    if not session:
        session = uuid.uuid4().hex[:12]
    log.info("[API] polish: 开始. session=%r, 文本长度=%d, 收到截图=%d", session, len(text), len(files))

    img_dir = Config.OUTPUT_DIR / "uploads" / session
    paths: list[str] = []
    if files:
        # 本次带了图片 → 覆盖重传该会话的图片
        img_dir.mkdir(parents=True, exist_ok=True)
        for old in img_dir.glob("*"):
            old.unlink()
        for f in files:
            if not f.filename:
                continue
            ext = Path(f.filename).suffix or ".png"
            # 避免路径穿越
            name = f"img_{len(paths)}{ext}"
            dest = img_dir / name
            dest.write_bytes(await f.read())
            paths.append(str(dest))
    else:
        # 未带图片（如"重新润色"，图早已在会话里）→ 复用已有图片；
        # 润色本身只依赖文字，无需重新上传图片。
        if img_dir.exists():
            paths = [str(p) for p in sorted(img_dir.iterdir()) if p.is_file()]
        if not paths:
            raise HTTPException(400, "请至少上传 1 张截图")

    def report(msg):
        pass  # 首步同步返回，不推进度

    try:
        result = pipeline.step_polish(text, paths, report)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        log.exception("润色失败：%s", e)
        raise HTTPException(500, f"润色失败：{e}")

    JOBS[session] = {"images": paths, "polished": result["polished"],
                     "sentences": [], "shots": None}
    log.info("[API] polish 完成: session=%s, 润色文案长度=%d",
             session, len(result.get("polished", "")))
    return {"session": session, "images": [Path(p).name for p in paths],
            "polished": result["polished"]}


# ---------------------------------------------------------------
# 第 2 步：生成分镜脚本
# ---------------------------------------------------------------
@app.post("/api/shotscript")
async def api_shotscript(session: str = Form(""), text: str = Form(""), sentences: str = Form("[]")):
    job = _get_job(session)
    try:
        matches = json.loads(sentences)
    except json.JSONDecodeError:
        matches = job.get("sentences", [])
    log.info("[API] shotscript: 开始. session=%r, 传入句子=%d, 文本长度=%d",
             session, len(matches), len(text))
    if not matches:
        raise HTTPException(400, "缺少润色后的分句数据，请先完成第 1 步。")

    try:
        shots = pipeline.step_shotscript(text or job["polished"], matches, job["images"])
    except Exception as e:
        log.exception("生成分镜失败：%s", e)
        raise HTTPException(500, f"生成分镜失败：{e}")

    job["shots"] = shots
    log.info("[API] shotscript 完成: %d 个分镜", len(shots))
    return {"shots": shots}


# ---------------------------------------------------------------
# 第 3 步：生成语音（逐段 + 实测时长）
# ---------------------------------------------------------------
@app.post("/api/tts")
async def api_tts(session: str = Form(""), shots: str = Form("[]"),
                  voice: str = Form(""), rate: str = Form(""), volume: str = Form("")):
    job = _get_job(session)
    try:
        shots_list = json.loads(shots)
    except json.JSONDecodeError:
        shots_list = job.get("shots", [])
    log.info("[API] tts: 开始. session=%r, 分镜数=%d, voice=%r rate=%r volume=%r",
             session, len(shots_list), voice, rate, volume)
    if not shots_list:
        raise HTTPException(400, "缺少分镜数据，请先完成第 2 步。")

    # 生成到固定 job 目录
    from tts_service import synthesize_all_async
    run_dir = Config.OUTPUT_DIR / "jobs" / session / "audio"
    run_dir.mkdir(parents=True, exist_ok=True)
    try:
        updated = await synthesize_all_async(shots_list, run_dir,
                                             voice or None, rate or None, volume or None)
    except Exception as e:
        log.exception("语音生成失败：%s", e)
        raise HTTPException(500, f"语音生成失败：{e}")

    job["shots"] = updated
    total_dur = sum((s.get("duration") or 0) for s in updated)
    log.info("[API] tts 完成: %d 段, 总时长≈%.1fs", len(updated), total_dur)
    # 返回每个分镜的可访问 HTTP url（浏览器不能直接播放服务器本地路径）
    audio_urls = {}
    for s in updated:
        ap = s.get("audio_path")
        if ap:
            fname = Path(ap).name
            audio_urls[s["id"]] = f"/audio/{session}/{fname}"
    return {"shots": updated, "audio_urls": audio_urls}


# ---------------------------------------------------------------
# 第 3 步辅助：试听某音色的固定示例（不真正生成配音）
# ---------------------------------------------------------------
_PREVIEW_TEXT = "你好，我是你的 AI 视频助手。这是一段示例音色，方便你听听效果。"


@app.post("/api/tts-preview")
async def api_tts_preview(voice: str = Form(""), rate: str = Form(""), volume: str = Form("")):
    from tts_service import _synthesize_one
    ensure_output_dir()
    preview_dir = Config.OUTPUT_DIR / "preview"
    preview_dir.mkdir(parents=True, exist_ok=True)
    out = preview_dir / f"preview_{uuid.uuid4().hex[:8]}.mp3"
    log.info("[API] tts-preview: 生成音色示例 voice=%r rate=%r volume=%r", voice, rate, volume)
    try:
        # 在 async 上下文里必须直接 await，不能用 asyncio.run
        await _synthesize_one(_PREVIEW_TEXT, out, voice or None, rate or None, volume or None)
    except Exception as e:
        log.exception("音色试听生成失败：%s", e)
        raise HTTPException(500, f"音色试听生成失败：{e}")
    return {"url": f"/preview/{out.name}"}


@app.get("/preview/{name}")
def preview_audio(name: str):
    root = (Config.OUTPUT_DIR / "preview").resolve()
    target = (root / name).resolve()
    if not str(target).startswith(str(root)) or not target.exists():
        raise HTTPException(404, "文件不存在")
    return FileResponse(str(target), media_type="audio/mpeg")


# ---------------------------------------------------------------
# 图片适配校验
# ---------------------------------------------------------------
@app.post("/api/validate-images")
async def api_validate_images(session: str = Form(""), ratio: str = Form("16:9")):
    """校验当前会话的图片是否适配目标画幅，返回校验报告。"""
    job = _get_job(session)
    image_paths = job.get("images", [])
    if not image_paths:
        raise HTTPException(400, "没有上传图片，无法校验。")

    if str(ratio) == "9:16":
        width, height = Config.HEIGHT, Config.WIDTH  # 竖版 1080x1920
    else:
        width, height = Config.WIDTH, Config.HEIGHT  # 横版 1920x1080

    from renderer import validate_images
    report = validate_images(image_paths, width, height)
    log.info("[API] validate-images: session=%s, ratio=%s, ok=%s, summary=%s",
             session, ratio, report["ok"], report["summary"])
    return report


# ---------------------------------------------------------------
# 第 4 步：合成视频
# ---------------------------------------------------------------
@app.post("/api/render")
async def api_render(session: str = Form(""), shots: str = Form("[]"), ratio: str = Form("16:9")):
    job = _get_job(session)
    if not ffmpeg_available():
        raise HTTPException(400, "未检测到 ffmpeg/ffprobe，无法合成。请先安装并配置。")
    try:
        shots_list = json.loads(shots)
    except json.JSONDecodeError:
        shots_list = job.get("shots", [])
    log.info("[API] render: 开始. session=%r, 分镜数=%d, 画幅=%r", session, len(shots_list), ratio)
    if not shots_list:
        raise HTTPException(400, "缺少分镜数据。")

    # 由画幅决定输出分辨率
    if str(ratio) == "9:16":
        width, height = Config.HEIGHT, Config.WIDTH  # 竖版 1080x1920
    else:
        width, height = Config.WIDTH, Config.HEIGHT  # 横版 1920x1080

    work_dir = Config.OUTPUT_DIR / "jobs" / session / "render"
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        out = pipeline.step_render(shots_list, job["images"], work_dir, width=width, height=height)
    except Exception as e:
        log.exception("合成失败：%s", e)
        raise HTTPException(500, f"合成失败：{e}")

    url = f"/download/{out.name}"
    log.info("[API] render 完成: session=%r, 输出=%s (%d 字节)", session, out.name, out.stat().st_size)
    return {"url": url, "filename": out.name, "size": out.stat().st_size}


# ---------------------------------------------------------------
# 下载 / 图片
# ---------------------------------------------------------------
@app.get("/download/{filename}")
def download(filename: str):
    # 限定在 output 目录内
    root = Config.OUTPUT_DIR.resolve()
    target = (root / filename).resolve()
    if not str(target).startswith(str(root)) or not target.exists():
        raise HTTPException(404, "文件不存在")
    return FileResponse(str(target), filename=filename)


@app.get("/images/{session}/{name}")
def image(session: str, name: str):
    root = (Config.OUTPUT_DIR / "uploads" / session).resolve()
    target = (root / name).resolve()
    if not str(target).startswith(str(root)) or not target.exists():
        raise HTTPException(404, "图片不存在")
    return FileResponse(str(target))


@app.get("/audio/{session}/{name}")
def audio(session: str, name: str):
    """返回分镜语音文件（HTTP，供浏览器试听）。"""
    root = (Config.OUTPUT_DIR / "jobs" / session / "audio").resolve()
    target = (root / name).resolve()
    if not str(target).startswith(str(root)) or not target.exists():
        raise HTTPException(404, "音频不存在")
    return FileResponse(str(target), media_type="audio/mpeg")


if __name__ == "__main__":
    import uvicorn
    ensure_output_dir()
    # 关闭热重载：运行中修改文件（如 .env）不会导致服务重启、丢失会话
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=False)
