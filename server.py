import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import imageio_ffmpeg
from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
LOCAL_YTDLP = BASE_DIR / "bin" / "yt-dlp"
DOWNLOAD_ROOT = Path(tempfile.gettempdir()) / "yt_downloader_jobs"
DOWNLOAD_ROOT.mkdir(parents=True, exist_ok=True)

YOUTUBE_REGEX = re.compile(
    r"^(https?://)?(www\.|m\.|music\.)?(youtube\.com/(watch\?v=|shorts/|live/|embed/)|youtu\.be/)[\w\-]{6,}"
)
PROGRESS_REGEX = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%(?:\s+of\s+\S+)?(?:\s+at\s+(\S+))?(?:\s+ETA\s+(\S+))?")

app = FastAPI(title="StreamVault YouTube Downloader")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

JOBS: Dict[str, Dict[str, Any]] = {}
JOBS_LOCK = threading.Lock()


def get_ytdlp_bin() -> str:
    if LOCAL_YTDLP.exists():
        return str(LOCAL_YTDLP)
    system_ytdlp = shutil.which("yt-dlp")
    if system_ytdlp:
        return system_ytdlp
    raise RuntimeError("yt-dlp binary not found.")


def get_js_runtime_args() -> List[str]:
    node_path = shutil.which("node") or ("/usr/local/bin/node" if Path("/usr/local/bin/node").exists() else None)
    args: List[str] = ["--remote-components", "ejs:github"]
    if node_path:
        args.extend(["--js-runtimes", f"node:{node_path}"])
    return args


def normalize_to_netscape(raw_text: str) -> str:
    """Convert JSON cookies, headerless Netscape lines, or Cookie header strings to Netscape format."""
    text = raw_text.strip()
    if not text:
        return ""

    # 1. JSON array export (e.g. Cookie-Editor JSON)
    if text.startswith("["):
        try:
            items = json.loads(text)
            lines = ["# Netscape HTTP Cookie File"]
            for c in items:
                if not isinstance(c, dict) or "name" not in c:
                    continue
                domain = str(c.get("domain") or ".youtube.com")
                include_subdomains = "TRUE" if domain.startswith(".") else "FALSE"
                path = str(c.get("path") or "/")
                secure = "TRUE" if c.get("secure") else "FALSE"
                exp = int(float(c.get("expirationDate") or c.get("expiry") or 1893456000))
                name = str(c.get("name", ""))
                value = str(c.get("value", ""))
                lines.append(f"{domain}\t{include_subdomains}\t{path}\t{secure}\t{exp}\t{name}\t{value}")
            return "\n".join(lines) + "\n"
        except Exception:
            pass

    # 2. Already Netscape (with or without header)
    if "\t" in text:
        if text.startswith("# Netscape HTTP Cookie File") or text.startswith("# HTTP Cookie File"):
            return text + "\n"
        return "# Netscape HTTP Cookie File\n" + text + "\n"

    # 3. Raw Cookie header string (e.g. "VISITOR_INFO1_LIVE=...; YSC=...;")
    if "=" in text:
        lines = ["# Netscape HTTP Cookie File"]
        for part in text.split(";"):
            part = part.strip()
            if "=" not in part:
                continue
            name, value = part.split("=", 1)
            lines.append(f".youtube.com\tTRUE\t/\tTRUE\t1893456000\t{name.strip()}\t{value.strip()}")
        if len(lines) > 1:
            return "\n".join(lines) + "\n"

    return text + "\n"


def get_cookie_args() -> List[str]:
    """Return yt-dlp --cookies args from YOUTUBE_COOKIES env var or Render Secret File."""
    raw_cookies = os.environ.get("YOUTUBE_COOKIES", "").strip()
    if not raw_cookies:
        for candidate in (Path("/etc/secrets/cookies.txt"), BASE_DIR / "cookies.txt"):
            if candidate.exists():
                raw_cookies = candidate.read_text(encoding="utf-8", errors="ignore").strip()
                break

    if not raw_cookies:
        return []

    normalized = normalize_to_netscape(raw_cookies)
    if not normalized:
        return []

    cookie_file = Path(tempfile.gettempdir()) / "yt_cookies.txt"
    cookie_file.write_text(normalized, encoding="utf-8")
    return ["--cookies", str(cookie_file)]


