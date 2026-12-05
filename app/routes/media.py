"""本地媒体服务：支持 HTTP Range，按块流式读取（不整文件载入内存）。"""
from __future__ import annotations

import mimetypes
import os
import re
from pathlib import Path

from flask import Blueprint, Response, abort, request

from .. import config

bp = Blueprint("media", __name__)

CHUNK = 256 * 1024
MIME = {
    ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".wav": "audio/wav", ".ogg": "audio/ogg",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
    ".gif": "image/gif", ".svg": "image/svg+xml",
}
RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def _mime(path: Path) -> str:
    return MIME.get(path.suffix.lower()) or mimetypes.guess_type(str(path))[0] or "application/octet-stream"


def range_response(path: Path, mime: str | None = None, cache: bool = True) -> Response:
    size = path.stat().st_size
    range_header = (request.headers.get("Range") or "").strip()
    start, end = 0, size - 1
    status = 200
    match = RANGE_RE.match(range_header) if range_header else None
    if match:
        first, last = match.groups()
        if first:
            start = int(first)
            end = int(last) if last else size - 1
        elif last:
            start = max(0, size - int(last))
            end = size - 1
        if start > end or start >= size:
            resp = Response(status=416)
            resp.headers["Content-Range"] = f"bytes */{size}"
            return resp
        end = min(end, size - 1)
        status = 206
    length = end - start + 1

    def stream():
        with open(path, "rb") as fh:
            fh.seek(start)
            remaining = length
            while remaining > 0:
                chunk = fh.read(min(CHUNK, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    resp = Response(stream(), status=status, mimetype=mime or _mime(path), direct_passthrough=True)
    resp.headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    resp.headers["Accept-Ranges"] = "bytes"
    resp.headers["Content-Length"] = str(length)
    if cache:
        resp.headers["Cache-Control"] = "public, max-age=86400"
    return resp


def _safe_media_path(name: str) -> Path:
    try:
        candidate = config.media_path(name)
    except ValueError:
        abort(403)
    if not candidate.is_file():
        abort(404)
    return candidate


@bp.get("/media/<path:name>")
def media(name: str):
    path = _safe_media_path(name)
    return range_response(path)
