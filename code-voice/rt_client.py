"""Stream an audio file to a Dictate-style realtime endpoint and print what comes back.

usage: rt_client.py <audio> [url] [speed]
Mimics DictateKeyboard's OpenAiRealtimeSession: session.update, 24 kHz PCM16 b64 appends
(~100 ms each), commit at the end, wait for .completed.
"""
import asyncio, base64, json, subprocess, sys, time
from websockets.asyncio.client import connect

src = sys.argv[1]
url = sys.argv[2] if len(sys.argv) > 2 else "ws://127.0.0.1:8769/v1/realtime?intent=transcription"
speed = float(sys.argv[3]) if len(sys.argv) > 3 else 1.0
pcm = subprocess.run(["/opt/homebrew/bin/ffmpeg", "-loglevel", "error", "-i", src, "-ar", "24000", "-ac", "1",
                      "-f", "s16le", "-"], capture_output=True, check=True).stdout
CH = 4800  # 100 ms of 24 kHz PCM16


async def main():
    t0 = time.perf_counter()
    async with connect(url, max_size=None) as ws:
        await ws.send(json.dumps({"type": "session.update", "session": {"type": "transcription", "audio": {
            "input": {"format": {"type": "audio/pcm", "rate": 24000}, "transcription": {"model": ""},
                      "turn_detection": None}}}}))
        partial = []

        async def reader():
            async for m in ws:
                o = json.loads(m)
                t = time.perf_counter() - t0
                if o["type"].endswith(".delta"):
                    partial.append(o["delta"])
                    print(f"[{t:6.1f}s] preview: ...{''.join(partial)[-90:]}", flush=True)
                elif o["type"].endswith(".completed"):
                    print(f"[{t:6.1f}s] FINAL ({len(o['transcript'].split())} words): {o['transcript'][:400]}", flush=True)
                    return o["transcript"]

        rd = asyncio.create_task(reader())
        for i in range(0, len(pcm), CH):
            await ws.send(json.dumps({"type": "input_audio_buffer.append",
                                      "audio": base64.b64encode(pcm[i:i + CH]).decode()}))
            await asyncio.sleep(0.1 / speed)
        t_stop = time.perf_counter()
        await ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
        final = await asyncio.wait_for(rd, 60)
        print(f"audio {len(pcm)/48000:.1f}s; final arrived {time.perf_counter()-t_stop:.2f}s after stop")


asyncio.run(main())
