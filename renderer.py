"""渲染与合成：Pillow 生成每镜画面帧，ffmpeg 加 Ken Burns 运镜并拼接语音成 mp4。

策略：为每个分镜生成一张"基底帧"（图片 + 字幕/标题 + 镜头模板效果），
再用 ffmpeg 对这张图施加 zoompan 动态运镜，时长 = 该分镜语音时长，
最后把各分镜片段与对应音频 mux 后 concat 输出。
"""
import json
import logging
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from config import Config, FFMPEG, FFPROBE

logger = logging.getLogger(__name__)

# 中文字体（Windows 常见字体，按优先级找）
_FONT_CANDIDATES = [
    "C:/Windows/Fonts/msyh.ttc",      # 微软雅黑
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/simhei.ttf",    # 黑体
    "C:/Windows/Fonts/Deng.ttf",      # 等线
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
]


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    for cand in _FONT_CANDIDATES:
        p = Path(cand)
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size)
            except Exception:
                continue
    # 回退：默认字体不含 CJK，但总比崩溃好
    return ImageFont.load_default()



# 画布常量
W, H = Config.WIDTH, Config.HEIGHT
PRIMARY = (94, 106, 210)       # #5e6ad2
PRIMARY_LIGHT = (189, 194, 255)
TEXT = (242, 242, 246)
MUTED = (198, 197, 213)
BG = (17, 19, 23)


def _load_cover(path: str, target: tuple) -> Image.Image:
    """加载图片并居中裁剪填满 target(W,H)，返回 RGB。"""
    img = Image.open(path).convert("RGB")
    tw, th = target
    iw, ih = img.size
    scale = max(tw / iw, th / ih)
    nw, nh = int(iw * scale + 0.5), int(ih * scale + 0.5)
    img = img.resize((nw, nh), Image.LANCZOS)
    left = (nw - tw) // 2
    top = (nh - th) // 2
    img = img.crop((left, top, left + tw, top + th))
    return img


def _normalize_image(img: Image.Image, tw: int, th: int) -> Image.Image:
    """根据图片与目标画幅的宽高比关系，自动选择最佳裁剪/缩放策略。

    策略表：
    ┌─────────────────┬──────────────────────────────────┐
    │ 图片 vs 目标     │ 处理方式                          │
    ├─────────────────┼──────────────────────────────────┤
    │ 比例接近（≤30%） │ cover 填满，裁掉少量边缘            │
    │ 横图放竖屏       │ 居中裁剪到目标比例，保留主要内容      │
    │ 竖图放横屏       │ 居中裁剪到目标比例，保留主要内容      │
    │ 完全一致         │ 直接缩放到目标尺寸                  │
    └─────────────────┴──────────────────────────────────┘
    """
    iw, ih = img.size
    if iw <= 0 or ih <= 0 or tw <= 0 or th <= 0:
        return img

    ar_img = iw / ih
    ar_tgt = tw / th
    ratio = max(ar_img, ar_tgt) / min(ar_img, ar_tgt)

    # 比例接近（差异 ≤ 30%）：cover 填满
    if ratio <= 1.3:
        return _cover_img(img, (tw, th))

    # 比例差异大：居中裁剪到目标比例
    if ar_img > ar_tgt:
        # 横图 → 竖屏：裁掉左右两侧
        new_w = int(ih * ar_tgt)
        left = (iw - new_w) // 2
        cropped = img.crop((left, 0, left + new_w, ih))
    else:
        # 竖图 → 横屏：裁掉上下两侧
        new_h = int(iw / ar_tgt)
        top_crop = (ih - new_h) // 2
        cropped = img.crop((0, top_crop, iw, top_crop + new_h))

    return cropped.resize((tw, th), Image.LANCZOS)


