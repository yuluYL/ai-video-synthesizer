"""流程编排：把四步串起来，并提供进度回调（供 SSE 推送）。"""
import logging
import uuid
from pathlib import Path

from config import Config, ensure_output_dir
import llm_client
import tts_service
import renderer

logger = logging.getLogger(__name__)


def _empty(text: str) -> bool:
    return text is None or not text.strip()


def step_polish(raw_text: str, image_paths: list[str], report=None):
    """第 1 步：润色原文为口播分句（不参与截图匹配）。返回 {polished, sentences}。"""
    if _empty(raw_text):
        raise ValueError("请先输入项目介绍文本。")
    if not image_paths:
        raise ValueError("请至少上传 1 张项目截图。")
    logger.info("STEP1 润色开始：原文长度=%d，截图=%d 张", len(raw_text), len(image_paths))
    if report:
        report("正在调用大模型润色文案…")
    result = llm_client.polish_text(raw_text)
    logger.info("STEP1 润色完成：得到润色文案长度=%d",
                len(result.get("polished", "")))
    if report:
        report("润色完成，可预览或替换到输入框")
    return result


def step_shotscript(text: str, matches: list[dict], image_paths: list[str], report=None):
    """第 2 步：依据匹配关系生成分镜脚本。"""
    logger.info("STEP2 分镜开始：文案长度=%d，句子=%d，截图=%d 张",
                len(text), len(matches), len(image_paths))
    if report:
        report("正在调用大模型生成分镜脚本…")
    shots = llm_client.build_shot_script(text, matches, image_paths, len(image_paths))
    logger.info("STEP2 分镜完成：共 %d 个分镜；各镜截图分配=%s",
                len(shots), [s.get("image_index") for s in shots])
    if report:
        report(f"已生成 {len(shots)} 个分镜")
    return shots


def step_tts(shots: list[dict], voice=None, rate=None, volume=None, report=None):
    """第 3 步：逐段生成语音并实测时长。"""
    ensure_output_dir()
    run_dir = Config.OUTPUT_DIR / f"job_{uuid.uuid4().hex[:8]}_tts"
    run_dir.mkdir(parents=True, exist_ok=True)
    logger.info("STEP3 TTS 开始：%d 段配音 → %s", len(shots), run_dir)
    for i, s in enumerate(shots, start=1):
        if report:
            report(f"生成语音 {i}/{len(shots)} …")
        tts_service.synthesize_all([s], run_dir, voice, rate, volume)
    return run_dir


def step_render(shots, image_paths, work_dir: Path, report=None, width=None, height=None) -> Path:
    """第 4 步：渲染画面 + 合成最终视频。分镜按顺序逐个成片，逐镜给进度。"""
    logger.info("STEP4 合成开始：%d 个分镜 → work_dir=%s", len(shots), work_dir)
    if report:
        report("拼接最终视频…")
    out = Config.OUTPUT_DIR / f"final_{uuid.uuid4().hex[:8]}.mp4"
    renderer.compose_video(shots, image_paths, work_dir, out, report, width, height)
    if report:
        report("合成完成")
    logger.info("STEP4 合成完成：%s", out.name)
    return out
