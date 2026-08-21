<div align="center">

# 🎬 AI 视频合成工具

**粘贴文案 + 上传截图 → 自动生成产品介绍视频**

*自动润色 · 智能配音 · 字幕运镜 · 无需剪辑*

[![Python](https://img.shields.io/badge/Python-3.10+-blue?logo=python&logoColor=white)](https://python.org)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110+-green?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![License](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

</div>

---

## ✨ 功能亮点

| 能力 | 说明 |
|------|------|
| 📝 **智能润色** | AI 自动将项目描述改写为口播文案，匹配截图生成分镜脚本 |
| 🗣️ **中文配音** | Edge TTS 多音色可选（云希/云扬/晓晓等），自动生成流畅旁白 |
| 🎞️ **动态运镜** | Ken Burns 效果：缩放 + 平移，6 种方向随机轮换 |
| 🖼️ **图片自适应** | 横图竖屏 / 竖图横屏自动裁剪，主色调渐变背景 |
| 📐 **横竖屏支持** | 16:9 横屏 / 9:16 竖屏一键切换 |
| 🎯 **四步流程** | 输入润色 → 分镜脚本 → 配音设置 → 合成导出，全程可控 |

## 📸 效果预览

<div align="center">

[![Demo Video](assets/demo_cover.jpg)](https://github.com/yuluYL/ai-video-synthesizer/releases/download/v1.0.0/demo.mp4)

*⬆ 点击图片播放演示视频（从文案输入到成品导出）*

</div>

## 🚀 快速开始

### 环境要求

- Python 3.10+
- [FFmpeg](https://ffmpeg.org/download.html)（已加入 PATH 或在 `.env` 中配置路径）
- OpenAI 兼容 API（用于文案润色与分镜生成）

### 安装

```bash
git clone https://github.com/YOUR_USERNAME/ai-video-synthesizer.git
cd ai-video-synthesizer

# 创建虚拟环境（推荐）
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
# source .venv/bin/activate

pip install -r requirements.txt
```

### 配置

```bash
cp .env.example .env
```

编辑 `.env`，填入你的 API 配置：

```env
# OpenAI 兼容 API（支持 DeepSeek / 通义千问 / Moonshot 等）
MODEL_BASE_URL=https://api.deepseek.com/v1
MODEL_API_KEY=sk-xxxxxxxx
MODEL_NAME=deepseek-chat

# TTS 音色（可选）
EDGE_TTS_VOICE=zh-CN-YunxiNeural
```

### 启动

```bash
python main.py
```

浏览器打开 `http://127.0.0.1:8000`，即可开始使用。

## 📖 使用流程

```
┌─────────────┐    ┌─────────────┐    ┌─────────────┐    ┌─────────────┐
│  01 输入润色  │ →  │  02 分镜脚本  │ →  │  03 配音设置  │ →  │  04 合成导出  │
│  粘贴文案    │    │  AI匹配截图   │    │  选择音色    │    │  一键生成    │
│  上传截图    │    │  调整顺序     │    │  调节音量    │    │  下载 MP4    │
└─────────────┘    └─────────────┘    └─────────────┘    └─────────────┘
```

### 第 1 步：输入与润色

1. 左侧输入框粘贴你的项目介绍文字（支持 2000 字以内）
2. 右侧上传 2~5 张产品截图（支持 JPG/PNG）
3. 点击「润色」，AI 自动改写为口播文案并匹配截图

### 第 2 步：分镜脚本

- 查看 AI 生成的分镜列表
- 每个分镜包含：镜头类型、对应图片、旁白文案
- 可手动调整顺序或修改文案

### 第 3 步：配音设置

- 选择配音音色（云希 / 云扬 / 晓晓等）
- 调节音量
- 预览单句配音效果

### 第 4 步：合成与导出

- 选择画幅：16:9 横屏 / 9:16 竖屏
- 系统自动校验图片适配性，推荐最佳方向
- 点击「开始合成」，等待生成
- 预览并下载 MP4

## 🖼️ 图片处理策略

系统自动分析每张图片的宽高比，选择最佳处理方式：

| 图片情况 | 处理方式 | 效果 |
|----------|----------|------|
| 比例匹配（差异 ≤30%） | Cover 填满 | 完美适配，少量边缘裁剪 |
| 横图放竖屏 | 居中裁剪 | 保留中心内容，两侧适当裁剪 |
| 竖图放横屏 | 居中裁剪 | 保留中心内容，上下适当裁剪 |
| 混合图片 | 智能推荐 | 自动选择损失最小的方向 |

**绝不拉伸变形**，所有处理都保持原始宽高比。

## 🎨 视觉效果

- **高斯模糊背景**：异比例图片自动填充模糊背景
- **主色调渐变**：从图片提取主色调，生成渐变暗化背景
- **圆角投影**：前景图片带圆角 + 细描边 + 投影
- **Ken Burns 运镜**：6 种方向（缩放/平移）随机轮换
- **字幕条**：底部半透明字幕条，自动换行

## 🛠️ 技术栈

| 组件 | 技术 |
|------|------|
| 后端框架 | FastAPI + Uvicorn |
| AI 接口 | OpenAI 兼容 API（GPT-4o / DeepSeek / 通义千问） |
| 语音合成 | Edge TTS（微软） |
| 图像处理 | Pillow（帧渲染、滤镜、合成） |
| 视频合成 | FFmpeg（zoompan 运镜、concat 拼接） |
| 前端 | 原生 HTML/CSS/JS，暗色主题 |

## 📁 项目结构

```
ai-video-synthesizer/
├── main.py              # FastAPI 入口，四步 API
├── config.py            # 配置读取，FFmpeg 检测
├── renderer.py          # 核心渲染引擎（帧生成 + 视频合成）
├── pipeline.py          # 四步流水线编排
├── llm_client.py        # LLM 客户端（文案润色 + 分镜生成）
├── tts_service.py       # Edge TTS 语音合成
├── requirements.txt     # Python 依赖
├── .env.example         # 配置模板
└── app/                 # 前端静态文件
    ├── index.html
    ├── app.js
    └── style.css
```

## ⚙️ 配置说明

| 变量 | 说明 | 默认值 |
|------|------|--------|
| `MODEL_BASE_URL` | API 基础地址 | `https://api.openai.com/v1` |
| `MODEL_API_KEY` | API 密钥 | — |
| `MODEL_NAME` | 模型名称 | `gpt-4o-mini` |
| `EDGE_TTS_VOICE` | 默认音色 | `zh-CN-XiaoxiaoNeural` |
| `EDGE_TTS_RATE` | 语速调节 | `+0%` |
| `FFMPEG_PATH` | FFmpeg 路径（可选） | 自动检测 |

## 📄 License

[MIT](LICENSE)

## 🙏 致谢

- [FastAPI](https://fastapi.tiangolo.com/) - 高性能 Web 框架
- [Edge TTS](https://github.com/rany2/edge-tts) - 微软免费 TTS
- [FFmpeg](https://ffmpeg.org/) - 视频处理瑞士军刀
- [Pillow](https://python-pillow.org/) - Python 图像处理库

---

<div align="center">

**如果这个项目对你有帮助，欢迎 Star ⭐ 支持！**

</div>