# ---------------------------------------------------------------
# 图片适配校验
# ---------------------------------------------------------------
def _check_image_fit(img: Image.Image, tw: int, th: int) -> dict:
    """检测单张图片与目标画幅的适配程度。

    返回:
        fit: "good"（无需裁剪）/ "crop"（需裁剪，有损失）/ "bad"（裁剪损失>40%）
        loss_pct: 裁剪损失百分比（0~100）
        reason: 文字说明
    """
    iw, ih = img.size
    if iw <= 0 or ih <= 0 or tw <= 0 or th <= 0:
        return {"fit": "good", "loss_pct": 0, "reason": "未知尺寸"}

    ar_img = iw / ih
    ar_tgt = tw / th
    ratio = max(ar_img, ar_tgt) / min(ar_img, ar_tgt)

    if ratio <= 1.3:
        return {"fit": "good", "loss_pct": 0, "reason": "比例匹配"}

    # 计算裁剪损失：裁掉的面积占比
    if ar_img > ar_tgt:
        new_w = int(ih * ar_tgt)
        loss_pct = round((1 - new_w / iw) * 100, 1)
        reason = f"横图({iw}×{ih})→竖屏，左右裁剪{loss_pct}%"
    else:
        new_h = int(iw / ar_tgt)
        loss_pct = round((1 - new_h / ih) * 100, 1)
        reason = f"竖图({iw}×{ih})→横屏，上下裁剪{loss_pct}%"

    if loss_pct > 40:
        fit = "bad"
    else:
        fit = "crop"

    return {"fit": fit, "loss_pct": loss_pct, "reason": reason}


def validate_images(image_paths: list[str], width: int, height: int) -> dict:
    """批量校验图片与目标画幅的适配情况，返回校验报告。

    返回:
        ok: bool — 是否全部适配良好
        recommended: "landscape" | "portrait" — 推荐方向（混合图片时）
        images: list[dict] — 每张图的校验详情
        summary: str — 摘要文字
    """
    results = []
    portrait_loss = 0  # 做竖屏的总裁剪损失
    landscape_loss = 0  # 做横屏的总裁剪损失

    pw, ph = 1080, 1920  # 竖屏
    lw, lh = 1920, 1080  # 横屏

    for path in image_paths:
        try:
            img = Image.open(path).convert("RGB")
        except Exception:
            results.append({"path": path, "fit": "bad", "loss_pct": 100,
                            "reason": "无法读取图片"})
            portrait_loss += 100
            landscape_loss += 100
            continue

        # 检测竖屏适配
        p_check = _check_image_fit(img, pw, ph)
        # 检测横屏适配
        l_check = _check_image_fit(img, lw, lh)

        portrait_loss += p_check["loss_pct"]
        landscape_loss += l_check["loss_pct"]

        # 用用户选择的方向来报告
        if width > height:
            check = l_check
        else:
            check = p_check

        results.append({
            "path": path,
            "size": f"{img.size[0]}×{img.size[1]}",
            **check,
        })

    n = max(len(image_paths), 1)
    p_avg = round(portrait_loss / n, 1)
    l_avg = round(landscape_loss / n, 1)

    if p_avg <= l_avg:
        recommended = "portrait"
    else:
        recommended = "landscape"

    has_bad = any(r["fit"] == "bad" for r in results)
    all_good = all(r["fit"] == "good" for r in results)

    if all_good:
        summary = f"所有图片与{'竖屏' if width < height else '横屏'}画幅完美匹配"
    elif has_bad:
        summary = (f"部分图片裁剪损失较大（均损{p_avg if width < height else l_avg}%），"
                   f"建议使用{'竖屏' if recommended == 'portrait' else '横屏'}模式")
    else:
        summary = f"图片需要裁剪适配（均损{p_avg if width < height else l_avg}%），已自动居中处理"

    return {
        "ok": not has_bad,
        "recommended": recommended,
        "portrait_avg_loss": p_avg,
        "landscape_avg_loss": l_avg,
        "images": results,
        "summary": summary,
    }