def friendly_ytdlp_error(raw_err: str) -> str:
    lower = raw_err.lower()
    if "not a bot" in lower or "sign in to confirm" in lower:
        return (
            "YouTube flagged this cloud server IP for bot verification. "
            "To fix this on Render, export your YouTube cookies (Netscape format) "
            "and add them as a YOUTUBE_COOKIES environment variable or /etc/secrets/cookies.txt Secret File in Render."
        )
    return raw_err


def get_ffmpeg_path() -> str:
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def validate_youtube_url(url: str) -> str:
    url = url.strip()
    if not url or not YOUTUBE_REGEX.match(url):
        raise HTTPException(
            status_code=400,
            detail="Please enter a valid YouTube video, Shorts, or youtu.be link.",
        )
    return url


def format_bytes(num_bytes: Optional[float]) -> str:
    if not num_bytes or num_bytes <= 0:
        return "Est. size"
    units = ["B", "KB", "MB", "GB"]
    size = float(num_bytes)
    for unit in units:
        if size < 1024.0:
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{size:.2f} TB"


def resolution_label(height: int) -> str:
    labels = {
        4320: "8K UHD",
        2160: "4K UHD",
        1440: "2K QHD",
        1080: "Full HD",
        720: "HD",
        480: "SD",
        360: "SD",
        240: "Low",
        144: "Data Saver",
    }
    if height in labels:
        return labels[height]
    if height >= 4000:
        return "8K UHD"
    if height >= 2000:
        return "4K UHD"
    if height >= 1400:
        return "2K QHD"
    if height >= 1000:
        return "Full HD"
    if height >= 700:
        return "HD"
    return "SD"


class InfoRequest(BaseModel):
    url: str


class DownloadRequest(BaseModel):
    url: str
    media_type: str  # "video" or "audio"
    height: Optional[int] = None
    format_id: Optional[str] = None
    bitrate: Optional[int] = 192


@app.get("/", response_class=HTMLResponse)
async def serve_index():
    index_file = STATIC_DIR / "index.html"
    return HTMLResponse(index_file.read_text(encoding="utf-8"))


