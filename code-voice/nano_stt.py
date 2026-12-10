#!/usr/bin/env python3
"""Cohere Transcribe 2 Nano via nanoattention (Zig + Metal) behind the same API as cohere_stt.py.

Primary dictation engine since 2026-12-09 (task t_ce8845d1): same model as cohere_stt.py (MLX), word
output 99.9% identical on 39 real takes, but 0.06 s vs 0.10 s on short takes and 0.6 s vs 1.1 s on
2-minute takes end-to-end over HTTP, and ~0.3 GB instead of ~3.7-4.3 GB. Stdlib only.

Each request: ffmpeg -> 16 kHz WAV -> persistent `cohere_serve` worker (libcohere C API, model
loaded once; one stdin line per request). If the worker dies we restart it and use `cohere-cli`
for that request. Binaries + Q8 checkpoint: ~/.local/share/codevoice-nano (see PROVENANCE.txt).
Rollback to the MLX server: DICTATE_COHERE_BACKEND=mlx (dictate_gateway.py).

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
NANO_DIR = Path(os.environ.get("NANO_STT_DIR", str(Path.home() / ".local/share/codevoice-nano")))
NANO = os.environ.get("NANO_STT_BIN", str(NANO_DIR / "cohere-cli"))  # per-request fallback
CKPT = os.environ.get("NANO_STT_MODEL", str(NANO_DIR / "model/q8"))
LANGUAGE = os.environ.get("NANO_STT_LANGUAGE", "en")
FFMPEG = os.environ.get("FFMPEG", "/opt/homebrew/bin/ffmpeg")
LOG = Path(os.environ.get("NANO_STT_LOG", str(Path(__file__).resolve().parent / "nano_stt.log")))
KEEP_HOT_SECS = 20
MIN_AUDIO_BYTES = 1024
_lock = threading.Lock()   # one GPU job at a time, like cohere_stt.py
_warm = False


def log(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        with open(LOG, "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


SERVE = os.environ.get("NANO_STT_SERVE", str(NANO_DIR / "cohere_serve"))
_worker: subprocess.Popen | None = None


def _worker_proc() -> subprocess.Popen:
    """Persistent cohere_serve (libcohere C API): model loaded once, one JSON line per request."""
    global _worker
    if _worker is None or _worker.poll() is not None:
        _worker = subprocess.Popen([SERVE, CKPT], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=open(str(LOG) + ".worker", "a"), text=True, bufsize=1)
        hello = json.loads(_worker.stdout.readline() or "{}")
        if not hello.get("ready"):
            raise RuntimeError("cohere_serve did not start")
        log(f"cohere_serve worker started (pid {_worker.pid})")
    return _worker


def _cli(wav: str, mode: str) -> str:
    p = subprocess.run([NANO, "transcribe", CKPT, wav, f"--lang={LANGUAGE}", f"--mode={mode}", "--json"],
                       capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        raise RuntimeError(f"nano exited {p.returncode}: {p.stderr.strip()[-300:]}")
    line = [l for l in p.stdout.splitlines() if l.startswith("{")][-1]
    return (json.loads(line).get("text") or "").strip()


def transcribe_wav(wav: str, mode: str = "clean") -> str:
    global _worker
    with _lock:
        if Path(SERVE).exists():
            try:
                w = _worker_proc()
                w.stdin.write(f"{mode}\t{LANGUAGE}\t{wav}\n")
                w.stdin.flush()
                r = json.loads(w.stdout.readline())
                if not r.get("ok"):
                    raise RuntimeError(r.get("error"))
                return (r.get("text") or "").strip()
            except Exception as e:  # noqa: BLE001
                log(f"worker failed ({e}); restarting it and using the CLI for this request")
                if _worker is not None:
                    _worker.kill()
                _worker = None
        return _cli(wav, mode)


def to_wav(src: str, dst: str) -> None:
    p = subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-i", src, "-ar", "16000", "-ac", "1",
                        "-c:a", "pcm_s16le", dst], capture_output=True, text=True, timeout=120)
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
    """Touch the checkpoint on 1 s of silence so its pages stay resident on a mini that swaps."""
    global _warm
    import wave
    fd, path = tempfile.mkstemp(prefix="nano_warm_", suffix=".wav")
    os.close(fd)
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(b"\0\0" * 16000)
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
            self._json(200, {"ok": True, "warm": _warm, "model": "nanoattention:" + CKPT})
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
            fd, src = tempfile.mkstemp(prefix="nano_in_", suffix=suffix)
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
    log(f"nano stt starting on {HOST}:{PORT} ({NANO}, {CKPT}, lang={LANGUAGE})")
    threading.Thread(target=keep_hot, daemon=True).start()
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
