#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
th-video-pipeline — 多平台视频下载 + 逐字稿(ASR) + 背景音乐(BGM)分离 统一流水线。

架构（与技术方案文档一致）：
    入口层 → 平台适配层(PlatformAdapter 路由) → 处理流水线(下载→ASR→分离，三模块幂等可独立/串联)

依赖（均位于托管 Python venv，ffmpeg 7.1 已内置）：
    - yt-dlp        : 统一下载引擎
    - faster-whisper: 语音识别(逐字稿)
    - demucs        : 音轨分离(人声/伴奏)

算力自适应三档（--tier）：
    light    : whisper base(int8) + demucs htdemucs        —— 纯 CPU / 低配
    standard : whisper large-v3/turbo + demucs htdemucs    —— 默认
    precise  : whisper large-v3 + demucs htdemucs_ft       —— GPU / 高精

用法：
    python pipeline.py setup      [--gpu]                     # 首次安装依赖（分享后第一步）
    python pipeline.py prefetch   [--whisper base]            # 预载 ASR 模型（国内自动走镜像）
    python pipeline.py run       --url URL --out DIR [--tier standard] [--lang zh] [--device cpu]
                                 [--asr-model DIR] [--demucs-repo DIR] [--no-transcribe] [--no-separate] [--audio-only]
    python pipeline.py download  --url URL --out DIR [--audio-only]
    python pipeline.py transcribe --audio AUDIO --out DIR [--model large-v3] [--lang zh] [--device cpu]
    python pipeline.py separate   --audio AUDIO --out DIR [--model htdemucs] [--device cpu] [--repo DIR]
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# 托管环境路径（跨用户/跨机器可移植）
#   - PYTHON 用 sys.executable：脚本由哪个 venv 的 python 运行，就用那个环境
#   - ffmpeg 通过 find_ffmpeg() 自动探测，不再写死具体用户名
# ---------------------------------------------------------------------------
SKILL_DIR = Path(__file__).resolve().parent.parent
PYTHON = sys.executable  # 本脚本应在此托管 venv 内运行


