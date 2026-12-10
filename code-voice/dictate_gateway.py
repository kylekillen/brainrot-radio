#!/usr/bin/env python3
"""Dictate gateway — Kyle's phone dictation, on our own Parakeet.

One small, stdlib-only server that the phone talks to (over Tailscale HTTPS via
``tailscale serve --set-path /dictate``). It gives two things Wispr Flow gives,
without a subscription or a word cap:

* ``POST /v1/audio/transcriptions`` — OpenAI-compatible. Audio goes to the
  resident Parakeet STT server (:8766), then through a short local cleanup pass
  (ollama; fillers out, punctuation in, "no wait, I mean X" applied). The
  Android *Dictate* keyboard points its "own server" setting here. ``?raw=1``
  (or form field ``raw=1``) skips the cleanup.
* ``GET /`` — a one-button long-form recorder page (record → transcribe →
  copy), with a history of everything dictated so nothing is ever lost.

Also ``POST /v1/chat/completions`` (OpenAI-shaped, answered by the local model,
for the keyboard's optional "rewording" feature) and ``GET /history``.

Cleanup never blocks the words: if the local model is cold, slow, or down, the
raw transcript is returned (and the model is warmed in the background).
Everything dictated is appended to ~/.observer/dictation/history.jsonl.

Run via LaunchAgent com.codevoice.dictate. Binds 127.0.0.1 only — the tailnet
reaches it solely through ``tailscale serve``.
"""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import qos

HOST = "127.0.0.1"
PORT = int(os.environ.get("DICTATE_PORT", "8767"))
STT_URL = os.environ.get("DICTATE_STT_URL", "http://127.0.0.1:8766/v1/audio/transcriptions")
# Primary engine since 2026-12-09: Cohere Transcribe 2 Nano in "clean" mode (cohere_stt.py, its own
# venv, started and supervised by this gateway). A speech model, so it can never answer what it
# hears, and it drops fillers and punctuates by itself. Parakeet (STT_URL) is the fallback when
# Cohere is down, slow or errors. Rollback: DICTATE_ENGINE=parakeet.
ENGINE = os.environ.get("DICTATE_ENGINE", "cohere")
COHERE_PORT = int(os.environ.get("COHERE_STT_PORT", "8768"))
COHERE_URL = f"http://127.0.0.1:{COHERE_PORT}/v1/audio/transcriptions"
COHERE_PY = os.environ.get("COHERE_STT_PYTHON",
                           str(Path.home() / ".local/share/codevoice-cohere/bin/python"))
# Which server answers on COHERE_PORT (since 2026-12-09, task t_ce8845d1): "nano" = nano_stt.py
# (nanoattention Zig+Metal, same model, ~1.7x faster, ~0.3 GB instead of ~4 GB); "mlx" =
# cohere_stt.py. Rollback: DICTATE_COHERE_BACKEND=mlx. If the nano server keeps dying, the
# supervisor switches to mlx by itself (see supervise_cohere).
COHERE_BACKEND = os.environ.get("DICTATE_COHERE_BACKEND", "nano")
NANO_SCRIPT = Path(__file__).resolve().parent / "nano_stt.py"
MLX_SCRIPT = Path(__file__).resolve().parent / "cohere_stt.py"
COHERE_SCRIPT = NANO_SCRIPT if COHERE_BACKEND == "nano" else MLX_SCRIPT
# Cohere does a 2-minute take in ~1-1.6 s; past this it is stuck, and Parakeet gets the audio.
COHERE_TIMEOUT_MIN, COHERE_TIMEOUT_PER_MB = 8.0, 8.0
# Dictation cleanup has its OWN small model on its OWN ollama (com.codevoice.ollama,
# :11435) so it never queues behind fleet workers using the big model on :11434.
OLLAMA = os.environ.get("DICTATE_OLLAMA", "http://127.0.0.1:11435")
CLEAN_MODEL = os.environ.get("DICTATE_CLEAN_MODEL", "qwen3:4b-instruct-2507-q4_K_M")
KEEP_ALIVE = os.environ.get("DICTATE_KEEP_ALIVE", "-1m")
# The keyboard's optional "rewording" endpoint uses the fleet's local LLM, Inkling 2 Mini
# (Thinking Machines; 4-bit MLX on mlx_vlm.server :8090 via the OpenAI-style API, kept up by the
# inkling-keepalive Hermes cron).
# It is not on the 3 s dictation path (Inkling needs ~6 s per cleanup chunk), so its
# queueing only ever delays rewording. New env names on purpose: the loaded launchd job
# still carries the old DICTATE_REWORD_MODEL/OLLAMA values and cannot be reloaded from
# the agent session.
REWORD_OLLAMA = os.environ.get("DICTATE_REWORD_BASE_URL", "http://127.0.0.1:8090")
REWORD_MODEL = os.environ.get("DICTATE_REWORD_LLM", str(Path.home() / "inkling-opt/mlx/models/4bit"))
DATA = Path(os.environ.get("DICTATE_DATA", str(Path.home() / ".observer" / "dictation")))
HISTORY = DATA / "history.jsonl"
LOG = Path(__file__).resolve().parent / "dictate_gateway.log"

