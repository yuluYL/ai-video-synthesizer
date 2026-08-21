"""大模型客户端：OpenAI 兼容多模态接口。

两个核心调用：
1. polish_text(text) -> 仅润色原文为口播分句（不参与截图匹配）
2. build_shot_script(text, matches, images) -> 生成分镜脚本 shots[]（含截图↔分镜配对）
"""
import json
import logging

from openai import OpenAI
from config import Config

logger = logging.getLogger(__name__)


def _client():
    if not Config.MODEL_API_KEY:
        raise RuntimeError("未配置 MODEL_API_KEY，请在 .env 中填写大模型 API Key。")
    return OpenAI(base_url=Config.MODEL_BASE_URL, api_key=Config.MODEL_API_KEY)


def _image_urls(image_paths):
    """把本地图片路径转成 data URL 列表（image_paths: list[str]）。"""
    import base64
    import mimetypes
    urls = []
    for p in image_paths:
        mime = mimetypes.guess_type(p)[0] or "image/png"
        with open(p, "rb") as f:
            b64 = base64.b64encode(f.read()).decode()
        urls.append(f"data:{mime};base64,{b64}")
    return urls


def _unwrap(obj):
    """解开 {id,type,content:"<json>"} / {"content":"<json>"} 这类包装。

    部分接口会将真正的结果 JSON 作为某个字段的"字符串"返回（最常见是 content），
    此时直接把字符串里的对象/数组解出来作为结果。
    """
    if not isinstance(obj, dict):
        return obj
    # 本身就是目标结构（直接含 result 字段），无需解包
    if any(k in obj for k in ("shots", "script", "sentences", "polished")):
        return obj
    for v in obj.values():
        if isinstance(v, str) and v.strip()[:1] in ("{", "["):
            try:
                p = json.loads(v)
            except Exception:
                continue
            if isinstance(p, dict):
                if any(k in p for k in ("shots", "script", "sentences", "polished")):
                    return _unwrap(p)
            elif isinstance(p, list):
                return p
    return obj


def _loads_loose(raw: str):
    """从模型返回中尽量提取一段合法 JSON。

    容忍常见脏输出：Markdown 代码围栏（```json ... ```）、JSON 前后夹带说明文字、
    合法 JSON 后跟多余尾随内容（"Extra data"）、或结果被包在 {content:"<json>"} 里。
    """
    if not raw or not raw.strip():
        raise ValueError("大模型返回为空，请重试。")
    text = raw.strip()

    try:
        return _unwrap(json.loads(text))
    except json.JSONDecodeError:
        pass

    # 直接解析失败：记录原始响应，便于排查（内容可能被截断日志）
    logger.debug("JSON 直接解析失败，原始响应前 500 字符：%r", raw[:500])
    try:
        # 去掉 Markdown 代码围栏
        if text.startswith("```"):
            end = text.find("```", 3)
            if end != -1:
                body = text[3:end]
                if body.lstrip().lower().startswith("json"):
                    body = body.lstrip()[4:]
                text = body.strip()
        try:
            return _unwrap(json.loads(text))
        except json.JSONDecodeError:
            pass
        # 定位首个 { 或 [，按括号配平截取（容忍前后缀文字与尾随内容）
        for opener, closer in (("{", "}"), ("[", "]")):
            start = text.find(opener)
            if start == -1:
                continue
            depth = 0
            in_str = False
            esc = False
            for i in range(start, len(text)):
                ch = text[i]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                    continue
                if ch == '"':
                    in_str = True
                elif ch == opener:
                    depth += 1
                elif ch == closer:
                    depth -= 1
                    if depth == 0:
                        try:
                            return _unwrap(json.loads(text[start:i + 1]))
                        except json.JSONDecodeError:
                            break
    except Exception:
        logger.exception("JSON 提取过程中发生异常")
    raise ValueError(
        "模型未返回有效 JSON，请重试或检查模型配置。开头内容："
        + repr(raw[:120])
    )