def find_ffmpeg() -> str:
    """跨用户/跨机器定位 ffmpeg：环境变量 FFMPEG > 受管目录 > PATH。

    受管 ffmpeg 位于 <用户主目录>/.workbuddy/binaries/ffmpeg/ffmpeg.exe，
    因此不再写死具体用户名，分享给他人才可用。
    """
    if os.environ.get("FFMPEG"):
        return os.environ["FFMPEG"]
    candidates = [
        Path.home() / ".workbuddy" / "binaries" / "ffmpeg" / "ffmpeg.exe",
        Path.home() / ".workbuddy" / "binaries" / "ffmpeg" / "bin" / "ffmpeg",
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    found = shutil.which("ffmpeg")
    if found:
        return found
    return "ffmpeg"  # 兜底，依赖 PATH

# ---------------------------------------------------------------------------
# 平台适配层：PlatformAdapter 抽象
#   每个适配器提供：匹配规则(match)、yt-dlp 选项(ydl_opts)、可选专用引擎钩子。
#   新增平台 = 新增一项；yt-dlp 覆盖不了的诉求用 special_engine 兜底。
# ---------------------------------------------------------------------------
ADAPTERS = {
    "douyin": {
        "match": [r"douyin\.com", r"iesdouyin", r"tiktok\.com"],
        # 抖音去水印可挂专用工具，见 TH_DOIYIN_CMD 环境变量；否则走 yt-dlp
        "special_env": "TH_DOUYIN_CMD",
        "ydl_opts": {"format": "bv*+ba/b", "merge_output_format": "mp4"},
    },
    "xiaohongshu": {
        "match": [r"xiaohongshu\.com", r"xhslink\.com"],
        "special_env": "TH_XHS_CMD",  # 如 XHS-Downloader
        "ydl_opts": {"format": "bv*+ba/b", "merge_output_format": "mp4"},
    },
    "bilibili": {
        "match": [r"bilibili\.com", r"b23\.tv"],
        "special_env": "TH_BILI_CMD",  # 如 BBDown（大会员/弹幕/去水印）
        "ydl_opts": {"format": "bv*+ba/b", "merge_output_format": "mp4"},
    },
    "youtube": {
        "match": [r"youtube\.com", r"youtu\.be"],
        "special_env": None,
        "ydl_opts": {"format": "bv*+ba/b", "merge_output_format": "mp4"},
    },
}


def route_platform(url: str) -> str:
    """根据 URL 路由到对应平台适配器，默认回退到 default(yt-dlp 通用)。"""
    for name, cfg in ADAPTERS.items():
        for pat in cfg["match"]:
            if re.search(pat, url):
                return name
    return "default"


def _special_engine_cmd(adapter_name: str, url: str, out_dir: Path):
    """若配置了专用工具环境变量，返回 (命令模板, 是否由本函数负责完整下载)。"""
    cfg = ADAPTERS.get(adapter_name, {})
    env_key = cfg.get("special_env")
    if not env_key:
        return None
    cmd = os.environ.get(env_key)
    if not cmd:
        return None
    # 支持 {url} {out} 占位符
    return cmd.replace("{url}", url).replace("{out}", str(out_dir))


# ---------------------------------------------------------------------------
# 模块 1：下载
# ---------------------------------------------------------------------------
def download(url: str, out_dir: Path, audio_only: bool = False) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    adapter_name = route_platform(url)
    print(f"[download] 平台路由 -> {adapter_name}  ({url})")

    # 优先使用专用工具（若配置了环境变量）
    special = _special_engine_cmd(adapter_name, url, out_dir)
    if special:
        print(f"[download] 使用专用引擎: {adapter_name}")
        subprocess.run(special, shell=True, check=True, cwd=str(out_dir))
        # 专用工具下载后，扫描输出目录定位媒体文件
        media = _scan_media(out_dir)
        return _finalize_download(out_dir, media, adapter_name, url, audio_only)

    import yt_dlp

    cfg = ADAPTERS.get(adapter_name, {}).get("ydl_opts", {})
    ydl_opts = {
        "outtmpl": str(out_dir / "%(id)s.%(ext)s"),
        "ffmpeg_location": find_ffmpeg(),
        "writeinfojson": True,
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": False,
        # Windows 上 os.rename 不能覆盖已存在文件，重复运行会因残留 info.json 报错；
        # overwrites 让 yt-dlp 直接覆盖，保证输出目录可重复写入
        "overwrites": True,
    }
    if audio_only:
        ydl_opts.update({
            "format": "bestaudio/best",
            "postprocessors": [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "wav",
                "preferredquality": "0",
            }],
        })
    else:
        ydl_opts["format"] = cfg.get("format", "bv*+ba/b")
        ydl_opts["merge_output_format"] = cfg.get("merge_output_format", "mp4")

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except Exception as e:
        raise RuntimeError(
            f"下载失败({adapter_name}): {e}\n"
            f"提示：若该平台需要登录/Cookie，可配置专用工具环境变量 "
            f"{ADAPTERS.get(adapter_name, {}).get('special_env') or '(无)'}，"
            f"或检查网络连通性后重试。") from e

    # 通过 info 定位实际文件
    files = []
    for d in (info.get("requested_downloads") or []):
        fp = d.get("filepath")
        if fp and Path(fp).exists():
            files.append(Path(fp))
    if not files:
        files = _scan_media(out_dir)
    return _finalize_download(out_dir, files, adapter_name, url, audio_only, info=info)


def _scan_media(out_dir: Path):
    exts = (".mp4", ".webm", ".mkv", ".mov", ".flv", ".wav", ".m4a", ".mp3")
    return sorted([p for p in out_dir.iterdir() if p.suffix.lower() in exts],
                  key=lambda p: p.stat().st_mtime, reverse=True)


def _finalize_download(out_dir, media, adapter_name, url, audio_only, info=None):
    video_path = None
    audio_path = None
    for p in media:
        if p.suffix.lower() in (".wav", ".m4a", ".mp3"):
            audio_path = p
        elif video_path is None:
            video_path = p
    # 若只拿到视频，提取一份 wav 供下游使用
    if video_path and not audio_path:
        audio_path = _extract_wav(video_path, out_dir, sr=44100)
    title = (info or {}).get("title") or (video_path and video_path.stem) or "media"
    return {
        "adapter": adapter_name,
        "url": url,
        "video_path": str(video_path) if video_path else None,
        "audio_path": str(audio_path) if audio_path else None,
        "title": title,
    }


