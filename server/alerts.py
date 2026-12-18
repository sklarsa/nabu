"""Proactive audio alert hub for nabu (`GET /device`, `GET /alert`, `POST /announce`).

- `/device`: lightweight persistent control WebSocket held by the board while Wi-Fi is up.
  Server sends compact JSON `{"type":"alert"}` whenever an announcement or ringing timer is ready.
- `/alert`: on-demand audio WebSocket opened by the board when `Ready`. Server streams
  16 kHz s16le mono PCM (chime + optional TTS). For `mode="ring"`, loops chime + spoken label
  with a 2.5 s quiet pause (sending `{"type":"pause"}` so the speaker drains silent and
  "Okay Nabu" can dismiss it easily) until the board closes the socket or timeout elapses.
"""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import json
import math
import time
import uuid

from fastapi import WebSocket, WebSocketDisconnect
import httpx
from loguru import logger
import numpy as np

RATE = 16000
TTS_RATE = 24000
CHUNK_MS = 20
CHUNK_BYTES = RATE * 2 * CHUNK_MS // 1000  # 640 bytes = 20 ms of 16 kHz s16le mono
RING_PAUSE_SECS = 2.5
DEFAULT_RING_TIMEOUT_SECS = 60.0


def synthesize_chime(volume: float = 0.5) -> bytes:
    """Pleasant 3-note ascending timer chime (C5-E5-G5, ~0.65 s) as 16 kHz s16le mono PCM."""
    vol = max(0.05, min(float(volume), 1.0))
    amp = 14000.0 * vol
    notes = [(523.25, 0.16), (659.25, 0.16), (783.99, 0.26)]
    gap = np.zeros(int(RATE * 0.035), dtype=np.float32)
    parts: list[np.ndarray] = []
    for freq, dur in notes:
        n = int(RATE * dur)
        t = np.arange(n, dtype=np.float32) / RATE
        # Gentle fundamental + soft 2nd harmonic with smooth attack/decay
        wave = 0.85 * np.sin(2.0 * math.pi * freq * t) + 0.15 * np.sin(4.0 * math.pi * freq * t)
        fade_in = min(int(RATE * 0.01), n // 4)
        fade_out = min(int(RATE * 0.04), n // 2)
        env = np.ones(n, dtype=np.float32)
        if fade_in > 0:
            env[:fade_in] = np.linspace(0.0, 1.0, fade_in, dtype=np.float32)
        if fade_out > 0:
            env[-fade_out:] = np.linspace(1.0, 0.0, fade_out, dtype=np.float32)
        parts.append(wave * env * amp)
        parts.append(gap)
    audio = np.concatenate(parts)
    return np.clip(np.round(audio), -32768, 32767).astype("<i2").tobytes()


def resample_24k_to_16k(pcm_24k: bytes, volume: float = 1.0) -> bytes:
    """Resample 24 kHz s16le mono PCM to 16 kHz s16le mono and apply volume scaling."""
    n_in = len(pcm_24k) // 2
    if n_in == 0:
        return b""
    samples = np.frombuffer(pcm_24k[: n_in * 2], dtype="<i2").astype(np.float32)
    n_out = max(1, int(round(n_in * RATE / TTS_RATE)))
    xp = np.arange(n_in, dtype=np.float32)
    x = np.linspace(0.0, max(0, n_in - 1), n_out, dtype=np.float32)
    out = np.interp(x, xp, samples) * float(volume)
    return np.clip(np.round(out), -32768, 32767).astype("<i2").tobytes()


async def synthesize_tts_pcm(tts_cfg: dict | None, text: str) -> bytes:
    """Synthesize `text` via the configured OpenAI-compatible `/audio/speech` endpoint."""
    if not tts_cfg or not text.strip() or "url" not in tts_cfg:
        return b""
    url = f"{tts_cfg['url'].rstrip('/')}/audio/speech"
    payload: dict = {
        "model": tts_cfg["model"],
        "voice": tts_cfg.get("voice", "default"),
        "input": text.strip(),
        "response_format": "pcm",
    }
    if tts_cfg.get("instructions"):
        payload["instructions"] = tts_cfg["instructions"]
    if isinstance(tts_cfg.get("extra"), dict):
        payload.update(tts_cfg["extra"])

    headers = {}
    if key := tts_cfg.get("key"):
        headers["Authorization"] = f"Bearer {key}"

    volume = float(tts_cfg.get("volume", 0.5))
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.post(url, json=payload, headers=headers)
            r.raise_for_status()
            return resample_24k_to_16k(r.content, volume=volume)
    except Exception as e:
        logger.warning(f"alert TTS failed ({type(e).__name__}: {e}); falling back to chime only")
        return b""


@dataclass
class Alert:
    text: str
    mode: str = "once"  # "once" (announcement/reminder) or "ring" (repeating timer/alarm)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    timer_id: str | None = None
    ring_timeout_secs: float = DEFAULT_RING_TIMEOUT_SECS
    on_done: Callable[[str], None] | None = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)


class AlertHub:
    """Coordinates device control WebSockets (`/device`) and alert audio delivery (`/alert`)."""

    def __init__(
        self,
        tts_cfg: dict | None = None,
        *,
        tts_fn: Callable[[str], Awaitable[bytes]] | None = None,
        voice_state=None,
        ring_pause_secs: float = RING_PAUSE_SECS,
        pace_audio: bool = True,
    ):
        self._tts_cfg = tts_cfg
        self._tts_fn = tts_fn
        self._voice_state = voice_state
        self._ring_pause_secs = ring_pause_secs
        self._pace_audio = pace_audio
        self._devices: set[WebSocket] = set()
        self._queue: deque[Alert] = deque()
        self._active: Alert | None = None

    @property
    def device_count(self) -> int:
        return len(self._devices)

    @property
    def pending_count(self) -> int:
        return len(self._queue) + (1 if self._active is not None else 0)

    def _volume(self) -> float:
        if isinstance(self._tts_cfg, dict):
            return float(self._tts_cfg.get("volume", 0.5))
        return 0.5

    async def enqueue(self, alert: Alert):
        self._queue.append(alert)
        await self.notify_devices()

    def cancel_by_timer_id(self, timer_id: str) -> bool:
        """Cancel a queued or actively ringing alert for `timer_id`."""
        removed = False
        if self._active is not None and self._active.timer_id == timer_id:
            self._active.cancel_event.set()
            removed = True
        kept: deque[Alert] = deque()
        while self._queue:
            item = self._queue.popleft()
            if item.timer_id == timer_id:
                item.cancel_event.set()
                removed = True
            else:
                kept.append(item)
        self._queue = kept
        return removed

    async def notify_devices(self):
        if not self._queue or not self._devices:
            return
        msg = json.dumps({"type": "alert"}, separators=(",", ":"))
        dead: list[WebSocket] = []
        for ws in list(self._devices):
            try:
                await ws.send_text(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._devices.discard(ws)

    async def handle_device_ws(self, ws: WebSocket):
        """Serve persistent `/device` control connection."""
        await ws.accept()
        self._devices.add(ws)
        logger.info(f"device control connected ({len(self._devices)} active)")
        try:
            if self._queue:
                await self.notify_devices()
            while True:
                msg = await ws.receive()
                if msg.get("type") == "websocket.disconnect":
                    break
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            self._devices.discard(ws)
            logger.info(f"device control disconnected ({len(self._devices)} active)")

    async def _build_clip(self, alert: Alert) -> bytes:
        chime = synthesize_chime(self._volume())
        if self._tts_fn is not None:
            speech = await self._tts_fn(alert.text)
        else:
            tts_cfg = dict(self._tts_cfg) if isinstance(self._tts_cfg, dict) else self._tts_cfg
            if isinstance(tts_cfg, dict) and self._voice_state is not None:
                if self._voice_state.instructions:
                    tts_cfg["instructions"] = self._voice_state.instructions
                else:
                    tts_cfg.pop("instructions", None)
            speech = await synthesize_tts_pcm(tts_cfg, alert.text)
        if not speech:
            return chime
        gap = b"\x00" * (RATE * 2 * 150 // 1000)  # 150 ms gap between chime and voice
        return chime + gap + speech

    async def handle_alert_ws(self, ws: WebSocket):
        """Serve on-demand `/alert` audio stream for the next queued alert."""
        await ws.accept()
        if not self._queue:
            await ws.close()
            return

        alert = self._queue.popleft()
        self._active = alert
        logger.info(f"alert {alert.id} start (mode={alert.mode})")
        dismissed = asyncio.Event()

        async def _watch_client():
            try:
                while True:
                    msg = await ws.receive()
                    if msg.get("type") == "websocket.disconnect":
                        dismissed.set()
                        break
            except (WebSocketDisconnect, RuntimeError):
                dismissed.set()

        watcher = asyncio.create_task(_watch_client())
        try:
            clip = await self._build_clip(alert)
            deadline = time.monotonic() + alert.ring_timeout_secs

            while not dismissed.is_set() and not alert.cancel_event.is_set():
                # Stream one chime + spoken clip at real-time pace
                for off in range(0, len(clip), CHUNK_BYTES):
                    if dismissed.is_set() or alert.cancel_event.is_set():
                        break
                    await ws.send_bytes(clip[off : off + CHUNK_BYTES])
                    if self._pace_audio:
                        await asyncio.sleep(CHUNK_MS / 1000.0)

                if alert.mode != "ring" or dismissed.is_set() or alert.cancel_event.is_set():
                    break
                if time.monotonic() >= deadline:
                    logger.info(f"alert {alert.id} ring timed out")
                    break

                # Tell the device to drain the amp silent so "Okay Nabu" can be heard cleanly
                await ws.send_text('{"type":"pause"}')
                remaining_pause = min(self._ring_pause_secs, max(0.0, deadline - time.monotonic()))
                if remaining_pause <= 0:
                    break

                # Wait out the quiet gap, waking immediately if dismissed or canceled
                wait_dismiss = asyncio.create_task(dismissed.wait())
                wait_cancel = asyncio.create_task(alert.cancel_event.wait())
                try:
                    await asyncio.wait(
                        {wait_dismiss, wait_cancel},
                        timeout=remaining_pause,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                finally:
                    wait_dismiss.cancel()
                    wait_cancel.cancel()
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            watcher.cancel()
            try:
                await watcher
            except asyncio.CancelledError:
                pass
            if self._active is alert:
                self._active = None
            if alert.on_done is not None:
                try:
                    alert.on_done(alert.id)
                except Exception as e:
                    logger.warning(f"alert {alert.id} on_done failed: {e}")
            try:
                await ws.close()
            except Exception:
                pass
            logger.info(f"alert {alert.id} finished (dismissed={dismissed.is_set()})")
            if self._queue:
                await self.notify_devices()
