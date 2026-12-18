"""Read-only OTA firmware staging store for nabu.

Expects an ESP-IDF application binary at `<ota_dir>/firmware.bin` (produced by
`espflash save-image --chip esp32s3 ...`, i.e. `just ota`). Validates the ESP image magic
(`0xE9`) and appended SHA-256 validation digest before serving it.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from loguru import logger

_ESP_IMAGE_MAGIC = 0xE9
_MIN_IMAGE_BYTES = 64


def inspect_esp_image(data: bytes) -> dict[str, Any] | None:
    """Validate an ESP-IDF app image and return `{"sha256": <hex>, "size": <int>}`."""
    if len(data) < _MIN_IMAGE_BYTES:
        return None
    if data[0] != _ESP_IMAGE_MAGIC or data[23] != 1:
        return None
    expected = data[-32:]
    actual = hashlib.sha256(data[:-32]).digest()
    if actual != expected:
        return None
    return {"sha256": expected.hex(), "size": len(data)}


class OtaStore:
    """Serves a staged `firmware.bin` from `ota_dir`, caching manifest computation by stat."""

    def __init__(self, ota_dir: str | Path):
        self.ota_dir = Path(ota_dir)
        self._cache_key: tuple[int, int, int] | None = None
        self._cache_manifest: dict[str, Any] | None = None

    @property
    def firmware_path(self) -> Path:
        return self.ota_dir / "firmware.bin"

    def manifest(self) -> dict[str, Any] | None:
        path = self.firmware_path
        try:
            st = path.stat()
        except FileNotFoundError:
            self._cache_key = None
            self._cache_manifest = None
            return None

        key = (st.st_mtime_ns, st.st_size, st.st_ino)
        if key == self._cache_key:
            return self._cache_manifest

        try:
            data = path.read_bytes()
        except OSError:
            return None

        info = inspect_esp_image(data)
        if info is None:
            logger.warning(f"ota: ignoring invalid ESP-IDF firmware image at {path}")
        self._cache_key = key
        self._cache_manifest = info
        return info
