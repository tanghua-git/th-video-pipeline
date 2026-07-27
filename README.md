# th-video-pipeline

多平台视频下载 + 逐字稿（语音识别）+ 背景音乐分离 一体化 WorkBuddy Skill。

> `th` 为用户姓名头字母标识。本 Skill 是 `yt-dlp-downloader` 能力的超集：在统一下载引擎之上，补齐「结构化加工」两段——可搜索的逐字稿、可二次创作的纯人声 / 伴奏分轨。

## 能力

- **下载**：`yt-dlp` 统一下载引擎，覆盖抖音 / B站 / 小红书 / YouTube 等 970+ 站点；平台特有诉求（去水印、大会员等）由专项工具经环境变量兜底。
- **逐字稿（ASR）**：`faster-whisper`（CTranslate2，4–8x 加速、内置 VAD），输出 `srt / vtt / txt`。
- **背景音乐分离**：`demucs`（默认 `htdemucs`，取 `no_vocals` 即 BGM），输出 `vocals.wav` 与 `bgm.wav`。
- **统一编排**：`run` 串联三段；各模块幂等、可独立调用（`download` / `transcribe` / `separate`）。

## 快速开始

```bash
# 1) 安装依赖（CPU 版默认；有 GPU 加 --gpu）
python scripts/pipeline.py setup

# 2) 预载模型（国内网络自动走 hf-mirror 镜像并关闭 xet）
python scripts/pipeline.py prefetch --tier standard

# 3) 一条链接跑全流程
python scripts/pipeline.py run \
  --url "视频URL" --out "./out" --tier standard --lang zh
```

## 子命令

| 命令 | 作用 |
|---|---|
| `run` | 下载 + 逐字稿 + 分离 全流程编排 |
| `download` | 仅下载 |
| `transcribe` | 仅逐字稿（对已有音频） |
| `separate` | 仅 BGM 分离（对已有音频） |
| `setup` | 安装 Python 依赖（faster-whisper / demucs / torch） |
| `prefetch` | 预载模型权重（支持国内镜像与离线本地模型） |

更多接口契约与档位说明见 [`SKILL.md`](./SKILL.md) 与 [`references/architecture.md`](./references/architecture.md)。

## 目录结构

```
th-video-pipeline/
├── SKILL.md              # 技能说明与触发词
├── README.md             # 本文件
├── requirements.txt      # 锁定依赖版本
├── scripts/
│   └── pipeline.py       # 核心流水线（6 个子命令）
└── references/
    └── architecture.md   # 分层架构与接口契约
```

## 分享给他人

分发 `th-video-pipeline` 目录（或打包 zip）→ 对方放入 `~/.workbuddy/skills/` → 执行 `setup` → `prefetch` → `run` 即可。模型权重首次运行自动下载（国内走镜像）。

## 合规提示

仅下载你拥有版权或已获授权的视频内容；遵守各平台服务条款与当地法律法规。