# ---------------------------------------------------------------
# 第 1 步：润色原文（仅文字，不涉及截图匹配）
# ---------------------------------------------------------------
def polish_text(raw_text: str) -> dict:
    """仅把原文润色成一段"抖音口播文案"（不做分镜/匹配）。

    返回 {"polished": str}——即润色后的完整口播文案。分句与截图配对
    统一放到第 2 步（build_shot_script）完成，避免多模态请求过大。
    """
    prompt = f"""你是一个抖音口播文案写手。请根据下面的项目介绍，写一篇**可直接配音**的抖音口播文案。记住：抖音用户滑动极快，开头 3 秒若不能抓住人就会被划走，你的文案要让人产生"我得看看"的冲动。

【必须逐条遵守的规则】
1. 全篇口语化、像朋友聊天：用短句，一句不超过 20 字、理想每句 6~12 字，多用逗号断句；删掉"首先/其次/综上所述/值得注意的是/相关/进行"等书面腔与废词。
2. 全程用"你"直呼观众，不用"用户/客户/我们产品"。
3. 严格按四段结构：
   ① 开头 0~3 秒钩子：必须带"你"，用悬念 / 反常识 / 痛点直击 / 利益承诺（如"你是不是还在…""别划走！"），让人停住；
   ② 痛点放大：用第二人称描述目标用户的具体困境，可用"是不是"句式收尾；
   ③ 解决方案：聚焦 1~3 个核心卖点，用"以前 vs 现在"对比 + 具体数字，把技术词转大白话，讲"省时/省力/省钱/结果"；
   ④ 结尾引导行动：明确一个动作（关注 / 收藏 / 评论区扣关键词 / 私信 / 免费试用）。
4. 全篇最多 3 个核心卖点，不罗列参数；节奏紧凑，每 5 秒一个信息点，总时长按 15~45 秒把握。
5. 情绪词整篇 ≤2 个，不浮夸；禁止"遥遥领先/行业标杆/效果显著"这类空话。
6. **不得编造原文没有的事实**，内容必须忠于原始介绍。

只输出一个 JSON 对象，不要任何额外文字、不要 Markdown 代码块：
{{"polished": "整段润色后的抖音口播文案全文（可直接朗读，用标点/省略号自然断句）"}}

【重要：关于示例】下面的参考示例**仅供演示 JSON 格式**。示例中的具体字句、开头句式和措辞（如"别划走""你是不是还在…""做产品介绍视频""评论区扣…"）**一律严禁复用**。必须完全围绕下方"原始介绍"的内容重新创作，换个题材就换套说法，绝不能照抄或改写示例里的话。

格式示例：
{{"polished": "你是不是一到月底就开始发愁？这记账小本，3 秒记一笔，月底报告自动出。以前翻半天账本，现在一屏全看清。评论区扣『记账』，我把用法发你。"}}

原始介绍：
{raw_text}
"""
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
            ],
        }
    ]
    resp = _client().chat.completions.create(
        model=Config.MODEL_NAME,
        messages=messages,
        response_format={"type": "json_object"},
        temperature=0.4,
    )
    content = resp.choices[0].message.content
    logger.info("润色生成：收到模型原始响应，长度=%d 字符", len(content or ""))
    data = _loads_loose(content)
    polished = (data.get("polished") or "").strip()
    if not polished:
        # 个别模型若返回了 sentences，则拼回整段作为 polished，保证有值
        seq = data.get("sentences") or []
        polished = "".join((s.get("text", "") if isinstance(s, dict) else str(s)) for s in seq).strip()
    return {"polished": polished}


# 兼容旧名（若其他地方引用）
polish_and_match = polish_text