def _extract_wav(src: Path, out_dir: Path, sr: int = 44100) -> Path:
    out = out_dir / f"{src.stem}.wav"
    subprocess.run([
        find_ffmpeg(), "-y", "-i", str(src),
        "-vn", "-ac", "2", "-ar", str(sr),
        str(out),
    ], check=True, capture_output=True)
    return out


# ---------------------------------------------------------------------------
# 模块 2：逐字稿(ASR)
# ---------------------------------------------------------------------------
def _load_whisper(model, device):
    """加载 Whisper 模型；CUDA 库缺失（cublas/cudnn）时自动回退到 CPU。

    兼容性要点：device="auto" 在"检测到 CUDA 设备但系统缺 cublas64_xx.dll"
    的机器上会直接抛 RuntimeError，这里兜底为 cpu，避免用户手动干预。
    """
    from faster_whisper import WhisperModel
    try:
        return WhisperModel(model, device=device, compute_type="auto"), device
    except RuntimeError as e:
        msg = str(e).lower()
        if device != "cpu" and any(k in msg for k in ("cublas", "cudnn", "cuda")):
            print(f"[asr] device={device} 初始化失败({e}); 自动回退到 cpu")
            return WhisperModel(model, device="cpu", compute_type="auto"), "cpu"
        raise


def _transcribe_once(model_path, audio, out_dir, lang, device):
    """加载模型并完整执行一次转写（构造+推理）。

    注意：CUDA 惰性初始化，cublas/cudnn 缺失的报错可能发生在首次 encode
    而非构造时，因此该函数的调用方需在推理阶段也做回退。
    """
    whisper_model, used = _load_whisper(model_path, device)
    segments, info = whisper_model.transcribe(
        str(audio), language=lang, vad_filter=True, word_timestamps=False,
    )
    seg_list = [{
        "start": round(seg.start, 2),
        "end": round(seg.end, 2),
        "text": seg.text.strip(),
    } for seg in segments]

    base = out_dir / f"{audio.stem}"
    _write_srt(base.with_suffix(".srt"), seg_list)
    _write_vtt(base.with_suffix(".vtt"), seg_list)
    _write_txt(base.with_suffix(".txt"), seg_list)

    detected = lang or (info.language if info else None)
    duration = round(info.duration, 2) if info else None
    return used, detected, len(seg_list), duration, base


def transcribe(audio: Path, out_dir: Path, model: str = "large-v3",
               lang: str = None, device: str = "auto") -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"[asr] 加载模型 {model} (device={device}, compute_type=auto) ...")
    try:
        used_device, detected, n_seg, duration, base = _transcribe_once(
            model, audio, out_dir, lang, device)
    except RuntimeError as e:
        msg = str(e).lower()
        if device != "cpu" and any(k in msg for k in ("cublas", "cudnn", "cuda")):
            print(f"[asr] device={device} 推理失败({e}); 自动回退到 cpu 重试")
            used_device, detected, n_seg, duration, base = _transcribe_once(
                model, audio, out_dir, lang, "cpu")
        else:
            raise

    print(f"[asr] 识别语言: {detected}, 段数: {n_seg} (device={used_device})")
    return {
        "language": detected,
        "device": used_device,
        "segments": n_seg,
        "duration": duration,
        "srt": str(base.with_suffix(".srt")),
        "vtt": str(base.with_suffix(".vtt")),
        "txt": str(base.with_suffix(".txt")),
    }


