"""Tests for SQLite timers, alert hub (`/device`, `/alert`, `POST /announce`), and audio helpers."""
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from alerts import Alert, AlertHub, resample_24k_to_16k, synthesize_chime
from bot import make_app
from plugins import build_registry
from timers import TimerManager, fmt_duration


class AudioHelpersTest(unittest.TestCase):
    def test_chime_and_resample(self):
        chime = synthesize_chime(0.5)
        self.assertGreater(len(chime), 16000)  # > 0.5 s at 16 kHz s16le
        self.assertEqual(len(chime) % 2, 0)

        # 2400 samples at 24 kHz (100 ms) -> 1600 samples at 16 kHz (3200 bytes)
        pcm_24k = (1000).to_bytes(2, "little", signed=True) * 2400
        pcm_16k = resample_24k_to_16k(pcm_24k, volume=0.5)
        self.assertEqual(len(pcm_16k), 1600 * 2)
        first = int.from_bytes(pcm_16k[:2], "little", signed=True)
        self.assertEqual(first, 500)


class TimerManagerTest(unittest.IsolatedAsyncioTestCase):
    async def test_lifecycle_pause_resume_add_cancel_and_persistence(self):
        clock = [1000.0]
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "nabu.db")
            mgr = TimerManager(db, now_fn=lambda: clock[0])

            self.assertEqual(mgr.check_timers(), "No active timers.")
            self.assertEqual(mgr.set_timer(600, "pasta"), "Started pasta timer for 10 minutes.")
            self.assertEqual(mgr.set_timer(1800, "laundry"), "Started laundry timer for 30 minutes.")

            clock[0] += 120.0
            status = mgr.check_timers()
            self.assertIn("pasta timer: 8 minutes left", status)
            self.assertIn("laundry timer: 28 minutes left", status)

            # Ambiguous cancel asks to specify
            self.assertIn("Multiple timers", mgr.modify_timer("cancel"))

            # Pause, advance clock, resume -> remaining unchanged while paused
            self.assertIn("Paused pasta timer with 8 minutes left", mgr.modify_timer("pause", "pasta"))
            clock[0] += 300.0
            self.assertIn("pasta timer: paused with 8 minutes left", mgr.check_timers("pasta"))
            self.assertIn("Resumed pasta timer with 8 minutes left", mgr.modify_timer("resume", "pasta"))

            # Add 2 minutes to pasta
            self.assertIn("10 minutes left", mgr.modify_timer("add", "pasta", seconds=120))
            mgr.close()

            # Reopen DB -> timers persisted cleanly
            mgr2 = TimerManager(db, now_fn=lambda: clock[0])
            self.addCleanup(mgr2.close)
            self.assertEqual(len(mgr2.list_timers()), 2)
            self.assertIn("pasta timer: 10 minutes left", mgr2.check_timers("pasta"))

            # Cancel one, then cancel all
            self.assertEqual(mgr2.modify_timer("cancel", "laundry"), "Canceled laundry timer.")
            self.assertEqual(mgr2.modify_timer("cancel"), "Canceled pasta timer.")
            self.assertEqual(mgr2.check_timers(), "No active timers.")

    async def test_expiry_enqueues_ring_alert_and_deletes_on_done(self):
        clock = [2000.0]
        hub = AlertHub(tts_fn=lambda _t: _fake_tts(), pace_audio=False)
        mgr = TimerManager(":memory:", alert_hub=hub, now_fn=lambda: clock[0])
        self.addCleanup(mgr.close)

        mgr.set_timer(30, "tea")
        self.assertEqual(await mgr.check_due(), [])

        clock[0] += 31.0
        fired = await mgr.check_due()
        self.assertEqual(len(fired), 1)
        self.assertEqual(hub.pending_count, 1)
        self.assertIn("ringing now", mgr.check_timers())

        # Simulate alert completion / dismissal
        alert = hub._queue[0]
        self.assertEqual(alert.mode, "ring")
        self.assertIn("tea timer", alert.text)
        alert.on_done(alert.id)
        self.assertEqual(mgr.check_timers(), "No active timers.")

    async def test_fmt_duration(self):
        self.assertEqual(fmt_duration(45), "45 seconds")
        self.assertEqual(fmt_duration(60), "1 minute")
        self.assertEqual(fmt_duration(125), "2 minutes 5 seconds")
        self.assertEqual(fmt_duration(3660), "1 hour 1 minute")

    async def test_registry_toggle(self):
        reg = await build_registry({
            "db_path": ":memory:",
            "builtins": {"conversions": False, "time": False, "end_session": False,
                         "weather": False, "timers": True, "voice_style": False,
                         "wikipedia": False, "finance": False, "news": False, "dictionary": False,
                         "sports": False, "tides": False, "lists": False},
        })
        self.addAsyncCleanup(reg.aclose)
        self.assertEqual([t.name for t in reg.tools], ["set_timer", "check_timers", "modify_timer"])


async def _fake_tts() -> bytes:
    return b"\x10\x00" * 320


class AlertEndpointsTest(unittest.TestCase):
    def test_announce_notifies_device_and_streams_once(self):
        hub = AlertHub(tts_fn=lambda _t: _fake_tts(), ring_pause_secs=0.05, pace_audio=False)
        app = make_app({"db_path": ":memory:"}, alert_hub=hub)
        with TestClient(app) as client:
            with client.websocket_connect("/device") as dev_ws:
                r = client.post("/announce", json={"text": "Laundry is done.", "mode": "once"})
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.json()["devices"], 1)

                evt = dev_ws.receive_json()
                self.assertEqual(evt, {"type": "alert"})

                # Board opens /alert and receives raw PCM until close
                with client.websocket_connect("/alert") as alert_ws:
                    chunks = []
                    while True:
                        msg = alert_ws.receive()
                        if msg["type"] in ("websocket.close", "websocket.disconnect"):
                            break
                        if msg.get("bytes"):
                            chunks.append(msg["bytes"])
                    total = sum(len(c) for c in chunks)
                    self.assertGreater(total, 16000)

    def test_ringing_timer_emits_pause_and_stops_on_client_dismiss(self):
        hub = AlertHub(tts_fn=lambda _t: _fake_tts(), ring_pause_secs=0.05, pace_audio=False)
        app = make_app({"db_path": ":memory:"}, alert_hub=hub)
        done_calls = []
        with TestClient(app) as client:
            with client.websocket_connect("/device") as dev_ws:
                # Queue a ringing alert directly with an on_done callback
                client.post("/announce", json={"text": "Your pasta timer is done.", "mode": "ring"})
                self.assertEqual(dev_ws.receive_json(), {"type": "alert"})
                hub._queue[0].on_done = lambda aid: done_calls.append(aid)

                with client.websocket_connect("/alert") as alert_ws:
                    saw_audio = False
                    saw_pause = False
                    for _ in range(200):
                        msg = alert_ws.receive()
                        if msg.get("bytes"):
                            saw_audio = True
                        elif msg.get("text") == '{"type":"pause"}':
                            saw_pause = True
                            # Simulate user saying "Okay Nabu" -> board closes /alert
                            alert_ws.close()
                            break
                    self.assertTrue(saw_audio)
                    self.assertTrue(saw_pause)
                self.assertEqual(len(done_calls), 1)
                self.assertEqual(hub.pending_count, 0)


if __name__ == "__main__":
    unittest.main()
