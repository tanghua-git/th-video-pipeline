---
name: th-video-pipeline
description: "多平台视频下载 + 逐字稿(ASR) + 背景音乐(BGM)分离 统一流水线。当用户需要从抖音/快手/TikTok、B站、小红书、YouTube 等平台下载视频，并进一步生成可编辑的逐字稿(SRT/VTT/TXT)或提取纯人声与背景音乐(BGM)分轨时使用。触发词：下载视频并转写、视频转逐字稿、提取字幕/台词、分离人声和伴奏、提取BGM、视频下载+语音识别、移除视频背景音乐、douyin/bilibili/xiaohongshu 下载转写分离。本技能在 yt-dlp 下载引擎之上补齐 ASR 与音轨分离两段，是 yt-dlp-downloader 的能力超集。"
agent_created: true
---

# th-video-pipeline（多平台视频下载 + 逐字稿 + BGM 分离）

## Overview

本技能把「下载 → 逐字稿 → 背景音乐分离」三段串联为可独立、可组合的统一流水线，覆盖抖音/TikTok、B站、小红书、YouTube 等主流平台。下载复用 `yt-dlp`（与 `yt-dlp-downloader` 技能共享同一托管 venv + ffmpeg 7.1）；逐字稿用 `faster-whisper`；BGM 分离用 `demucs`。三者通过 `PlatformAdapter` 平台适配层路由，并按设备算力自适应选择模型档位。

## Prerequisites（路径已做跨机器适配）

```bash
# 受管 Python venv（<用户主目录>/.workbuddy/binaries/python/envs/default/Scripts/python.exe）
PYTHON="<你的用户主目录>/.workbuddy/binaries/python/envs/default/Scripts/python.exe"
SKILL_DIR="<技能解压目录>/th-video-pipeline"
```

- 运行脚本一律用 `$PYTHON` 指向的受管 venv。脚本内部用 `sys.executable`，因此**用哪个 python 跑就用那个环境**，无需写死。
- **ffmpeg 自动探测**：脚本按 `环境变量 FFMPEG` → `<用户主目录>/.workbuddy/binaries/ffmpeg/ffmpeg.exe` → 系统 `PATH` 顺序查找，不再依赖具体用户名。
- **模型权重在首次使用时自动下载**（whisper large-v3 ≈ 1.5GB；demucs 模型数百 MB），无需手动放置。

## 分享给他人 / 首次安装（重要）

本技能的 zip **只包含脚本、requirements.txt 与文档，不含 Python 依赖与模型权重**。收到技能的人按以下顺序操作即可：

```bash
# 1) 装依赖（torch + requirements.txt 锁版本，装完自动自检导入与 ffmpeg）
"$PYTHON" "$SKILL_DIR/scripts/pipeline.py" setup          # CPU 版（默认，体积小）
# 有 NVIDIA GPU 想用 CUDA 加速：
"$PYTHON" "$SKILL_DIR/scripts/pipeline.py" setup --gpu

# 2) 预载 ASR 模型（推荐，国内网络自动切换 hf-mirror 镜像并关闭 xet）
"$PYTHON" "$SKILL_DIR/scripts/pipeline.py" prefetch --whisper base

# 3) 正常使用 run / download / transcribe / separate
```

不预载也可以——首次 `run` 时会自动联网下载模型权重并缓存到用户主目录，之后复用。

## When to use

- 用户要"下载视频并生成逐字稿 / 字幕 / 台词稿"。
- 用户要"把视频里的人声和背景音乐分开 / 提取 BGM / 消原唱留伴奏"。
- 用户要从抖音、B站、小红书、YouTube 等获取素材并做二次创作。
- 这是 `yt-dlp-downloader` 的能力超集：纯下载场景也可直接用，且额外提供转写与分离。

## Quick Start

### 1. 全流程（下载 + 逐字稿 + BGM 分离，默认 standard 档）

```bash
PYTHON="<你的用户主目录>/.workbuddy/binaries/python/envs/default/Scripts/python.exe"
SKILL_DIR="<技能解压目录>/th-video-pipeline"
"$PYTHON" "$SKILL_DIR/scripts/pipeline.py" run \
  --url "VIDEO_URL" --out "C:/path/to/output" --tier standard --lang zh
```

产物（输出目录内）：
- `result.json`：全流程结构化摘要
- `*.mp4` / `*.wav`：原始视频与音轨
- `transcript/`：`*.srt` `*.vtt` `*.txt` 逐字稿
- `stems/`：`<name>_vocals.wav`（人声）与 `<name>_bgm.wav`（背景音乐）

### 2. 仅下载

```bash
"$PYTHON" "$SKILL_DIR/scripts/pipeline.py" download --url "URL" --out "DIR" [--audio-only]
```

### 3. 仅逐字稿（对已有音频）

```bash
"$PYTHON" "$SKILL_DIR/scripts/pipeline.py" transcribe --audio "AUDIO.wav" --out "DIR" --model large-v3 --lang zh
# 无 GPU 的机器显式指定 cpu（缺 CUDA 库时脚本也会自动回退 cpu）：
#   ... transcribe ... --device cpu
# 离线/自定义权重：--model 直接传本地模型目录
#   ... transcribe ... --model "C:/models/faster-whisper-base"
```

