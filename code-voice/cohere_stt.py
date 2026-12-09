#!/usr/bin/env python3
"""Cohere Transcribe 2 Nano STT server (OpenAI-shaped), the dictation gateway's primary engine.

Why this model (benchmarked 2026-12-09, ~/dictation-bench): a dedicated speech model, so it
cannot "answer" what it hears, and its built-in ``clean`` transcript mode drops fillers
(um, uh, you know) and punctuates by itself -- the job an LLM cleanup pass used to do. On the
mini it transcribed a 2-minute recording in ~1.0 s (Parakeet CPU int8: ~1.9 s) in ~1.1 GB
(Parakeet: ~2.3-3.3 GB).

Runs from its own venv (mlx-audio with the cohere_asr_v2 port), started and supervised by
dictate_gateway.py. Binds 127.0.0.1 only.

    POST /v1/audio/transcriptions  multipart file=..., optional transcript_mode=clean|verbatim
    GET  /health
"""
from __future__ import annotations

import email
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = "127.0.0.1"
PORT = int(os.environ.get("COHERE_STT_PORT", "8768"))
MODEL_ID = os.environ.get("COHERE_STT_MODEL", "CohereLabs/cohere-transcribe-2.0-nano")
LANGUAGE = os.environ.get("COHERE_STT_LANGUAGE", "en")
FFMPEG = os.environ.get("FFMPEG", "/opt/homebrew/bin/ffmpeg")
LOG = Path(__file__).resolve().parent / "cohere_stt.log"
KEEP_HOT_SECS = 20
MIN_AUDIO_BYTES = 1024

_model = None
_lock = threading.Lock()   # MLX generate is not safe to run concurrently on one model
_warm = False


def log(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        with open(LOG, "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


def model():
    global _model
    if _model is None:
        from mlx_audio.stt import load
        t = time.perf_counter()
        _model = load(MODEL_ID)
        log(f"loaded {MODEL_ID} in {time.perf_counter() - t:.1f}s")
    return _model


def transcribe_wav(wav: str, mode: str = "clean") -> str:
    with _lock:
        return (model().generate(wav, language=LANGUAGE, transcript_mode=mode).text or "").strip()


def to_wav(src: str, dst: str) -> None:
    p = subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-i", src, "-ar", "16000", "-ac", "1", dst],
                       capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        raise RuntimeError(f"ffmpeg transcode failed: {p.stderr.strip()[-200:]}")


def parse_upload(content_type: str, body: bytes):
    msg = email.message_from_bytes(b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + body)
    audio, name, fields = None, None, {}
    for part in msg.walk():
        if part.is_multipart():
            continue
        if part.get_filename():
            audio, name = part.get_payload(decode=True), part.get_filename()
        else:
            key = part.get_param("name", header="content-disposition")
            if key:
                fields[key] = (part.get_payload(decode=True) or b"").decode(errors="replace").strip()
    return audio, name, fields


def keep_hot() -> None:
    """Re-run on 1 s of silence so the weights stay resident on a mini that lives in swap."""
    global _warm
    import numpy as np
    import soundfile as sf
    fd, path = tempfile.mkstemp(prefix="cohere_warm_", suffix=".wav")
    os.close(fd)
    sf.write(path, np.zeros(16000, dtype="float32"), 16000)
    while True:
        try:
            t = time.perf_counter()
            transcribe_wav(path)
            if not _warm:
                log(f"warm ({time.perf_counter() - t:.2f}s)")
            _warm = True
        except Exception as e:  # noqa: BLE001
            log(f"keep-hot failed: {e}")
        time.sleep(KEEP_HOT_SECS)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        pass

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self._json(200, {"ok": True, "warm": _warm, "model": MODEL_ID})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if self.path.split("?")[0] not in ("/v1/audio/transcriptions", "/audio/transcriptions"):
            return self._json(404, {"error": "not found"})
        try:
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            ctype = self.headers.get("Content-Type", "")
            if "multipart/form-data" not in ctype:
                return self._json(400, {"error": "expected multipart/form-data"})
            audio, name, fields = parse_upload(ctype, body)
            if not audio or len(audio) < MIN_AUDIO_BYTES:
                return self._json(400, {"error": "no audio, or too small to be a recording"})
            mode = fields.get("transcript_mode", "clean")
            if mode not in ("clean", "verbatim"):
                mode = "clean"
            suffix = os.path.splitext(name or "a.ogg")[1] or ".ogg"
            fd, src = tempfile.mkstemp(prefix="cohere_in_", suffix=suffix)
            os.close(fd)
            wav = src + ".wav"
            try:
                Path(src).write_bytes(audio)
                to_wav(src, wav)
                t = time.perf_counter()
                text = transcribe_wav(wav, mode)
                log(f"{len(audio)} bytes -> {len(text.split())} words in {time.perf_counter() - t:.2f}s ({mode})")
            finally:
                for p in (src, wav):
                    try:
                        os.unlink(p)
                    except OSError:
                        pass
            self._json(200, {"text": text})
        except Exception as e:  # noqa: BLE001
            log(f"transcribe error: {e}")
            self._json(500, {"error": str(e)})


def main():
    log(f"cohere stt starting on {HOST}:{PORT} ({MODEL_ID}, lang={LANGUAGE})")
    threading.Thread(target=keep_hot, daemon=True).start()
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