def _cover_img(img: Image.Image, box: tuple) -> Image.Image:
    """把 Image 按 box(w,h) 等比放大铺满并居中裁剪（对象封面语义）。"""
    bw, bh = box
    iw, ih = img.size
    scale = max(bw / iw, bh / ih) if iw and ih else 1.0
    nw, nh = max(int(iw * scale + 0.5), 1), max(int(ih * scale + 0.5), 1)
    im2 = img.resize((nw, nh), Image.LANCZOS)
    left, top = (nw - bw) // 2, (nh - bh) // 2
    return im2.crop((left, top, left + bw, top + bh))


def _blurred_bg(img: Image.Image, radius: int = 40) -> Image.Image:
    """模糊放大背景 + 暗化。"""
    blurred = img.resize((W, H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(radius))
    dark = Image.new("RGB", (W, H), BG)
    return Image.blend(blurred, dark, 0.45)


def _fit_image(img: Image.Image, box: tuple) -> Image.Image:
    """把图片按 box(w,h) 等比裁剪填满（居中裁剪），返回尺寸恰好为 box 的 RGB 图。"""
    bw, bh = box
    iw, ih = img.size
    scale = max(bw / iw, bh / ih)
    nw, nh = int(iw * scale + 0.5), int(ih * scale + 0.5)
    im2 = img.resize((nw, nh), Image.LANCZOS)
    left, top = (nw - bw) // 2, (nh - bh) // 2
    return im2.crop((left, top, left + bw, top + bh))


def _contain_img(img: Image.Image, box: tuple) -> Image.Image:
    """把整张图等比缩放、完整放进 box（contain——不变形、不裁剪，尺寸不超过 box）。"""
    bw, bh = box
    iw, ih = img.size
    scale = min(bw / iw, bh / ih)
    nw, nh = max(int(iw * scale + 0.5), 1), max(int(ih * scale + 0.5), 1)
    return img.resize((nw, nh), Image.LANCZOS)


def image_mismatch(img: Image.Image, tw: int, th: int) -> bool:
    """判断图片长宽比是否与目标画幅(tw x th)明显不符（用于决定 cover / contain 展示）。"""
    if tw <= 0 or th <= 0 or img.size[0] <= 0 or img.size[1] <= 0:
        return False
    ar_img = img.size[0] / img.size[1]
    ar_tgt = tw / th
    return max(ar_img, ar_tgt) / min(ar_img, ar_tgt) > 1.25


def _extract_dominant_colors(img: Image.Image, n: int = 3) -> list[tuple[int, int, int]]:
    """从图片中提取 n 个主色调（quantize 取色，排除极亮/极暗）。"""
    small = img.resize((80, 80), Image.LANCZOS).convert("RGB")
    quantized = small.quantize(colors=n, method=Image.Quantize.MEDIANCUT)
    palette = quantized.getpalette()
    if not palette:
        return [(20, 22, 28)]
    colors = []
    for i in range(n):
        r, g, b = palette[i * 3], palette[i * 3 + 1], palette[i * 3 + 2]
        # 排除纯黑/纯白，保留有色彩倾向的
        if 10 < (r + g + b) / 3 < 240:
            colors.append((r, g, b))
    return colors if colors else [(20, 22, 28)]


def _darken_color(c: tuple, factor: float = 0.3) -> tuple:
    """将颜色压暗。"""
    return tuple(max(0, int(v * factor)) for v in c)


def _blur_fill(img: Image.Image, dark: float = 0.35, blur: int = 60) -> Image.Image:
    """blurred-fill 背景：高斯模糊 + 主色调渐变暗化。

    从图片提取主色调，生成纵向渐变背景，比纯黑更有层次感。
    """
    bg = _cover_img(img, (W, H)).filter(ImageFilter.GaussianBlur(blur))
    colors = _extract_dominant_colors(img)
    top_color = _darken_color(colors[0], 0.25)
    bottom_color = _darken_color(colors[-1], 0.35) if len(colors) > 1 else _darken_color(colors[0], 0.4)
    # 纵向渐变层
    gradient = Image.new("RGB", (W, H))
    gd = ImageDraw.Draw(gradient)
    for y in range(H):
        t = y / H
        r = int(top_color[0] + (bottom_color[0] - top_color[0]) * t)
        g = int(top_color[1] + (bottom_color[1] - top_color[1]) * t)
        b = int(top_color[2] + (bottom_color[2] - top_color[2]) * t)
        gd.line([0, y, W, y], fill=(r, g, b))
    # 模糊背景 + 渐变暗化混合
    blended = Image.blend(bg, gradient, dark)
    return blended.convert("RGBA")


def _paste_foreground(overlay: Image.Image, img: Image.Image, box: tuple, radius: int = 18):
    """把前景图(contain、居中)贴进 box，并加圆角 + 细描边 + 投影。

    图片已在 _normalize_image() 中预处理为与画布匹配的比例，直接 contain 即可。
    """
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    fitted = _contain_img(img, (bw, bh))
    cx, cy = x0 + (bw - fitted.width) // 2, y0 + (bh - fitted.height) // 2
    # 投影（向下偏微，模糊）
    pad = 28
    sh = Image.new("RGBA", (fitted.width + pad * 2, fitted.height + pad * 2), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sh)
    sd.rounded_rectangle([pad, pad + 6, pad + fitted.width, pad + 6 + fitted.height],
                         radius=radius, fill=(0, 0, 0, 120))
    sh = sh.filter(ImageFilter.GaussianBlur(12))
    overlay.alpha_composite(sh, (cx - pad, cy - pad))
    # 圆角前景
    mask = Image.new("L", fitted.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, fitted.size[0], fitted.size[1]],
                                           radius=min(radius, min(fitted.size) // 2), fill=255)
    overlay.paste(fitted.convert("RGBA"), (cx, cy), mask)
    # 细描边
    bd = ImageDraw.Draw(overlay)
    bd.rounded_rectangle([cx, cy, cx + fitted.width - 1, cy + fitted.height - 1],
                         radius=min(radius, min(fitted.size) // 2), outline=(255, 255, 255, 45), width=2)


def _paste_rounded(overlay: Image.Image, img: Image.Image, box: tuple, radius: int = 26):
    """把 img 以圆角方式贴到 overlay 的 box(x0,y0,x1,y1) 内。"""
    x0, y0, x1, y1 = box
    fitted = _fit_image(img, (x1 - x0, y1 - y0))
    mask = Image.new("L", fitted.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, fitted.size[0], fitted.size[1]],
                                           radius=radius, fill=255)
    overlay.paste(fitted, (x0, y0), mask)



def _draw_centered_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont,
                        y: int, fill=TEXT, max_w: int = W - 320):
    """居中绘制单行/自动换行文本，返回绘制后的底边 y。"""
    lines = _wrap(text, font, max_w)
    line_h = font.size + 14
    total = line_h * len(lines)
    y = y - total // 2
    for ln in lines:
        w = draw.textlength(ln, font=font)
        draw.text(((W - w) / 2, y), ln, font=font, fill=fill)
        y += line_h
    return y


def _wrap(text: str, font: ImageFont, max_w: int) -> list[str]:
    """按像素宽度换行。"""
    lines, cur = [], ""
    for ch in text:
        if draw_textlen(cur + ch, font) > max_w and cur:
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines


def _draw_textlen(text: str, font: ImageFont) -> int:
    img = Image.new("RGB", (10, 10))
    d = ImageDraw.Draw(img)
    return d.textlength(text, font=font)


draw_textlen = _draw_textlen  # 供 _wrap 使用


def _rounded_rect_card(draw: ImageDraw.ImageDraw, box, radius=28, fill=None, outline=None):
    x0, y0, x1, y1 = box
    draw.rounded_rectangle([x0, y0, x1, y1], radius=radius,
                           fill=fill, outline=outline, width=2)


# ---------------------------------------------------------------
# 各镜头模板的基底帧生成
# ---------------------------------------------------------------
def render_shot_base(shot: dict, image_paths: list[str], out_path: Path):
    """按镜头类型生成一张 1920x1080 基底帧 PNG，保存到 out_path。"""
    st = shot["shot_type"]
    idx = shot.get("image_index", -1)
    img = None
    if idx is not None and 0 <= idx < len(image_paths):
        try:
            raw = Image.open(image_paths[idx]).convert("RGB")
            img = _normalize_image(raw, W, H)
        except Exception:
            img = None

    if st == "title":
        frame = _render_title(img, shot)
    elif st == "thanks":
        frame = _render_thanks(img, shot)
    elif st == "kenburns":
        frame = _render_kenburns(img, shot)
    elif st == "closeup":
        frame = _render_closeup(img, shot)
    else:  # infocard 及默认
        frame = _render_infocard(img, shot)

    frame.save(str(out_path))
    return out_path


def _render_title(img, shot):
    if img:
        frame = _blurred_bg(img)
    else:
        frame = _gradient()
    d = ImageDraw.Draw(frame)
    title = shot.get("caption_title") or shot.get("text") or "AI 视频"
    font_big = _font(int(H * 0.065), bold=True)
    font_sub = _font(int(H * 0.035))
    # 上划线装饰（跟随画幅比例、随标题居中）
    lw = int(W * 0.05)
    _draw_centered_text(d, title, font_big, int(H * 0.5), fill=TEXT)
    d.rectangle([W // 2 - lw, int(H * 0.47), W // 2 + lw, int(H * 0.47) + 8], fill=PRIMARY_LIGHT)
    sub = shot.get("text", "")
    if sub and sub != title:
        _draw_centered_text(d, _truncate(sub, 30), font_sub, int(H * 0.66), fill=MUTED)
    return frame


def _render_thanks(img, shot):
    if img:
        frame = _blurred_bg(img)
    else:
        frame = _gradient()
    d = ImageDraw.Draw(frame)
    _draw_centered_text(d, "感谢观看", _font(100, bold=True), 500, fill=TEXT)
    _draw_centered_text(d, "扫码体验 · 了解更多", _font(40), 680, fill=PRIMARY_LIGHT)
    return frame


def _render_kenburns(img, shot):
    """主体展示：模糊填充背景 + 中央完整展示截图（contain+圆角投影），适配横竖屏。"""
    if img:
        overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        bg = _blur_fill(img)
        m = int(min(W, H) * 0.02)
        # 底部预留字幕条空间（字幕条约 200px + 安全间距）
        caption_h = 210 if shot.get("text") else 0
        _paste_foreground(overlay, img, (m, m, W - m, H - m - caption_h))
        frame = Image.alpha_composite(bg, overlay).convert("RGB")
    else:
        frame = _gradient()
        d = ImageDraw.Draw(frame)
        _draw_centered_text(d, shot.get("text", ""), _font(int(H * 0.055), bold=True), H // 2)
    _add_caption_bar(frame, shot)
    return frame


def _render_infocard(img, shot):
    """信息卡：模糊填充背景 + 顶部标题 + 中央完整展示截图 + 底部说明文字。"""
    if img:
        bg = _blur_fill(img, dark=0.42)
    else:
        bg = _gradient().convert("RGBA")

    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    title = shot.get("caption_title") or "功能亮点"
    _draw_centered_text(d, title, _font(int(H * 0.04), bold=True), int(H * 0.09), fill=TEXT)

    if img:
        m = int(min(W, H) * 0.03)
        img_top, img_bottom = int(H * 0.16), int(H * 0.72)
        _paste_foreground(overlay, img, (max(m, 40), img_top, W - max(m, 40), img_bottom))
        sub = shot.get("text", "")
        if sub:
            d = ImageDraw.Draw(overlay)
            font = _font(int(H * 0.03))
            lines = _wrap(sub, font, W - 280)[:2]
            yy = int(H * 0.80)
            span = font.size + 14
            yy = yy - (span * len(lines)) // 2 + span // 2
            for ln in lines:
                w = d.textlength(ln, font=font)
                d.text(((W - w) / 2, yy), ln, font=font, fill=TEXT)
                yy += span
    else:
        _draw_card_text(overlay, shot.get("text", ""), font_size=int(H * 0.04),
                        y_start=int(H * 0.5))

    return Image.alpha_composite(bg, overlay).convert("RGB")


def _draw_card_text(card, text, y_start, font_size=40, max_w=None, max_lines=4):
    d = ImageDraw.Draw(card)
    font = _font(font_size)
    max_w = max_w or (W - 360)
    lines = _wrap(text, font, max_w)
    y = y_start
    for ln in lines[:max_lines]:
        w = d.textlength(ln, font=font)
        d.text(((W - w) / 2, y), ln, font=font, fill=TEXT)
        y += font.size + 16


def _render_closeup(img, shot):
    if img:
        # cover 缩放到画布尺寸后居中裁剪，保持放大特写效果
        scale = max(W / img.width, H / img.height)
        nw, nh = int(img.width * scale), int(img.height * scale)
        resized = img.resize((nw, nh), Image.LANCZOS)
        left = (nw - W) // 2
        top = (nh - H) // 2
        frame = resized.crop((left, top, left + W, top + H))
    else:
        frame = _gradient()
    d = ImageDraw.Draw(frame)
    # 圈注：中心圆圈 + 标题
    cx, cy, r = W // 2, H // 2 - 60, 180
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=PRIMARY_LIGHT, width=6)
    tag = shot.get("caption_title") or "重点"
    _draw_centered_text(d, _truncate(tag, 12), _font(44, bold=True), cy, fill=PRIMARY_LIGHT)
    _add_caption_bar(frame, shot)
    return frame


# ---------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------
def _add_caption_bar(frame, shot):
    """画面底部加一个半透明字幕条，字幕内容 = 旁白文本。"""
    if not shot.get("text"):
        return
    sub = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(sub)
    bar_h = 200
    d.rectangle([0, H - bar_h, W, H], fill=(0, 0, 0, 190))
    font = _font(38)
    text = shot["text"]
    # 两行以内
    lines = _wrap(text, font, W - 240)[:2]
    line_h = font.size + 10
    total = line_h * len(lines)
    y = H - bar_h + (bar_h - total) // 2 - font.size // 2
    for ln in lines:
        w = d.textlength(ln, font=font)
        d.text(((W - w) / 2, y), ln, font=font, fill=TEXT)
        y += line_h
    rgb = Image.alpha_composite(frame.convert("RGBA"), sub).convert("RGB")
    frame.paste(rgb)


def _gradient():
    """生成一个简单的深色渐变背景。"""
    top = (17, 19, 23)
    bottom = (30, 27, 48)
    g = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(g)
    for y in range(H):
        t = y / H
        r = int(top[0] + (bottom[0] - top[0]) * t)
        gg = int(top[1] + (bottom[1] - top[1]) * t)
        b = int(top[2] + (bottom[2] - top[2]) * t)
        d.line([0, y, W, y], fill=(r, gg, b))
    return g


def _truncate(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n] + "…"


# ---------------------------------------------------------------
# ffmpeg 合成
# ---------------------------------------------------------------
def _encode_clip(base_png: Path, audio_path: Path, out_clip: Path,
                  motion: str = "zoom_in", seed: int = 0):
    """把一张基底帧 + 一段音频合成一个短视频片段（含 zoompan 运镜与淡入）。

    motion 类型：
    - zoom_in:  缓慢放大（从中心），配合随机方向的微平移
    - zoom_out: 缓慢缩小，配合随机方向的微平移
    - pan_left: 从右向左缓慢平移
    - pan_right: 从左向右缓慢平移
    - pan_up: 从下向上缓慢平移
    - pan_down: 从上向下缓慢平移
    """
    if not FFMPEG:
        raise RuntimeError("未检测到 ffmpeg，无法合成视频。请安装 ffmpeg 并配置 FFMPEG_PATH。")
    if not audio_path or not Path(audio_path).exists():
        raise RuntimeError(f"分镜缺少音频文件（{audio_path}），请先生成配音再合成。")
    dur = _clip_duration(audio_path)
    total_frames = max(int(round(dur * Config.FPS)), 1)
    logger.info("编码片段：id=%s，音视频时长=%.2fs，帧数=%d，运镜=%s",
                out_clip.stem, dur, total_frames, motion)

    # 用 seed 生成可复现的随机平移参数
    import random
    rng = random.Random(seed)
    pan_x = rng.uniform(-0.03, 0.03)  # 水平平移幅度（占画面比例）
    pan_y = rng.uniform(-0.02, 0.02)  # 垂直平移幅度

    if motion == "zoom_in":
        z_expr = f"min(1.0+0.08*on/{total_frames},1.08)"
        # 从中心出发，加微小随机偏移
        x_expr = f"iw/2-(iw/zoom/2)+{pan_x}*iw*on/{total_frames}"
        y_expr = f"ih/2-(ih/zoom/2)+{pan_y}*ih*on/{total_frames}"
    elif motion == "zoom_out":
        z_expr = f"max(1.18-0.08*on/{total_frames},1.0)"
        x_expr = f"iw/2-(iw/zoom/2)+{pan_x}*iw*(1-on/{total_frames})"
        y_expr = f"ih/2-(ih/zoom/2)+{pan_y}*ih*(1-on/{total_frames})"
    elif motion == "pan_left":
        z_expr = "1.08"
        x_expr = f"iw/2-(iw/zoom/2)-{abs(pan_x)}*iw*on/{total_frames}"
        y_expr = f"ih/2-(ih/zoom/2)"
    elif motion == "pan_right":
        z_expr = "1.08"
        x_expr = f"iw/2-(iw/zoom/2)+{abs(pan_x)}*iw*on/{total_frames}"
        y_expr = f"ih/2-(ih/zoom/2)"
    elif motion == "pan_up":
        z_expr = "1.08"
        x_expr = f"iw/2-(iw/zoom/2)"
        y_expr = f"ih/2-(ih/zoom/2)-{abs(pan_y)}*ih*on/{total_frames}"
    elif motion == "pan_down":
        z_expr = "1.08"
        x_expr = f"iw/2-(iw/zoom/2)"
        y_expr = f"ih/2-(ih/zoom/2)+{abs(pan_y)}*ih*on/{total_frames}"
    else:
        z_expr = "1.0"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"

    UP = 3
    vf = (
        f"scale={W * UP}:{H * UP}:flags=lanczos,"
        f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':"
        f"d={total_frames}:s={W}x{H}:fps={Config.FPS},"
        f"fade=t=in:st=0:d=0.3,format=yuv420p"
    )

    args = [
        FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(base_png),
        "-i", str(audio_path),
        "-vf", vf,
        "-map", "0:v", "-map", "1:a",
        "-c:v", "libx264", "-preset", "medium", "-crf", "23",
        "-c:a", "aac", "-b:a", "128k",
        "-shortest",
        str(out_clip),
    ]
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg 合成片段失败：{r.stderr[-800:]}")
    return out_clip


def _clip_duration(audio_path) -> float:
    from tts_service import _ffprobe_duration
    try:
        return _ffprobe_duration(audio_path)
    except Exception:
        return Config.MIN_SHOT_SECONDS


_KENBURNS_MOTIONS = ["zoom_in", "pan_left", "pan_right", "pan_up", "pan_down"]

def _motion_for(shot, shot_index: int = 0):
    """根据镜头类型和序号，分配不同的运镜方式，避免千篇一律。"""
    st = shot["shot_type"]
    if st in ("title", "thanks"):
        return "zoom_out"
    if st == "closeup":
        return "zoom_in"
    # kenburns/infocard：根据序号轮换不同方向
    return _KENBURNS_MOTIONS[shot_index % len(_KENBURNS_MOTIONS)]


def _probe_clip(clip: Path) -> list[str]:
    """用 ffprobe 返回片段的流类型列表，如 ['video','audio']。"""
    if not FFPROBE:
        raise RuntimeError("未检测到 ffprobe，无法校验片段流。")
    cmd = [FFPROBE, "-v", "error", "-show_entries",
           "stream=codec_type", "-of", "csv=p=0", str(clip)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe 校验片段失败：{r.stderr[-300:]}")
    return [line.strip() for line in r.stdout.splitlines() if line.strip()]


def compose_video(shots, image_paths, work_dir: Path, out_mp4: Path, report=None,
                  width: int = None, height: int = None) -> Path:
    """生成所有片段，并按分镜顺序精确拼接成最终 mp4（帧级对齐，保证不丢块、音画同步）。

    逐镜头渲染+编码，校验每个片段都含有音/视频且非空；最后用 concat 滤镜重编码拼接，
    从根本上避免 concat -c copy 可能造成的时间戳偏移与丢块问题。
    width/height 用于指定画幅（横屏 1920x1080 / 竖屏 1080x1920），缺省用 Config。
    """
    global W, H
    if width and height:
        W, H = int(width), int(height)
    clips = []
    total = len(shots)
    logger.info("拼接开始：共 %d 个分镜，画幅=%dx%d，顺序=%s", total, W, H,
                [s["id"] for s in shots])
    for i, shot in enumerate(shots, start=1):
        if report:
            report(f"渲染与合成第 {i}/{total} 个镜头…")
        sid = shot["id"]
        base_png = work_dir / f"frame_{sid:02d}.png"
        audio_path = Path(shot.get("audio_path", ""))
        render_shot_base(shot, image_paths, base_png)
        logger.info("渲染帧完成：id=%s → %s", sid, base_png)
        clip = work_dir / f"clip_{sid:02d}.mp4"
        _encode_clip(base_png, audio_path, clip, _motion_for(shot, i), seed=sid)
        if not clip.exists() or clip.stat().st_size == 0:
            raise RuntimeError(f"镜头 {sid} 片段生成失败/为空，已终止合成以保证块序完整。")
        # 校验该片段同时含视频与音频流；缺任一都立即报错，绝不静默丢块/失同步
        streams = _probe_clip(clip)
        if "video" not in streams or "audio" not in streams:
            raise RuntimeError(
                f"镜头 {sid} 片段缺少音/视频流(实际={streams})，已终止合成，避免成片丢块。"
            )
        clips.append(clip)
        logger.info("片段完成：id=%s → %s（%d 字节，流=%s）",
                    sid, clip, clip.stat().st_size, streams)

    if not clips:
        raise RuntimeError("没有可合成的分镜。")

    # 帧级精确拼接（重编码），保证顺序与音画同步
    inputs = []
    for c in clips:
        inputs += ["-i", str(c)]
    n = len(clips)
    logger.info("开始 ffmpeg 帧级拼接：%d 个片段 → %s", n, out_mp4)
    filter_inputs = "".join(f"[{i}:v][{i}:a]" for i in range(n))
    filterchain = f"{filter_inputs}concat=n={n}:v=1:a=1[outv][outa]"
    args = [
        FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
        *inputs,
        "-filter_complex", filterchain,
        "-map", "[outv]", "-map", "[outa]",
        "-c:v", "libx264", "-preset", "medium", "-crf", "23",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        str(out_mp4),
    ]
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        logger.error("ffmpeg 拼接失败：%s", r.stderr[-800:])
        raise RuntimeError(f"ffmpeg 拼接失败：{r.stderr[-800:]}")
    logger.info("拼接完成：%s（%d 字节）", out_mp4, out_mp4.stat().st_size)
    return out_mp4