def _fmt_ts(t):
    h = int(t // 3600); m = int((t % 3600) // 60); s = t % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}"


def _write_srt(path: Path, segs):
    with open(path, "w", encoding="utf-8") as f:
        for i, s in enumerate(segs, 1):
            f.write(f"{i}\n{_fmt_ts(s['start'])} --> {_fmt_ts(s['end'])}\n{s['text']}\n\n")


def _write_vtt(path: Path, segs):
    with open(path, "w", encoding="utf-8") as f:
        f.write("WEBVTT\n\n")
        for i, s in enumerate(segs, 1):
            f.write(f"{i}\n{_fmt_ts(s['start']).replace('.', ',')} --> "
                    f"{_fmt_ts(s['end']).replace('.', ',')}\n{s['text']}\n\n")


def _write_txt(path: Path, segs):
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(s["text"] for s in segs))


# ---------------------------------------------------------------------------
# 模块 3：背景音乐(BGM)分离
# ---------------------------------------------------------------------------
def separate(audio: Path, out_dir: Path, model: str = "htdemucs",
             device: str = None, repo: str = None) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    # demucs 以 --two-stems=vocals 产出 vocals.wav + no_vocals.wav(即 BGM 伴奏)
    tmp = out_dir / "_demucs_out"
    cmd = [PYTHON, "-m", "demucs", "-n", model,
           "--two-stems", "vocals", "-o", str(tmp)]
    if device:
        cmd += ["-d", device]          # cpu / cuda；默认 None 交给 demucs 自动判断
    if repo:
        cmd += ["--repo", repo]        # 本地 .th 模型目录（离线/内网环境）
    cmd += [str(audio)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        tail = (r.stderr or r.stdout or "")[-600:]
        raise RuntimeError(
            f"demucs 分离失败(exit={r.returncode})。常见原因：模型源 "
            f"dl.fbaipublicfiles.com 在当前网络不可达——可先手动下载 {model} 的 "
            f".th 权重并用 --demucs-repo 指定本地目录。原始输出: {tail}")

    # 定位产物： tmp/<model>/<stem>/vocals.wav, no_vocals.wav
    stem = audio.stem
    found = {"vocals": None, "bgm": None}
    for wav in tmp.rglob("*.wav"):
        low = wav.name.lower()
        if "no_vocals" in low or "accompaniment" in low:
            found["bgm"] = wav
        elif "vocals" in low:
            found["vocals"] = wav
    dest_vocals = out_dir / f"{stem}_vocals.wav"
    dest_bgm = out_dir / f"{stem}_bgm.wav"
    if found["vocals"]:
        shutil.copy(found["vocals"], dest_vocals)
    if found["bgm"]:
        shutil.copy(found["bgm"], dest_bgm)
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"[separate] 人声: {dest_vocals.name}, BGM: {dest_bgm.name}")
    return {
        "model": model,
        "vocals": str(dest_vocals) if found["vocals"] else None,
        "bgm": str(dest_bgm) if found["bgm"] else None,
    }


# ---------------------------------------------------------------------------
# 算力自适应档位
# ---------------------------------------------------------------------------
TIERS = {
    "light":    {"whisper": "base",      "demucs": "htdemucs"},
    "standard": {"whisper": "large-v3",  "demucs": "htdemucs"},
    "precise":  {"whisper": "large-v3",  "demucs": "htdemucs_ft"},
}


# ---------------------------------------------------------------------------
# 编排：run
# ---------------------------------------------------------------------------
def _write_summary(out_dir: Path, result: dict):
    summary = out_dir / "result.json"
    summary.write_text(json.dumps(result, ensure_ascii=False, indent=2),
                       encoding="utf-8")
    print(f"[done] 结果摘要: {summary}  (status={result.get('status')})")


