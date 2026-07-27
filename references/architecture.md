# th-video-pipeline 架构与接口契约

> 配套《多平台视频下载 Skill 技术方案》的落地参考。本文件供 Claude 在执行时按需读取，描述分层架构、模块接口与数据契约。

## 1. 分层架构

```
入口层(CLI / 对话意图)
        │
平台适配层 PlatformAdapter  ──  URL 路由 → douyin/xiaohongshu/bilibili/youtube/default
        │                       平台特有诉求经专用工具环境变量兜底(yt-dlp 通用回退)
处理流水线(三模块幂等，可独立/串联)
   ├─ 下载模块   yt-dlp        → VideoAsset
   ├─ 逐字稿模块 faster-whisper → TranscriptResult
   └─ 分离模块   demucs        → StemResult
        │
基础设施  ffmpeg 7.1 (合并/转码/音轨抽取)
```

## 2. 模块接口契约（Python 函数签名）

### 下载模块 `download(url, out_dir, audio_only=False) -> dict`
返回：
```json
{
  "adapter": "bilibili",
  "url": "...",
  "video_path": "C:/out/abc.mp4 | null",
  "audio_path": "C:/out/abc.wav",   // 下游 ASR/分离的统一输入
  "title": "视频标题"
}
```
- 仅视频时自动用 ffmpeg 抽取 44.1k 立体声 wav 供下游。
- 专用工具路径：`TH_DOUYIN_CMD` / `TH_XHS_CMD` / `TH_BILI_CMD`，支持 `{url}` `{out}` 占位符。

### 逐字稿模块 `transcribe(audio, out_dir, model="large-v3", lang=None, device="auto") -> dict`
返回：
```json
{
  "language": "zh",
  "device": "cpu",
  "segments": 123,
  "duration": 312.5,
  "srt": "C:/out/transcript/abc.srt",
  "vtt": "C:/out/transcript/abc.vtt",
  "txt": "C:/out/transcript/abc.txt"
}
```
- 模型：`base / small / medium / large-v3 / turbo` 或**本地模型目录路径**（离线/自定义权重）。
- `device=auto` 时 CUDA 库（cublas/cudnn）缺失自动回退 cpu，不崩溃；`compute_type="auto"`（CPU→int8，GPU→float16）。
- 内置 VAD 过滤静音段；`lang=None` 时自动检测。

### 分离模块 `separate(audio, out_dir, model="htdemucs", device=None, repo=None) -> dict`
返回：
```json
{
  "model": "htdemucs",
  "vocals": "C:/out/stems/abc_vocals.wav",  // 人声
  "bgm": "C:/out/stems/abc_bgm.wav"        // 背景音乐 = no_vocals 伴奏
}
```
- 用 `--two-stems=vocals` 直接产出 `vocals` 与 `no_vocals`(即 BGM)。
- `device`：cpu/cuda，默认 None 交给 demucs 自动判断；`repo`：本地 `.th` 模型目录（离线/内网，绕过模型 CDN）。
- 失败时透出 demucs 原始输出尾部并给出针对性提示（如模型源不可达→用本地 repo）。
- 模型选型：`htdemucs`(平衡) / `htdemucs_ft`(高精) / `spleeter` 思路可换轻量档。

## 3. 全流程数据流（`run`）

```
URL
 │ route_platform()
 ▼
[下载] yt-dlp / 专用工具 → VideoAsset{video_path, audio_path}
 │                                            │
 │                               ffmpeg 抽取 wav
 ▼                                            ▼
[逐字稿] faster-whisper(audio_path) → TranscriptResult{srt,vtt,txt}
 ▼
[分离]   demucs(audio_path) → StemResult{vocals, bgm}
 ▼
result.json (结构化汇总，供下游消费/再创作)
```

### 3.1 容错策略（run 编排）

- 各阶段独立 try/except，互不阻断；失败写入 `stages.<阶段>.error`。
- `result.json.status`：`ok`（全部成功）/ `partial`（部分成功）/ `failed`（下载失败）。
- 下载启用 `overwrites`，Windows 上重复运行不触发 `FileExistsError`。
- 生命周期子命令：`setup`（装依赖+自检）、`prefetch`（预载 Whisper，国内自动 hf-mirror + 禁 xet）。

## 4. 算力自适应档位

| 档位 | Whisper | Demucs | 设备 |
|---|---|---|---|
| light | base(int8) | htdemucs | 纯 CPU |
| standard | large-v3/turbo | htdemucs | 默认 |
| precise | large-v3 | htdemucs_ft | GPU |

## 5. 技术选型取舍速查

- 下载引擎：**yt-dlp**（970+ 提取器、更新最勤）为主；抖音/小红书/ B站 平台特有诉求用专项工具（`TH_*_CMD`）兜底。
- ASR：**faster-whisper**（CTranslate2，4–8x 加速、内置 VAD）；需词级时间戳/说话人分离升级 WhisperX；纯 CPU 降级 whisper.cpp。
- 分离：**Demucs htdemucs_ft**（人声 SDR≈8.7dB，工程可用性强）；批量/低配用 Spleeter；追求 SOTA(~10.9dB) 用 BS-RoFormer。
- 全部复用 ffmpeg 7.1 做容器合并与音轨抽取。

## 6. 合规提示

仅处理已授权素材；逐字稿与分轨用于二次创作须遵守平台条款与著作权法。会员/年龄限制内容通过 cookie 或专用工具（BBDown）处理。