CHUNK_WORDS = 220          # long-form cleanup works paragraph by paragraph
# A 4B model at ollama's default 32k context holds 7.6 GB (KV cache) on a machine that is
# already in swap; cleanup chunks are ~300 tokens, so 4k is ample. Must be identical on
# every call to the model or ollama reloads it.
CLEAN_NUM_CTX = 4096
CLEAN_BUDGET = 3.0         # seconds Kyle waits on cleanup before he gets the raw text
CLEAN_EXTRA_PER_CHUNK = 2.0  # long-form recordings get a little more per extra chunk
MAX_UPLOAD = 200 * 1024 * 1024
MIN_UPLOAD = 1024          # smaller than this is an empty/aborted recording, not audio

from dictation_rules import guard, rule_clean  # noqa: E402
LLM_POLISH = os.environ.get("DICTATE_LLM_POLISH", "0") == "1"

CLEAN_SYSTEM = (
    "You clean up dictated speech into written text. Remove filler words (um, uh, "
    "like, you know, I mean) and false starts, fix punctuation, capitalization and "
    "paragraphing, and apply spoken self-corrections (\"Thursday, no wait, Friday\" "
    "becomes \"Friday\"). Keep the speaker's own words, order and voice. Never "
    "summarize, shorten meaning, add content, or answer questions in the text. "
    "Output only the cleaned text."
)
FEW_SHOT = [
    ("okay so uh send the draft to Alyssa tomorrow and um tell her the call can move "
     "to Thursday no wait Friday",
     "Send the draft to Alyssa tomorrow and tell her the call can move to Friday."),
]

_lock = threading.Lock()


def log(msg: str) -> None:
    line = f"{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} {msg}\n"
    try:
        with open(LOG, "a") as f:
            f.write(line)
    except OSError:
        pass


def _post_json(url: str, payload: dict, timeout: float) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _model_loaded() -> bool:
    try:
        with urllib.request.urlopen(f"{OLLAMA}/api/ps", timeout=2) as r:
            return any(m.get("name") == CLEAN_MODEL or m.get("model") == CLEAN_MODEL
                       for m in json.loads(r.read()).get("models", []))
    except Exception:  # noqa: BLE001
        return False


def warm_model() -> None:
    try:
        _post_json(f"{OLLAMA}/api/generate",
                   {"model": CLEAN_MODEL, "prompt": "", "keep_alive": KEEP_ALIVE,
                    "options": {"num_ctx": CLEAN_NUM_CTX}}, 120)
        log(f"cleanup model warmed: {CLEAN_MODEL}")
    except Exception as e:  # noqa: BLE001
        log(f"warm failed: {e}")


_THINK = re.compile(r"<think>.*?</think>", re.S)


def _chat(messages: list[dict], timeout: float, temperature: float = 0.0,
          *, base: str | None = None, model: str | None = None, think: bool | None = None,
          num_ctx: int | None = None) -> str:
    """One ollama chat call. ``think=False`` only for reasoning models: the small
    instruct cleanup model rejects the flag with HTTP 400."""
    payload = {
        "model": model or CLEAN_MODEL, "messages": messages, "stream": False,
        "keep_alive": KEEP_ALIVE, "options": {"temperature": temperature},
    }
    if num_ctx is not None:
        payload["options"]["num_ctx"] = num_ctx
    if think is not None:
        payload["think"] = think
    out = _post_json(f"{base or OLLAMA}/api/chat", payload, timeout)
    text = out.get("message", {}).get("content", "")
    return _THINK.sub("", text).split("</think>")[-1].strip()


def _chat_openai(messages: list[dict], timeout: float, temperature: float, *, base: str, model: str) -> str:
    """One OpenAI-style chat call (mlx_vlm.server). Reasoning is switched off; the answer is
    ``content`` (thinking comes back separately as ``reasoning_content``)."""
    payload = {"model": model, "messages": messages, "stream": False, "temperature": temperature,
               "max_tokens": 1024, "reasoning_effort": "none"}
    out = _post_json(f"{base}/v1/chat/completions", payload, timeout)
    text = (out.get("choices") or [{}])[0].get("message", {}).get("content") or ""
    return _THINK.sub("", text).split("</think>")[-1].strip()


