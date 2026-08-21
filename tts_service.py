"""语音服务：edge-tts 逐段生成 + ffprobe 实测时长。

这是"时间对齐"的关键：每个分镜的画面/字幕显示时长都由本模块实测的真实音频时长决定，
而非 LLM 预测，从而保证语音、文字、画面天然同轨。
"""
import asyncio
import logging
import subprocess
from pathlib import Path

import edge_tts

from config import Config, FFPROBE, FFMPEG

logger = logging.getLogger(__name__)


def _ffprobe_duration(path: Path) -> float:
    """用 ffprobe 读取音频时长（秒）。"""
    if not FFPROBE:
        raise RuntimeError("未检测到 ffprobe，无法测量语音时长。请安装 ffmpeg。")
    cmd = [
        FFPROBE, "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(path),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        raise RuntimeError(f"ffprobe 无法解析音频时长：{r.stdout} {r.stderr}")


def _norm_adj(value):
    """edge-tts 的 rate/volume 需要带符号前缀（如 +0%、-5%）。
    前端可能传 '0%'、'10%'、'-5%'，这里补上 '+' 号。"""
    if value is None:
        return None
    v = str(value).strip()
    if not v:
        return None
    if v[0] not in "+-":
        v = "+" + v
    return v


async def _synthesize_one(text: str, out_path: Path, voice=None, rate=None, volume=None):
    voice = voice or Config.EDGE_TTS_VOICE
    rate = _norm_adj(rate or Config.EDGE_TTS_RATE)
    volume = _norm_adj(volume or Config.EDGE_TTS_VOLUME)
    communicate = edge_tts.Communicate(text, voice=voice, rate=rate, volume=volume)
    await communicate.save(str(out_path))


def synthesize_shot(text: str, out_path: Path, voice=None, rate=None, volume=None) -> float:
    """为单个分镜生成语音，返回时长（秒）。同步版本，供非异步环境（CLI/测试）使用。"""
    asyncio.run(_synthesize_one(text, out_path, voice, rate, volume))
    return _ffprobe_duration(out_path)


def synthesize_all(shots: list[dict], out_dir: Path,
                   voice=None, rate=None, volume=None) -> list[dict]:
    """顺序为每个分镜生成语音，写入 audio_path 与 duration（含最小时长兜底）。
    同步版本：返回更新后的 shots 列表。
    """
    return asyncio.run(synthesize_all_async(shots, out_dir, voice, rate, volume))


def _trim_edge_silence(path: Path) -> None:
    """剪掉音频首/尾的静音段，避免逐段拼接时停顿拖沓。

    edge-tts 每段都会自带一点前后静音，连续拼接时上一段尾静音 + 下一段头静音
    叠起来会显得节奏拖沓。用 ffmpeg silenceremove 剪掉两侧静音后原地覆盖。
    失败时静默保留原文件（不强求）。
    """
    if not FFMPEG:
        return
    tmp = path.with_name(path.stem + "_trim" + path.suffix)
    af = (
        "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05,"
        "areverse,"
        "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05,"
        "areverse"
    )
    cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
           "-i", str(path), "-af", af,
           "-c:a", "libmp3lame", "-q:a", "2", str(tmp)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
        path.unlink(missing_ok=True)
        tmp.rename(path)
    else:
        tmp.unlink(missing_ok=True)


async def synthesize_all_async(shots: list[dict], out_dir: Path,
                               voice=None, rate=None, volume=None) -> list[dict]:
    """异步版本：供 FastAPI 异步接口直接 await，避免在事件循环内调用 asyncio.run。"""
    logger.info("TTS 开始：%d 段，voice=%s rate=%s volume=%s → %s",
                len(shots), voice or Config.EDGE_TTS_VOICE, rate, volume, out_dir)
    for i, s in enumerate(shots, start=1):
        fname = f"shot_{s['id']:02d}.mp3"
        ap = out_dir / fname
        logger.info("TTS 第 %d/%d 段（id=%s）生成中…", i, len(shots), s["id"])
        await _synthesize_one(s["text"], ap, voice, rate, volume)
        _trim_edge_silence(ap)
        dur = _ffprobe_duration(ap)
        dur = max(dur, Config.MIN_SHOT_SECONDS)
        s["audio_path"] = str(ap)
        s["duration"] = round(dur, 2)
        logger.info("TTS 第 %d 段完成：时长 %.2fs，文本=%r", i, dur, s["text"][:40])
    return shots
