"""Tests for read-only OTA firmware endpoints (`/ota/manifest`, `/ota/firmware.bin`)."""
import hashlib
from pathlib import Path
import tempfile
import unittest

import httpx

from bot import make_app
from ota import inspect_esp_image


def make_fake_esp_image(payload: bytes = b"nabu-firmware-payload" * 8) -> bytes:
    header = bytearray(24)
    header[0] = 0xE9  # ESP image magic
    header[23] = 1    # hash_appended = 1
    body = bytes(header) + payload
    digest = hashlib.sha256(body).digest()
    return body + digest


class OtaEndpointsTest(unittest.IsolatedAsyncioTestCase):
    async def test_manifest_and_download_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            ota_dir = Path(tmp)
            app = make_app({"ota_dir": tmp})
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as c:
                    # Nothing staged yet
                    self.assertEqual((await c.get("/ota/manifest")).status_code, 404)
                    self.assertEqual((await c.get("/ota/firmware.bin")).status_code, 404)

                    # Invalid binary rejected
                    fw = ota_dir / "firmware.bin"
                    fw.write_bytes(b"not an esp image" * 10)
                    self.assertEqual((await c.get("/ota/manifest")).status_code, 404)
                    self.assertEqual((await c.get("/ota/firmware.bin")).status_code, 404)

                    # Valid ESP-IDF image served with exact digest & size
                    img1 = make_fake_esp_image(b"version-one-" * 16)
                    fw.write_bytes(img1)
                    r = await c.get("/ota/manifest")
                    self.assertEqual(r.status_code, 200)
                    expected1 = inspect_esp_image(img1)
                    self.assertEqual(r.json(), expected1)

                    dl = await c.get("/ota/firmware.bin")
                    self.assertEqual(dl.status_code, 200)
                    self.assertEqual(dl.content, img1)
                    self.assertEqual(int(dl.headers["content-length"]), len(img1))

                    # Replacing firmware.bin invalidates cache
                    img2 = make_fake_esp_image(b"version-two-longer-" * 20)
                    tmp_fw = ota_dir / "firmware.bin.tmp"
                    tmp_fw.write_bytes(img2)
                    tmp_fw.replace(fw)
                    r2 = await c.get("/ota/manifest")
                    self.assertEqual(r2.status_code, 200)
                    self.assertEqual(r2.json(), inspect_esp_image(img2))
                    self.assertNotEqual(r2.json()["sha256"], expected1["sha256"])

                    # Corrupted digest rejected
                    bad = bytearray(img2)
                    bad[-1] ^= 0xFF
                    fw.write_bytes(bytes(bad))
                    self.assertEqual((await c.get("/ota/manifest")).status_code, 404)


if __name__ == "__main__":
    unittest.main()