def run(url, out_dir, tier="standard", lang=None,
        do_transcribe=True, do_separate=True, audio_only=False,
        device="auto", asr_model=None, demucs_repo=None):
    """编排：下载 → 逐字稿 → 分离。

    错误处理策略：各阶段独立容错——任一阶段失败不中断其余阶段，
    错误以 stages.<name>.error 形式写入 result.json，并以 status
    （ok / partial / failed）汇总，便于下游判断与重试。
    """
    out_dir = Path(out_dir)
    t = TIERS.get(tier, TIERS["standard"])
    result = {"url": url, "tier": tier, "status": "ok", "stages": {}}

    try:
        dl = download(url, out_dir, audio_only=audio_only)
        result["stages"]["download"] = dl
        print(f"[ok] 下载完成: {dl.get('title')}")
    except Exception as e:
        print(f"[error] {e}")
        result["status"] = "failed"
        result["stages"]["download"] = {"error": str(e)}
        _write_summary(out_dir, result)
        return result

    if do_transcribe and dl.get("audio_path"):
        try:
            model = asr_model or t["whisper"]
            tr = transcribe(Path(dl["audio_path"]), out_dir / "transcript",
                            model=model, lang=lang, device=device)
            result["stages"]["transcribe"] = tr
        except Exception as e:
            print(f"[error] 逐字稿失败: {e}")
            result["status"] = "partial"
            result["stages"]["transcribe"] = {"error": str(e)}

    if do_separate and dl.get("audio_path"):
        try:
            sp = separate(Path(dl["audio_path"]), out_dir / "stems",
                          model=t["demucs"],
                          device=(device if device in ("cpu", "cuda") else None),
                          repo=demucs_repo)
            result["stages"]["separate"] = sp
        except Exception as e:
            print(f"[error] 分离失败: {e}")
            result["status"] = "partial"
            result["stages"]["separate"] = {"error": str(e)}

    _write_summary(out_dir, result)
    return result


# ---------------------------------------------------------------------------
# 一键安装依赖（分享给他人时用）
# ---------------------------------------------------------------------------
def setup(gpu: bool = False):
    """在当前 python 环境安装本技能依赖（torch + requirements.txt）。

    默认安装 CPU 版 torch 以控制体积；有 GPU 的用户加 --gpu 装 CUDA 版。
    模型权重不在此安装——首次 run 时自动下载，或用 `prefetch` 预载。
    """
    # 1) torch / torchaudio（CPU 或 CUDA 版）
    if gpu:
        torch_cmd = [PYTHON, "-m", "pip", "install", "--upgrade", "pip",
                     "torch", "torchaudio"]
    else:
        torch_cmd = [PYTHON, "-m", "pip", "install", "--upgrade", "pip",
                     "torch", "torchaudio",
                     "--index-url", "https://download.pytorch.org/whl/cpu"]
    print("[setup] 1/2 安装 torch/torchaudio ...")
    subprocess.run(torch_cmd, check=True)

    # 2) 技能依赖（优先按 requirements.txt 锁版本安装）
    req = SKILL_DIR / "requirements.txt"
    print("[setup] 2/2 安装技能依赖 ...")
    if req.exists():
        subprocess.run([PYTHON, "-m", "pip", "install", "-r", str(req)],
                       check=True)
    else:  # 兜底：requirements.txt 缺失时按包名安装
        subprocess.run([PYTHON, "-m", "pip", "install",
                        "yt-dlp", "faster-whisper", "demucs"], check=True)

    # 3) 自检：导入验证 + ffmpeg 探测
    all_ok = True
    for mod in ("yt_dlp", "faster_whisper", "demucs", "torch"):
        try:
            __import__(mod)
            print(f"[setup] 导入检查 {mod}: OK")
        except Exception as e:
            all_ok = False
            print(f"[setup] 导入检查 {mod}: FAIL ({e})")
    print(f"[setup] ffmpeg: {find_ffmpeg()}")
    print("[setup] " + ("全部就绪。" if all_ok else "完成，但有导入失败项，请检查上方日志。"))
    print("[setup] 提示：国内网络建议先预载模型 → "
          "python pipeline.py prefetch --whisper base")
    print("          无 GPU 的机器运行时加 --device cpu（CUDA 库缺失时也会自动回退 cpu）。")