@app.post("/api/info")
async def fetch_video_info(payload: InfoRequest):
    url = validate_youtube_url(payload.url)

    cmd = [
        get_ytdlp_bin(),
        "--dump-single-json",
        "--no-playlist",
        "--no-warnings",
        *get_js_runtime_args(),
        *get_cookie_args(),
        url,
    ]

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "Failed to extract video info.").strip()
            if "No player URL available" in err:
                fallback_cmd = [
                    *cmd[:-1],
                    "--extractor-args",
                    "youtube:player_client=tv,mweb,web_safari",
                    url,
                ]
                proc = subprocess.run(fallback_cmd, capture_output=True, text=True, timeout=45)
                if proc.returncode != 0:
                    err = (proc.stderr or proc.stdout or "Failed to extract video info.").strip()
                    raise HTTPException(status_code=400, detail=friendly_ytdlp_error(err.splitlines()[-1]))
            else:
                raise HTTPException(status_code=400, detail=friendly_ytdlp_error(err.splitlines()[-1]))
        info = json.loads(proc.stdout)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not fetch video info: {exc}")

    duration = info.get("duration") or 0
    raw_formats = info.get("formats") or []

    # Best audio stream size for merged video+audio size estimate
    audio_streams = [
        f for f in raw_formats
        if f.get("vcodec") == "none" and f.get("acodec") not in (None, "none")
    ]
    best_audio_size = 0
    if audio_streams:
        best_audio = max(audio_streams, key=lambda f: f.get("abr") or 0)
        best_audio_size = best_audio.get("filesize") or best_audio.get("filesize_approx") or 0
        best_audio_abr = best_audio.get("abr") or 128
        if not best_audio_size and duration:
            best_audio_size = int((best_audio_abr * 1000 / 8) * duration)

    # Group best video format per resolution height (from 144p up to 4320p/8K)
    by_height: Dict[int, Dict[str, Any]] = {}
    for f in raw_formats:
        vcodec = f.get("vcodec")
        height = f.get("height")
        if not vcodec or vcodec == "none" or not height:
            continue

        fps = f.get("fps") or 30
        tbr = f.get("tbr") or 0
        ext = f.get("ext") or "mp4"
        is_mp4 = 1 if ext == "mp4" else 0
        has_audio = 1 if f.get("acodec") not in (None, "none") else 0
        score = (fps >= 50, is_mp4, tbr, has_audio)

        existing = by_height.get(height)
        if existing is None or score > existing["_score"]:
            raw_size = f.get("filesize") or f.get("filesize_approx") or 0
            if not raw_size and duration and tbr:
                raw_size = int((tbr * 1000 / 8) * duration)
            total_size = raw_size + (0 if has_audio else best_audio_size)

            by_height[height] = {
                "_score": score,
                "format_id": f.get("format_id"),
                "height": height,
                "width": f.get("width"),
                "resolution": f"{height}p",
                "badge": resolution_label(height),
                "fps": int(round(fps)) if fps else 30,
                "ext": "mp4",
                "vcodec": vcodec.split(".")[0],
                "filesize": total_size,
                "filesize_text": format_bytes(total_size),
                "has_audio": bool(has_audio),
            }

    video_formats: List[Dict[str, Any]] = sorted(
        by_height.values(),
        key=lambda item: item["height"],
        reverse=True,
    )
    for item in video_formats:
        item.pop("_score", None)

    mp3_bitrates = [
        (320, "Studio Quality"),
        (256, "High Quality"),
        (192, "Standard"),
        (128, "Compact"),
        (64, "Data Saver"),
    ]
    audio_formats = []
    for kbps, label in mp3_bitrates:
        est_size = int((kbps * 1000 / 8) * duration) if duration else 0
        audio_formats.append(
            {
                "bitrate": kbps,
                "label": f"{kbps} kbps",
                "badge": label,
                "ext": "mp3",
                "filesize": est_size,
                "filesize_text": format_bytes(est_size),
            }
        )

    return {
        "id": info.get("id"),
        "title": info.get("title") or "YouTube Video",
        "channel": info.get("uploader") or info.get("channel") or "Unknown Channel",
        "duration": duration,
        "view_count": info.get("view_count") or 0,
        "thumbnail": info.get("thumbnail"),
        "webpage_url": info.get("webpage_url") or url,
        "video_formats": video_formats,
        "audio_formats": audio_formats,
    }


