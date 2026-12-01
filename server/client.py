"""Plays the board against a running server: speaks each question (Kokoro via speaches) into
one session at real time, mutes while the reply plays, then stays silent until the server
closes. Prints events with timestamps and saves the replies.

  docker compose -f server/compose.yml run --rm odysseus python client.py "q1" "q2" ...
  (no questions: say nothing, to check the idle close)"""
import asyncio
import audioop  # stdlib until 3.13; this image is 3.12
import json
import sys
import time
import wave

import httpx
import websockets

SPEECH = "http://speech:8000/v1/audio/speech"
CHUNK = 640  # 20 ms at 16 kHz s16le


def say(text: str) -> bytes:
    r = httpx.post(SPEECH, json={"model": "speaches-ai/Kokoro-82M-v1.0-ONNX", "voice": "am_michael",
                                 "input": text, "response_format": "pcm"}, timeout=60)
    r.raise_for_status()
    return audioop.ratecv(r.content, 2, 1, 24000, 16000, None)[0]


async def main(questions, url):
    t0 = time.monotonic()
    log = lambda m: print(f"{time.monotonic() - t0:6.2f}s {m}", flush=True)
    pause = b"\0" * (32000 * 8 // 10)  # "a | b": 0.8 s of silence mid-sentence
    clips = [pause.join(say(p) for p in q.split("|")) for q in questions]
    async with websockets.connect(url) as ws:
        state = {"listening": asyncio.Event(), "muted": False, "spoke_end": None, "reply": bytearray()}

        async def rx():
            async for m in ws:
                if isinstance(m, bytes):
                    if not state["reply"] and state["spoke_end"]:
                        log(f"first reply audio, {time.monotonic() - state['spoke_end']:.2f}s after speech end")
                    state["muted"] = True  # audio may beat the "speaking" event
                    state["reply"] += m
                else:
                    e = json.loads(m)["type"]
                    log(e)
                    if e == "speaking":
                        state["muted"] = True
                    elif e == "listening":
                        state["muted"] = False
                        state["listening"].set()
            log("server closed the session")

        r = asyncio.create_task(rx())
        for i, (q, pcm) in enumerate(zip(questions, clips)):
            await state["listening"].wait()
            state["listening"].clear()
            log(f"saying: {q}")
            for j in range(0, len(pcm), CHUNK):
                await ws.send(pcm[j:j + CHUNK])
                await asyncio.sleep(0.02)
            state["spoke_end"], state["reply"] = time.monotonic(), bytearray()
            while not state["listening"].is_set() and not r.done():  # trailing room silence
                if not state["muted"]:
                    await ws.send(b"\0" * CHUNK)
                await asyncio.sleep(0.02)
            with wave.open(f"/tmp/reply{i}.wav", "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(state["reply"])
            log(f"reply {len(state['reply']) / 32000:.1f}s")
        while not r.done():  # silence until the server hangs up
            if not state["muted"]:
                try:
                    await ws.send(b"\0" * CHUNK)
                except websockets.ConnectionClosed:
                    break
            await asyncio.sleep(0.02)
        await r


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:], "ws://odysseus:8080/session"))