def _chunks(text: str) -> list[str]:
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    chunks, cur = [], []
    for s in sentences:
        cur.append(s)
        if sum(len(x.split()) for x in cur) >= CHUNK_WORDS:
            chunks.append(" ".join(cur))
            cur = []
    if cur:
        chunks.append(" ".join(cur))
    return chunks


def clean_text(raw: str, *, allow_cold: bool) -> tuple[str, str]:
    """(text, status). status: clean | raw-cold | raw-error | raw-empty."""
    if not raw.strip():
        return raw, "raw-empty"
    # Rule-based cleanup is the default: instant, and speech can never be answered as a
    # prompt (the 4B cleanup model did exactly that on "Fix the code for the third question").
    # Set DICTATE_LLM_POLISH=1 to run the old model pass, guarded so it can only reword.
    ruled = rule_clean(raw)
    if not LLM_POLISH:
        return ruled, "clean"
    if not allow_cold and not _model_loaded():
        threading.Thread(target=warm_model, daemon=True).start()
        return raw, "raw-cold"
    msgs = [{"role": "system", "content": CLEAN_SYSTEM}]
    for q, a in FEW_SHOT:
        msgs += [{"role": "user", "content": q}, {"role": "assistant", "content": a}]
    out, failed = [], 0
    chunks = _chunks(raw)
    deadline = time.monotonic() + CLEAN_BUDGET + CLEAN_EXTRA_PER_CHUNK * (len(chunks) - 1)
    for chunk in chunks:
        try:
            left = deadline - time.monotonic()
            if left <= 0.2:
                raise TimeoutError("cleanup budget spent")
            cleaned = _chat(msgs + [{"role": "user", "content": chunk}], timeout=left,
                            num_ctx=CLEAN_NUM_CTX)
            # A cleanup that shrinks the text by more than half has summarized, not cleaned.
            if not cleaned or len(cleaned.split()) < 0.5 * len(chunk.split()):
                raise ValueError("cleanup dropped too much text")
            out.append(guard(chunk, cleaned, rule_clean(chunk)))
        except Exception as e:  # noqa: BLE001
            log(f"cleanup chunk failed ({e}); keeping rule-cleaned text")
            out.append(rule_clean(chunk))
            failed += 1
    return "\n\n".join(out), ("clean" if not failed else "raw-error" if failed == len(out) else "partial")


def record(entry: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    with _lock, open(HISTORY, "a") as f:
        f.write(json.dumps(entry) + "\n")


def history(limit: int = 50) -> list[dict]:
    try:
        lines = HISTORY.read_text().splitlines()[-limit:]
    except OSError:
        return []
    return [json.loads(x) for x in reversed(lines) if x.strip()]


def _form_field(body: bytes, ctype: str, name: str) -> str | None:
    m = re.search(rb'name="' + name.encode() + rb'"\r\n\r\n([^\r]*)\r\n', body)
    return m.group(1).decode(errors="replace") if m else None


def _post_audio(url: str, body: bytes, ctype: str, timeout: float) -> str:
    req = urllib.request.Request(url, data=body, headers={"Content-Type": ctype})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read()).get("text", "")


def _stt_engine(body: bytes, ctype: str) -> tuple[str, str]:
    """(text, engine). Cohere first; Parakeet if Cohere is off, down, slow or fails."""
    if ENGINE == "cohere":
        try:
            t = COHERE_TIMEOUT_MIN + COHERE_TIMEOUT_PER_MB * len(body) / 1e6
            return _post_audio(COHERE_URL, body, ctype, t), "cohere"
        except Exception as e:  # noqa: BLE001
            log(f"cohere stt failed ({e}); falling back to parakeet")
    return _post_audio(STT_URL, body, ctype, 600), "parakeet"


def _stt(body: bytes, ctype: str) -> str:
    return _stt_engine(body, ctype)[0]


KEEP_AUDIO = int(os.environ.get("DICTATE_KEEP_AUDIO", "40"))


