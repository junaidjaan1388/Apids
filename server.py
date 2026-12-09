import os
import uuid
import threading
from pathlib import Path
from flask import Flask, request, jsonify, send_file
from flask_cors import CORS
import yt_dlp

app = Flask(__name__)
CORS(app)

# ---------------- CONFIG ----------------
API_KEY = os.environ.get("API_KEY", "changeme-super-secret-key")
DOWNLOAD_DIR = Path("downloads")
DOWNLOAD_DIR.mkdir(exist_ok=True)

# Simple in-memory job store
jobs = {}  # job_id -> {"status": ..., "file": ..., "error": ...}
# ----------------------------------------


def require_api_key():
    key = request.headers.get("X-API-Key") or request.args.get("api_key")
    return key == API_KEY


@app.route("/api/info", methods=["GET"])
def video_info():
    """Return metadata (title, thumbnail, formats) for a URL."""
    if not require_api_key():
        return jsonify({"error": "Invalid or missing API key"}), 401

    url = request.args.get("url")
    if not url:
        return jsonify({"error": "Missing url parameter"}), 400

    try:
        with yt_dlp.YoutubeDL({"quiet": True, "skip_download": True}) as ydl:
            info = ydl.extract_info(url, download=False)
        return jsonify({
            "title": info.get("title"),
            "thumbnail": info.get("thumbnail"),
            "duration": info.get("duration"),
            "uploader": info.get("uploader"),
            "webpage_url": info.get("webpage_url"),
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _download_worker(job_id, url, fmt):
    """Background worker that downloads and updates the job store."""
    try:
        jobs[job_id]["status"] = "downloading"

        outtmpl = str(DOWNLOAD_DIR / f"{job_id}_%(title).80s.%(ext)s")

        ydl_opts = {
            "outtmpl": outtmpl,
            "quiet": True,
            "noplaylist": True,
        }

        if fmt == "mp3":
            ydl_opts.update({
                "format": "bestaudio/best",
                "postprocessors": [{
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192",
                }],
            })
        else:
            # mp4
            ydl_opts.update({
                "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
                "merge_output_format": "mp4",
            })

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            filepath = ydl.prepare_filename(info)

            # yt-dlp may change extension after postprocessing
            if fmt == "mp3":
                filepath = str(Path(filepath).with_suffix(".mp3"))
            elif not Path(filepath).exists():
                # look for merged mp4
                candidate = str(Path(filepath).with_suffix(".mp4"))
                if Path(candidate).exists():
                    filepath = candidate

        if not Path(filepath).exists():
            raise FileNotFoundError("Download finished but file not found")

        jobs[job_id].update({
            "status": "done",
            "file": filepath,
            "filename": Path(filepath).name,
        })
    except Exception as e:
        jobs[job_id].update({"status": "error", "error": str(e)})


@app.route("/api/download", methods=["POST"])
def start_download():
    if not require_api_key():
        return jsonify({"error": "Invalid or missing API key"}), 401

    data = request.get_json(silent=True) or {}
    url = data.get("url")
    fmt = (data.get("format") or "mp4").lower()

    if not url:
        return jsonify({"error": "Missing url"}), 400
    if fmt not in ("mp4", "mp3"):
        return jsonify({"error": "format must be mp4 or mp3"}), 400

    job_id = uuid.uuid4().hex
    jobs[job_id] = {"status": "queued", "url": url, "format": fmt}

    threading.Thread(target=_download_worker, args=(job_id, url, fmt), daemon=True).start()
    return jsonify({"job_id": job_id})


@app.route("/api/status/<job_id>", methods=["GET"])
def job_status(job_id):
    if not require_api_key():
        return jsonify({"error": "Invalid or missing API key"}), 401

    job = jobs.get(job_id)
    if not job:
        return jsonify({"error": "Unknown job id"}), 404

    return jsonify({
        "status": job["status"],
        "filename": job.get("filename"),
        "error": job.get("error"),
    })


@app.route("/api/file/<job_id>", methods=["GET"])
def get_file(job_id):
    if not require_api_key():
        return jsonify({"error": "Invalid or missing API key"}), 401

    job = jobs.get(job_id)
    if not job or job.get("status") != "done":
        return jsonify({"error": "File not ready"}), 404

    return send_file(job["file"], as_attachment=True, download_name=job["filename"])


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