### 4. 仅 BGM 分离（对已有音频）

```bash
"$PYTHON" "$SKILL_DIR/scripts/pipeline.py" separate --audio "AUDIO.wav" --out "DIR" --model htdemucs
# 离线/内网：先手动下载 htdemucs 的 .th 权重，再用 --repo 指定目录
#   ... separate ... --repo "C:/models/demucs"
```

## 算力自适应三档（--tier）

| 档位 | Whisper 模型 | Demucs 模型 | 适用 |
|---|---|---|---|
| `light` | base (int8) | htdemucs | 纯 CPU / 低配，速度优先 |
| `standard`（默认） | large-v3 / turbo | htdemucs | 质量与速度平衡 |
| `precise` | large-v3 | htdemucs_ft | 有 GPU，追求最高分离质量 |

## 平台适配层（PlatformAdapter）

`pipeline.py` 内的 `ADAPTERS` 按 URL 路由到 douyin / xiaohongshu / bilibili / youtube，默认回退到 yt-dlp 通用提取器。各平台可配置专用工具环境变量以实现平台特有诉求（如抖音去水印、B站大会员）：

- `TH_DOUYIN_CMD`：抖音专用下载命令（支持 `{url}` `{out}` 占位符）
- `TH_XHS_CMD`：小红书专用（如 XHS-Downloader）
- `TH_BILI_CMD`：B站专用（如 BBDown，支持弹幕/大会员/去水印）

未配置时一律走 yt-dlp，保证开箱即用。新增平台 = 在 `ADAPTERS` 中加一项。

## 接口与数据流（详见 references/architecture.md）

- 输入：`VideoURL` → 平台路由 → `VideoAsset{video_path, audio_path, title}`
- 逐字稿：`Audio` → `TranscriptResult{srt, vtt, txt, language, device, segments}`
- 分离：`Audio` → `StemResult{vocals, bgm}`
- 三模块幂等、可独立调用，也可经 `run` 串联；`result.json` 汇总。

## 错误处理与容错（run 编排）

- **分级容错**：`run` 各阶段独立 try/except——任一阶段失败不中断其余阶段；
  错误写入 `result.json` 的 `stages.<阶段>.error`，并以 `status` 汇总：
  `ok`（全部成功）/ `partial`（部分成功）/ `failed`（下载失败）。
- **CUDA 自动回退**：`--device auto` 时若系统缺 cublas/cudnn 库，ASR 自动回退 cpu 并继续，不会崩溃。
- **Windows 重跑安全**：下载已启用 `overwrites`，输出目录有同名残留文件时直接覆盖，不会报 `FileExistsError`。
- **错误透出**：`separate` 失败时会给出 demucs 原始输出尾部与针对性提示（如模型源不可达）。

## 国内网络与离线适配（重要）

| 问题 | 现象 | 解法 |
|---|---|---|
| Whisper 模型下不动 | huggingface.co 超时 | `prefetch` 自动切换 `hf-mirror.com`；或手动 `HF_ENDPOINT=https://hf-mirror.com` |
| 镜像下载 401 | xet CAS 服务器未代理 | 脚本 `prefetch` 已默认 `HF_HUB_DISABLE_XET=1`；手动运行 `run/transcribe` 时也建议设该环境变量 |
| 完全离线用 ASR | 无网 | `--asr-model <本地模型目录>`（`run`）或 `--model <本地目录>`（`transcribe`） |
| demucs 模型下不动 | dl.fbaipublicfiles.com 403 | 手动下载 `.th` 权重后用 `--demucs-repo <目录>`（run）或 `--repo <目录>`（separate） |
| 无 GPU 机器报错 | cublas64_xx.dll 缺失 | 加 `--device cpu`（auto 时也会自动回退，不会崩） |
| 平台需登录/会员 | 412 / 403 / 需 Cookie | 配置 `TH_BILI_CMD` 等专用工具环境变量，或 yt-dlp `--cookies` |

## Important Notes

- **合规风险**：仅下载拥有版权或已获授权的素材；逐字稿/分离产物用于二次创作须遵守各平台及著作权规定。
- **模型首载**：standard/precise 首次运行会下载数百 MB~1.5GB 权重，需联网与磁盘空间。
- **会员内容**：年龄限制/大会员内容通过 `TH_BILI_CMD`（BBDown + cookie）或 yt-dlp 的 `--cookies` / `--cookies-from-browser` 处理。
- **与 yt-dlp-downloader 关系**：本技能复用同一套受管 Python venv + ffmpeg 机制（是 yt-dlp-downloader 的能力超集）。分享给他人时，若对方已有 yt-dlp-downloader 技能则 venv 已具备 yt-dlp；否则按上方 `setup` 一次装齐依赖即可。

## Reference

架构、接口契约与档位取舍详见 `references/architecture.md`。