def _keep_audio(body: bytes) -> None:
    """Keep the last KEEP_AUDIO uploads (multipart as received) in DATA/audio, so a bad
    transcript can be replayed against any engine instead of guessed at."""
    if KEEP_AUDIO <= 0:
        return
    try:
        d = DATA / "audio"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{int(time.time()*1000)%1000:03d}.multipart"
         ).write_bytes(body)
        for old in sorted(d.glob("*.multipart"))[:-KEEP_AUDIO]:
            old.unlink()
    except OSError as e:
        log(f"keep audio failed: {e}")


def supervise_cohere() -> None:
    """Keep cohere_stt.py running as our child (a new LaunchAgent can't be bootstrapped from the
    agent session, and this way a gateway restart restarts both)."""
    import subprocess
    if ENGINE != "cohere" or not Path(COHERE_PY).exists():
        log(f"cohere engine off (ENGINE={ENGINE}, python present={Path(COHERE_PY).exists()})")
        return
    script, deaths = COHERE_SCRIPT, []
    while True:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{COHERE_PORT}/health", timeout=3):
                pass  # someone (an earlier child) already serves it
            time.sleep(30)
            continue
        except Exception:  # noqa: BLE001
            pass
        log(f"starting cohere stt child ({script.name})")
        errlog = open(Path(__file__).resolve().parent / "cohere_stt.err.log", "a")
        proc = subprocess.Popen([COHERE_PY, str(script)], stdout=errlog, stderr=errlog,
                                env={**os.environ, "COHERE_STT_PORT": str(COHERE_PORT)})
        proc.wait()
        log(f"cohere stt child {script.name} exited ({proc.returncode}); restarting in 10s")
        deaths = [t for t in deaths if time.time() - t < 600] + [time.time()]
        if script == NANO_SCRIPT and len(deaths) >= 3:
            script = MLX_SCRIPT
            log("nano stt died 3 times in 10 min; switching to cohere_stt.py (MLX) until restart")
        time.sleep(10)


REALTIME_PORT = int(os.environ.get("DICTATE_REALTIME_PORT", "8769"))
REALTIME_SCRIPT = Path(__file__).resolve().parent / "dictate_realtime.py"


def supervise_realtime() -> None:
    """Keep dictate_realtime.py (live/streaming dictation over websockets, Cohere venv) running
    as our child, like supervise_cohere. Off with DICTATE_REALTIME=0."""
    import socket
    import subprocess
    if os.environ.get("DICTATE_REALTIME", "1") != "1" or not Path(COHERE_PY).exists():
        log("realtime dictation off")
        return
    while True:
        try:
            with socket.create_connection(("127.0.0.1", REALTIME_PORT), timeout=2):
                pass  # an earlier child already serves it
            time.sleep(30)
            continue
        except OSError:
            pass
        log("starting realtime dictation child")
        errlog = open(Path(__file__).resolve().parent / "dictate_realtime.err.log", "a")
        proc = subprocess.Popen([COHERE_PY, str(REALTIME_SCRIPT)], stdout=errlog, stderr=errlog,
                                env={**os.environ, "DICTATE_REALTIME_PORT": str(REALTIME_PORT),
                                     "COHERE_STT_PORT": str(COHERE_PORT)})
        proc.wait()
        log(f"realtime child exited ({proc.returncode}); restarting in 5s")
        time.sleep(5)


def _chat_audio(messages: list) -> tuple[bytes, str] | None:
    """(audio bytes, format) from the first OpenAI ``input_audio`` part, else None."""
    for m in messages:
        content = m.get("content") if isinstance(m, dict) else None
        if not isinstance(content, list):
            continue
        for part in content:
            if isinstance(part, dict) and part.get("type") == "input_audio":
                a = part.get("input_audio") or {}
                return base64.b64decode(a.get("data", "")), a.get("format") or "wav"
    return None


def _multipart(audio: bytes, fmt: str) -> tuple[bytes, str]:
    boundary = f"dictate{int(time.time() * 1000)}"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\n"
            f"parakeet\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
            f"filename=\"audio.{fmt}\"\r\nContent-Type: application/octet-stream\r\n\r\n"
            ).encode() + audio + f"\r\n--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


