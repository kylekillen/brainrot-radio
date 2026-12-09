"""Live (streaming) dictation for the Dictate keyboard, on Cohere Transcribe 2 Nano.

Dictate can stream to a server of one's own that speaks the slice of the OpenAI realtime
protocol it uses (Dictate issue #249; see tools/mock_realtime_server.py in DevEmperor/Dictate):

    client -> session.update, input_audio_buffer.append {audio: b64 PCM16 mono 24 kHz}...,
              input_audio_buffer.commit (when Kyle stops)
    server -> conversation.item.input_audio_transcription.delta {delta}   (live preview, appended)
              conversation.item.input_audio_transcription.completed {transcript}  (after commit;
              replaces the preview, and Dictate closes the socket)

How we make it live without a streaming model: every time Kyle pauses (~0.35 s of quiet after
speech, or at the quietest point once a stretch runs past MAX_SEG_S), that stretch goes to the
Nano server (cohere_stt.py, :8768) and comes back as a delta in ~0.1-0.2 s. When he stops, the
WHOLE recording is transcribed once more in clean mode (2 min of speech ~1 s) and sent as the
final, so the text that stays is the same quality as a non-live dictation; the per-pause pieces
are only the preview. If Cohere fails the final falls back to Parakeet (:8766), then to the
stitched pieces. Nano is a transcriber, not a chat model: it cannot answer what it hears.

Runs from the Cohere venv (needs websockets), started and supervised by dictate_gateway.py.
Served to the phone through Tailscale: /dictate/v1/realtime -> 127.0.0.1:8769/v1/realtime.
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import sys
import time
import urllib.request
import uuid
import wave
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from websockets.asyncio.server import serve

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dictation_rules import rule_clean  # noqa: E402

HOST = "127.0.0.1"
PORT = int(os.environ.get("DICTATE_REALTIME_PORT", "8769"))
COHERE_URL = f"http://127.0.0.1:{os.environ.get('COHERE_STT_PORT', '8768')}/v1/audio/transcriptions"
PARAKEET_URL = os.environ.get("DICTATE_STT_URL", "http://127.0.0.1:8766/v1/audio/transcriptions")
DATA = Path(os.environ.get("DICTATE_DATA", str(Path.home() / ".observer" / "dictation")))
HISTORY = DATA / "history.jsonl"
LOG = Path(__file__).resolve().parent / "dictate_realtime.log"
KEEP_AUDIO = int(os.environ.get("DICTATE_KEEP_AUDIO", "40"))

RATE = 24_000                 # what Dictate's OpenAI-shaped session sends
FRAME = RATE // 50            # 20 ms analysis frames
PAUSE_FRAMES = 18             # 360 ms of quiet after speech = a place to cut
MIN_SEG_S = 1.2               # don't cut pieces shorter than this
MAX_SEG_S = 12.0              # a stretch with no pause gets cut at its quietest point
FULL_PASS_MAX_S = 600         # longer than this, the final is the stitched pieces


def log(msg: str) -> None:
    line = f"{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        with open(LOG, "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


def wav_bytes(pcm: np.ndarray) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.astype("<i2").tobytes())
    return buf.getvalue()


def _post(url: str, wav: bytes, timeout: float) -> str:
    b = uuid.uuid4().hex
    body = (f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"live.wav\"\r\n"
            f"Content-Type: audio/wav\r\n\r\n").encode() + wav + (
        f"\r\n--{b}\r\nContent-Disposition: form-data; name=\"transcript_mode\"\r\n\r\nclean"
        f"\r\n--{b}--\r\n").encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": f"multipart/form-data; boundary={b}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return (json.loads(r.read()).get("text") or "").strip()


def transcribe(pcm: np.ndarray, *, final: bool) -> tuple[str, str]:
    """(text, engine). Cohere Nano; for the final, Parakeet if Cohere is down."""
    wav = wav_bytes(pcm)
    secs = len(pcm) / RATE
    try:
        return _post(COHERE_URL, wav, 10 + secs / 10), "cohere"
    except Exception as e:  # noqa: BLE001
        log(f"cohere failed ({e})" + ("; final falls back to parakeet" if final else ""))
        if not final:
            return "", "none"
    return _post(PARAKEET_URL, wav, 60 + secs / 2), "parakeet"


def record(entry: dict, pcm: np.ndarray) -> None:
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        with open(HISTORY, "a") as f:
            f.write(json.dumps(entry) + "\n")
        if KEEP_AUDIO > 0:
            d = DATA / "audio"
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-live.wav").write_bytes(wav_bytes(pcm))
            olds = sorted(d.glob("*"), key=lambda p: p.name)
            for old in olds[:-KEEP_AUDIO]:
                old.unlink()
    except OSError as e:
        log(f"record failed: {e}")


class Session:
    def __init__(self, ws):
        self.ws = ws
        self.pcm = bytearray()       # everything received
        self.cut = 0                 # samples already sent as preview
        self.pieces: list[str] = []
        self.busy: asyncio.Task | None = None
        self.t0 = time.perf_counter()

    def samples(self) -> np.ndarray:
        n = len(self.pcm) // 2
        return np.frombuffer(bytes(self.pcm[: n * 2]), dtype="<i2")

    async def send(self, obj: dict) -> None:
        await self.ws.send(json.dumps(obj))

    def tail(self) -> np.ndarray:
        """Samples not yet previewed (copying only those, not the whole take)."""
        b = bytes(self.pcm[self.cut * 2:])
        return np.frombuffer(b[: len(b) // 2 * 2], dtype="<i2")

    def find_cut(self, seg: np.ndarray) -> int | None:
        """Sample index (absolute) to end the next preview piece at, or None to keep listening."""
        nfr = len(seg) // FRAME
        if nfr * FRAME < MIN_SEG_S * RATE:
            return None
        fr = seg[: nfr * FRAME].astype(np.float32).reshape(nfr, FRAME)
        rms = np.sqrt((fr ** 2).mean(axis=1))
        floor = float(np.percentile(rms, 15))
        # Adaptive to room noise, but capped: in a stretch of unbroken speech the 15th percentile
        # IS speech, and an uncapped threshold would call the whole stretch silence and skip it.
        thr = max(250.0, min(floor * 2.5, 1500.0))
        loud = rms > thr
        if not loud.any():
            # nothing but quiet: skip it so silence is never "heard" as words
            if nfr * FRAME > 3 * RATE:
                self.cut += (nfr - PAUSE_FRAMES) * FRAME
            return None
        min_fr = int(MIN_SEG_S * 50)
        run = 0
        for i in range(nfr):
            run = run + 1 if not loud[i] else 0
            if run >= PAUSE_FRAMES and i >= min_fr and loud[: i - run + 1].any():
                return self.cut + (i - run // 2) * FRAME
        if nfr * FRAME >= MAX_SEG_S * RATE:
            lo = int(nfr * 0.5)
            q = lo + int(np.argmin(rms[lo:]))
            return self.cut + q * FRAME
        return None

    async def maybe_preview(self) -> None:
        if self.busy and not self.busy.done():
            return
        seg = self.tail()
        start = self.cut
        end = self.find_cut(seg)
        if end is None:
            return
        piece = seg[: end - start].copy()
        self.cut = end
        self.busy = asyncio.create_task(self._preview(piece))

    async def _preview(self, piece: np.ndarray) -> None:
        text, _ = await asyncio.to_thread(transcribe, piece, final=False)
        if text:
            self.pieces.append(text)
            # A pause is not always a sentence end: drop the period Nano puts on every piece so the
            # preview doesn't read "Please provide me. a plain..."; the final pass punctuates properly.
            if text.endswith(".") and not text.endswith(".."):
                text = text[:-1]
            await self.send({"type": "conversation.item.input_audio_transcription.delta",
                             "item_id": "live", "content_index": 0,
                             "delta": ("" if len(self.pieces) == 1 else " ") + text})

    async def finish(self) -> None:
        if self.busy and not self.busy.done():
            try:
                await self.busy
            except Exception:  # noqa: BLE001
                pass
        x = self.samples()
        secs = len(x) / RATE
        t = time.perf_counter()
        engine = "pieces"
        try:
            if secs < 0.3:
                raw = ""
            elif secs <= FULL_PASS_MAX_S:
                raw, engine = await asyncio.to_thread(transcribe, x, final=True)
            else:
                rest, _ = await asyncio.to_thread(transcribe, x[self.cut:], final=False)
                raw = " ".join(self.pieces + ([rest] if rest else []))
        except Exception as e:  # noqa: BLE001
            log(f"final transcription failed ({e}); sending the stitched pieces")
            raw = " ".join(self.pieces)
        text = rule_clean(raw) if raw.strip() else ""
        stt_s = time.perf_counter() - t
        await self.send({"type": "conversation.item.input_audio_transcription.completed",
                         "item_id": "live", "content_index": 0, "transcript": text})
        log(f"live: {secs:.1f}s audio, {len(self.pieces)} preview pieces, final {len(text.split())} words "
            f"engine={engine} final_stt={stt_s:.2f}s")
        if text:
            record({"ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "source": "keyboard-live",
                    "status": "clean", "engine": engine, "raw": raw, "text": text,
                    "audio_bytes": len(x) * 2, "audio_s": round(secs, 1), "stt_s": round(stt_s, 2),
                    "preview_pieces": len(self.pieces)}, x)
        self.pcm.clear()
        self.cut = 0
        self.pieces = []


async def handler(ws):
    path = getattr(ws.request, "path", "?")
    ua = ws.request.headers.get("User-Agent", "?")
    log(f"connect path={path} ua={ua}")
    s = Session(ws)
    frames = 0
    try:
        async for raw in ws:
            if isinstance(raw, bytes):
                continue
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            kind = msg.get("type", "")
            if kind == "input_audio_buffer.append":
                s.pcm += base64.b64decode(msg.get("audio", ""))
                frames += 1
                if frames % 5 == 0:
                    await s.maybe_preview()
            elif kind == "input_audio_buffer.commit":
                await s.finish()
            elif kind in ("session.update", "transcription_session.update"):
                fmt = (((msg.get("session") or {}).get("audio") or {}).get("input") or {}).get("format") or {}
                if fmt.get("rate") not in (None, RATE):
                    log(f"warning: client sends {fmt.get('rate')} Hz, expected {RATE}")
                await s.send({"type": "session.updated", "session": msg.get("session", {})})
            elif kind == "input_audio_buffer.clear":
                s.pcm.clear()
                s.cut = 0
                s.pieces = []
    except Exception as e:  # noqa: BLE001
        if "ConnectionClosed" not in type(e).__name__:
            log(f"session error: {type(e).__name__}: {e}")
    finally:
        log(f"closed after {frames} frames")


async def main() -> None:
    log(f"dictate realtime starting on ws://{HOST}:{PORT}/v1/realtime")
    async with serve(handler, HOST, PORT, max_size=8 * 1024 * 1024, ping_interval=20, ping_timeout=60):
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
