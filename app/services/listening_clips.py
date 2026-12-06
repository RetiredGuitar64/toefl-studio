"""Build per-question and per-passage audio from identified whole-paper recordings."""
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import wave

from .. import config


def prepare(directory, manifest=None):
    if manifest is None:
        manifest = json.loads((config.CONFIG_DIR / "xianyu-listening-segments.json").read_text())
    media = directory / "media"
    available = {}
    for recording, segments in manifest.items():
        pending = {}
        for item_id, bounds in segments.items():
            # Include the source hash and edit points in the browser cache key.
            identity = f"{recording}:{bounds}".encode()
            name = "clip-" + hashlib.sha256(identity).hexdigest() + ".mp3"
            path = media / name
            if path.is_file() and path.stat().st_size:
                available[item_id] = "xianyu/" + name
            else:
                pending[item_id] = (path, bounds)
        source = media / recording
        if pending and source.is_file():
            if not shutil.which("ffmpeg"):
                logging.warning("需要 FFmpeg 才能从整卷录音生成听力片段：%s", recording)
                continue
            try:
                _cut(source, pending)
            except (OSError, ValueError, wave.Error, subprocess.CalledProcessError) as exc:
                logging.warning("无法切分听力录音 %s：%s", recording, exc)
                continue
            available.update({key: "xianyu/" + path.name for key, (path, _) in pending.items()})
    return available


def _cut(source, pending):
    # Decode once from the beginning. Approximate seeks into a long VBR track
    # can start in a different sentence. The manifest uses decoded milliseconds.
    rate = 32000
    with tempfile.TemporaryDirectory(dir=source.parent) as tmp:
        wav = Path(tmp) / "paper.wav"
        ffmpeg = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
        subprocess.run([*ffmpeg, "-nostdin", "-i", source, "-vn", "-ac", "1", "-ar", str(rate), wav], check=True)
        with wave.open(str(wav)) as pcm:
            for path, bounds in pending.values():
                chunks = []
                for start, end in zip(bounds[::2], bounds[1::2], strict=True):
                    first, last = start * rate // 1000, end * rate // 1000
                    if not 0 <= first < last <= pcm.getnframes():
                        raise ValueError(f"Invalid listening segment in {source.name}: {start}..{end}")
                    pcm.setpos(first)
                    chunks.append(pcm.readframes(last - first))
                output = Path(tmp) / path.name
                subprocess.run([*ffmpeg, "-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", "pipe:0",
                                "-c:a", "libmp3lame", "-q:a", "3", output], input=b"".join(chunks), check=True)
                os.replace(output, path)