def prefetch(whisper: str = "base"):
    """预下载 Whisper 模型到本地缓存（避免运行时联网失败）。

    国内网络适配：huggingface.co 不可达时自动切换到 hf-mirror.com 镜像，
    并默认关闭 xet 传输（镜像不代理 CAS 服务器，否则会 401）。
    demucs 模型源 dl.fbaipublicfiles.com 在部分网络不可达，不在此下载；
    可手动下载 .th 权重后用 separate/run 的 --demucs-repo 指定本地目录。
    """
    import urllib.request
    if not os.environ.get("HF_ENDPOINT"):
        try:
            urllib.request.urlopen("https://huggingface.co", timeout=5)
            print("[prefetch] huggingface.co 可达，直连下载")
        except Exception:
            os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"
            print("[prefetch] huggingface.co 不可达，切换镜像 hf-mirror.com")
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

    from huggingface_hub import snapshot_download
    repo = f"Systran/faster-whisper-{whisper}"
    print(f"[prefetch] 下载 {repo} ...")
    path = snapshot_download(repo)
    print(f"[prefetch] 完成: {path}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="th-video-pipeline")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="下载+逐字稿+分离 全流程")
    p_run.add_argument("--url", required=True)
    p_run.add_argument("--out", required=True)
    p_run.add_argument("--tier", default="standard", choices=list(TIERS))
    p_run.add_argument("--lang", default=None, help="强制语言, 如 zh / en")
    p_run.add_argument("--device", default="auto", choices=["auto", "cpu", "cuda"],
                       help="ASR 推理设备；无 GPU 的机器用 cpu 避免 cublas 报错")
    p_run.add_argument("--asr-model", default=None,
                       help="覆盖 ASR 模型：可传本地模型目录路径（离线/自定义权重）")
    p_run.add_argument("--demucs-repo", default=None,
                       help="demucs 本地 .th 模型目录（离线/内网环境，免联网取模型）")
    p_run.add_argument("--no-transcribe", action="store_true")
    p_run.add_argument("--no-separate", action="store_true")
    p_run.add_argument("--audio-only", action="store_true")

    p_dl = sub.add_parser("download", help="仅下载")
    p_dl.add_argument("--url", required=True)
    p_dl.add_argument("--out", required=True)
    p_dl.add_argument("--audio-only", action="store_true")

    p_tr = sub.add_parser("transcribe", help="仅逐字稿")
    p_tr.add_argument("--audio", required=True)
    p_tr.add_argument("--out", required=True)
    p_tr.add_argument("--model", default="large-v3")
    p_tr.add_argument("--lang", default=None)
    p_tr.add_argument("--device", default="auto", choices=["auto", "cpu", "cuda"])

    p_sp = sub.add_parser("separate", help="仅 BGM 分离")
    p_sp.add_argument("--audio", required=True)
    p_sp.add_argument("--out", required=True)
    p_sp.add_argument("--model", default="htdemucs")
    p_sp.add_argument("--device", default=None,
                      help="demucs 推理设备 cpu/cuda，默认交给 demucs 自动判断")
    p_sp.add_argument("--repo", default=None,
                      help="demucs 本地 .th 模型目录（离线/内网环境）")

    p_setup = sub.add_parser("setup", help="安装依赖（分享给他人时首次运行）")
    p_setup.add_argument("--gpu", action="store_true", help="安装 CUDA 版 torch（有 GPU 时）")

    p_pf = sub.add_parser("prefetch", help="预下载 Whisper 模型（国内网络自动走镜像）")
    p_pf.add_argument("--whisper", default="base",
                      help="tiny/base/small/medium/large-v3 等")

    args = ap.parse_args()
    if args.cmd == "run":
        run(args.url, args.out, args.tier, args.lang,
            not args.no_transcribe, not args.no_separate, args.audio_only,
            device=args.device, asr_model=args.asr_model,
            demucs_repo=args.demucs_repo)
    elif args.cmd == "download":
        print(json.dumps(download(args.url, Path(args.out), args.audio_only),
                         ensure_ascii=False, indent=2))
    elif args.cmd == "transcribe":
        print(json.dumps(transcribe(Path(args.audio), Path(args.out),
                         args.model, args.lang, device=args.device),
                         ensure_ascii=False, indent=2))
    elif args.cmd == "separate":
        print(json.dumps(separate(Path(args.audio), Path(args.out), args.model,
                         device=args.device, repo=args.repo),
                         ensure_ascii=False, indent=2))
    elif args.cmd == "setup":
        setup(gpu=args.gpu)
    elif args.cmd == "prefetch":
        prefetch(whisper=args.whisper)


if __name__ == "__main__":
    main()