# ---------------------------------------------------------------
# 第 2 步：分镜脚本
# ---------------------------------------------------------------
def build_shot_script(
    text: str,
    matches: list[dict],
    image_paths: list[str],
    n_images: int,
) -> list[dict]:
    """根据润色文本+匹配关系生成分镜列表。每个分镜：
    {text, image_index, shot_type, caption_title}
    shot_type 从 SHOT_TYPES 取值：title/kenburns/infocard/closeup/thanks
    """
    prompt = f"""你是一个短视频分镜师。输入：①已润色的抖音口播文案（全文）；②截图数量 {n_images}。

请把文案组织成一组分镜，必须满足以下硬性规则（不是建议）：

【镜头数量】
除第一个 title 外的正文镜头（kenburns / infocard / closeup）的数量必须 ≥ {n_images}。如果文案按逗号、句号、问号、感叹号切分后的片段数少于 {n_images}，则继续按语气停顿（比如"就是""真的""你看"）再拆碎，直到碎片数量 ≥ {n_images}。

【截图分配铁律】
- 第1个镜头：shot_type = title，image_index = 0（用第0张截图做模糊背景）。
- 其余所有镜头：必须按顺序轮流分配 image_index = 0, 1, 2 … {max(n_images-1,0)}。如果镜头数量 > {n_images}，则重复使用最后一张截图或继续循环（但必须确保 0 到 {max(n_images-1,0)} 每张至少出现过一次）。
- **最后1个镜头就是文案的"结尾引导句"镜头，同样用 kenburns/infocard/closeup 模板正常制作，不要任何致谢页/感谢观看。**

【旁白拆分】
每个镜头的 text 只能放 1~2 句口语短句（不超过 25 字），必须从原文案中截取，不得改写意思。如果原句太长，在逗号或语气停顿处切断。

【镜头类型选择】
- 展示整体界面/全屏截图 → kenburns
- 展示截图 + 叠加卖点关键词 → infocard
- 强调截图中某个按钮、数字或局部区域 → closeup

【标题词】
caption_title 必须从该镜头旁白中提炼，≤12个字，不能空。

【输出】
只输出一个 JSON 对象，不要任何额外文字、不要 Markdown 代码块，格式：
{{"shots": [{{"text": "...", "image_index": 0, "shot_type": "title", "caption_title": "..."}}, ...]}}

现在开始处理：
文案 = {text}
截图数量 N = {n_images}
"""
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
            ],
        }
    ]
    for url in _image_urls(image_paths):
        messages[0]["content"].append(
            {"type": "image_url", "image_url": {"url": url}}
        )

    resp = _client().chat.completions.create(
        model=Config.MODEL_NAME,
        messages=messages,
        response_format={"type": "json_object"},
        temperature=0.4,
    )
    content = resp.choices[0].message.content
    logger.info("分镜生成：收到模型原始响应，长度=%d 字符", len(content or ""))
    try:
        data = _loads_loose(content)
    except Exception:
        logger.exception("分镜 JSON 解析失败，原始响应前 800 字符：%r", (content or "")[:800])
        raise
    shots = data if isinstance(data, list) else data.get("shots", data.get("script", []))
    logger.info("分镜 JSON 解析成功，字段/元素数=%d", len(shots) if isinstance(shots, list) else -1)
    if isinstance(data, dict):
        logger.info("分镜顶层字段=%s", list(data.keys()))

    # 合法化
    valid_types = set(Config.SHOT_TYPES)
    out = []
    raw_shots = shots if isinstance(shots, list) else []
    for i, s in enumerate(raw_shots, start=1):
        if not isinstance(s, dict):
            logger.warning("跳过分镜非对象元素：%r", s)
            continue
        idx = s.get("image_index", -1)
        if not isinstance(idx, int) or idx < 0 or idx >= n_images:
            if idx != -1:
                logger.warning("分镜 image_index 越界(%r)已重置为 -1", idx)
            idx = -1
        st = s.get("shot_type", "infocard")
        if st not in valid_types:
            logger.warning("分镜 shot_type 非法(%r)已改为 infocard", st)
            st = "infocard"
        out.append({
            "id": i,
            "text": s.get("text", ""),
            "image_index": idx,
            "shot_type": st,
            "caption_title": s.get("caption_title", ""),
        })
    if not out:
        logger.error("未生成有效分镜。原始响应：%r", (content or "")[:800])
        logger.error("解析后结构：%r", str(data)[:800])
        raise RuntimeError("模型未返回有效分镜，请重试或检查模型配置。")

    # 兜底：保证每张上传截图都至少出现在一个非 title/thanks 的分镜里，
    # 避免用户上传的截图最终没有出现在成片中（纯文字配画面）。
    used = {s["image_index"] for s in out if s.get("image_index", -1) >= 0}
    missing = [i for i in range(n_images) if i not in used]
    if missing:
        body = [s for s in out if s["shot_type"] not in ("title", "thanks")]
        # 优先"未配图"的正文分镜，其次按顺序轮转给不同正文分镜（避免覆盖已分配的唯一图）
        noimg = [s for s in body if s.get("image_index", -1) < 0]
        pool = noimg + [s for s in body if s not in noimg]
        if pool:
            # 若正文分镜数不足则循环复用，但尽量让每个正文分镜各带一张图
            for k, m in enumerate(missing):
                pool[k % len(pool)]["image_index"] = m
    return out