def run_download_job(job_id: str, req: DownloadRequest) -> None:
    job_dir = DOWNLOAD_ROOT / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_path = get_ffmpeg_path()

    def update_job(**kwargs: Any) -> None:
        with JOBS_LOCK:
            if job_id in JOBS:
                JOBS[job_id].update(kwargs)

    outtmpl = str(job_dir / "%(title).120B.%(ext)s")

    cmd = [
        get_ytdlp_bin(),
        "--newline",
        "--no-playlist",
        "--no-warnings",
        "--ffmpeg-location",
        ffmpeg_path,
        "-o",
        outtmpl,
        *get_js_runtime_args(),
        *get_cookie_args(),
    ]

    if req.media_type == "audio":
        bitrate = str(req.bitrate or 192)
        cmd.extend([
            "-f", "bestaudio/best",
            "-x",
            "--audio-format", "mp3",
            "--audio-quality", f"{bitrate}K",
        ])
    else:
        if req.height:
            fmt = (
                f"bestvideo[height={req.height}]+bestaudio/best[height={req.height}]/"
                f"bestvideo[height<={req.height}]+bestaudio/best[height<={req.height}]"
            )
        elif req.format_id:
            fmt = f"{req.format_id}+bestaudio/{req.format_id}"
        else:
            fmt = "bestvideo+bestaudio/best"

        cmd.extend([
            "-f", fmt,
            "--merge-output-format", "mp4",
        ])

    cmd.append(req.url)

    def _exec_download(run_cmd: List[str]) -> Tuple[int, str]:
        proc = subprocess.Popen(
            run_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        last_lines: List[str] = []
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if not line:
                continue
            last_lines.append(line)
            if len(last_lines) > 10:
                last_lines.pop(0)

            match = PROGRESS_REGEX.search(line)
            if match:
                pct = float(match.group(1))
                speed = match.group(2) or ""
                detail = f"Downloading {pct:.0f}% {speed}".strip()
                update_job(
                    status="downloading",
                    progress=round(min(pct, 98.0), 1),
                    detail=detail,
                )
            elif "[Merger]" in line or "[ExtractAudio]" in line or "[ffmpeg]" in line:
                update_job(
                    status="processing",
                    progress=99.0,
                    detail="Merging & converting with FFmpeg...",
                )
        rc = proc.wait()
        err_msg = last_lines[-1] if last_lines else "yt-dlp failed."
        return rc, err_msg

    try:
        rc, err_msg = _exec_download(cmd)
        if rc != 0 and ("No player URL available" in err_msg or "not a bot" in err_msg.lower() or "sign in to confirm" in err_msg.lower()):
            fallback_cmd = [
                *cmd[:-1],
                "--extractor-args",
                "youtube:player_client=tv,mweb,web_safari",
                req.url,
            ]
            rc, err_msg = _exec_download(fallback_cmd)

        if rc != 0:
            raise RuntimeError(friendly_ytdlp_error(err_msg))

        files = [p for p in job_dir.iterdir() if p.is_file()]
        if not files:
            raise RuntimeError("No output file was produced.")

        output_file = max(files, key=lambda p: p.stat().st_size)
        update_job(
            status="ready",
            progress=100.0,
            detail="Ready to save",
            file_path=str(output_file),
            filename=output_file.name,
        )
    except Exception as exc:
        update_job(
            status="error",
            progress=0.0,
            detail=str(exc),
        )


@app.post("/api/download")
async def start_download(payload: DownloadRequest):
    url = validate_youtube_url(payload.url)
    payload.url = url

    job_id = uuid.uuid4().hex
    with JOBS_LOCK:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "queued",
            "progress": 0.0,
            "detail": "Starting download...",
            "filename": None,
            "file_path": None,
            "created_at": time.time(),
        }

    thread = threading.Thread(target=run_download_job, args=(job_id, payload), daemon=True)
    thread.start()
    return {"job_id": job_id}


@app.get("/api/progress/{job_id}")
async def get_progress(job_id: str):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Download job not found.")
        return {
            "job_id": job["job_id"],
            "status": job["status"],
            "progress": job["progress"],
            "detail": job["detail"],
            "filename": job["filename"],
        }


def cleanup_job(job_id: str) -> None:
    job_dir = DOWNLOAD_ROOT / job_id
    shutil.rmtree(job_dir, ignore_errors=True)
    with JOBS_LOCK:
        JOBS.pop(job_id, None)


@app.get("/api/file/{job_id}")
async def download_file(job_id: str, background_tasks: BackgroundTasks):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Download job not found.")
        if job["status"] != "ready" or not job.get("file_path"):
            raise HTTPException(status_code=400, detail="File is not ready yet.")
        file_path = Path(job["file_path"])
        filename = job["filename"] or file_path.name

    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Downloaded file is missing.")

    background_tasks.add_task(cleanup_job, job_id)
    return FileResponse(
        path=str(file_path),
        filename=filename,
        media_type="application/octet-stream",
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("server:app", host="127.0.0.1", port=8000, reload=False)