PAGE = (Path(__file__).resolve().parent / "dictate_page.html")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        # Every request, including 404s and failures: the phone's setup errors were
        # invisible before because only successful transcriptions were logged.
        log(f"{self.command} {urlparse(self.path).path} -> {code} "
            f"ua={self.headers.get('User-Agent', '-')[:60]}")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj).encode(), "application/json")

    def _path(self) -> str:
        p = urlparse(self.path).path
        return p[len("/dictate"):] or "/" if p.startswith("/dictate") else p

    def do_GET(self):
        p = self._path()
        if p in ("/", "/index.html"):
            self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        elif p == "/health":
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{COHERE_PORT}/health", timeout=2) as r:
                    cohere = json.loads(r.read())
            except Exception as e:  # noqa: BLE001
                cohere = {"ok": False, "error": str(e)}
            self._json(200, {"ok": True, "engine": ENGINE, "cohere": cohere,
                             "llm_polish": LLM_POLISH})
        elif p == "/history":
            self._json(200, history())
        elif p in ("/v1/models", "/models"):
            self._json(200, {"object": "list", "data": [
                {"id": "whisper-1", "object": "model"},
                {"id": "parakeet", "object": "model"},
                {"id": CLEAN_MODEL, "object": "model"}]})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        qos.set_interactive()
        p = self._path()
        if p in ("/v1/audio/transcriptions", "/audio/transcriptions"):
            return self._transcribe()
        if p in ("/v1/chat/completions", "/chat/completions"):
            return self._chat_completions()
        self._json(404, {"error": "not found"})

    def _transcribe(self):
        length = int(self.headers.get("Content-Length", 0))
        if length <= 0 or length > MAX_UPLOAD:
            return self._json(400, {"error": f"bad upload size {length}"})
        if length < MIN_UPLOAD:
            self.rfile.read(length)
            return self._json(400, {"error": f"recording too short ({length} bytes) - nothing to transcribe"})
        body = self.rfile.read(length)
        ctype = self.headers.get("Content-Type", "")
        qs = parse_qs(urlparse(self.path).query)
        raw_only = (qs.get("raw", ["0"])[0] == "1") or _form_field(body, ctype, "raw") == "1"
        source = qs.get("source", [None])[0] or _form_field(body, ctype, "source") or "keyboard"
        t0 = time.perf_counter()
        try:
            raw, engine = _stt_engine(body, ctype)
        except Exception as e:  # noqa: BLE001
            DATA.mkdir(parents=True, exist_ok=True)
            keep = DATA / f"failed-{int(time.time())}.bin"
            keep.write_bytes(body)
            log(f"STT failed: {e}; upload kept at {keep}")
            return self._json(502, {"error": f"transcription failed: {e}", "audio_saved": str(keep)})
        t_stt = time.perf_counter() - t0
        _keep_audio(body)
        if raw_only:
            text, status = raw, "raw-requested"
        else:
            text, status = clean_text(raw, allow_cold=(source == "page"))
        secs = time.perf_counter() - t0
        record({"ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "source": source, "status": status, "engine": engine, "raw": raw, "text": text,
                "audio_bytes": length, "stt_s": round(t_stt, 2), "total_s": round(secs, 2)})
        log(f"{source}: {len(raw.split())} words {length} bytes engine={engine} "
            f"stt={t_stt:.1f}s total={secs:.1f}s {status}")
        self._json(200, {"text": text, "raw": raw, "cleanup": status, "engine": engine})

    def _chat_completions(self):
        length = int(self.headers.get("Content-Length", 0))
        try:
            req = json.loads(self.rfile.read(length) or b"{}")
            audio = _chat_audio(req.get("messages", []))
            if audio is not None:
                # The keyboard's "single-call" mode sends the recording here as an
                # input_audio part; the text model can't hear it, so transcribe it.
                raw = _stt(*_multipart(*audio))
                text, status = clean_text(raw, allow_cold=False)
                record({"ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "source": "keyboard-chat-audio", "status": status, "raw": raw,
                        "text": text})
                log(f"keyboard-chat-audio: {len(raw.split())} words {status}")
            else:
                text = _chat_openai(req.get("messages", []), timeout=60,
                                    temperature=float(req.get("temperature", 0.2)),
                                    base=REWORD_OLLAMA, model=REWORD_MODEL)
        except Exception as e:  # noqa: BLE001
            log(f"chat/completions failed: {e}")
            return self._json(502, {"error": {"message": f"local model failed: {e}"}})
        self._json(200, {
            "id": f"chatcmpl-{int(time.time()*1000)}", "object": "chat.completion",
            "created": int(time.time()), "model": REWORD_MODEL,
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": text}}],
        })


def main() -> None:
    qos.set_interactive()
    DATA.mkdir(parents=True, exist_ok=True)
    log(f"dictate gateway starting on {HOST}:{PORT} (stt={STT_URL}, clean={CLEAN_MODEL})")
    if LLM_POLISH:
        threading.Thread(target=warm_model, daemon=True).start()
    threading.Thread(target=supervise_cohere, daemon=True).start()
    threading.Thread(target=supervise_realtime, daemon=True).start()
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
