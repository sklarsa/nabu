"""Reference vectors for the Rust wake-word code (run inside the training image: `just golden`).

frontend      piper says a phrase -> tests/data/frontend_in.s16 and the reference frontend's
              frames -> tests/data/frontend_out.u16
model NAME    frontend_out.u16 -> that model's int8 input -> tflite-micro, chunk by chunk
              -> NAME_in.i8 / NAME_out.u8 (in tests/data, or models/odysseus for the user's model)

Never feeds the user's voice: all audio here is synthetic.
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from scipy.io import wavfile
from scipy.signal import resample_poly

DATA = Path("tests/data")
PIPER_MODEL = "/opt/piper/models/en_US-libritts_r-medium.pt"
PHRASE = "Okay Nabu. Odysseus, what's the weather?"
SCALE = 0.0390625  # pymicro-features' float = uint16 * SCALE, exactly (5/128)


def piper(text: str) -> np.ndarray:
    """One fixed piper utterance as 16 kHz int16."""
    with tempfile.TemporaryDirectory() as out:
        subprocess.run(
            [sys.executable, "-m", "piper_sample_generator", text, "--model", PIPER_MODEL,
             "--max-samples", "1", "--batch-size", "1", "--max-speakers", "1",
             "--output-dir", out],
            check=True,
        )
        rate, audio = wavfile.read(next(Path(out).glob("*.wav")))
    if rate != 16000:
        audio = resample_poly(audio.astype(np.float64), 16000, rate)
        audio = np.clip(np.round(audio), -32768, 32767)
    return audio.astype(np.int16)


def frontend_frames(audio: np.ndarray) -> np.ndarray:
    """Every frame pymicro-features emits, fed 160 samples at a time, as uint16."""
    from pymicro_features import MicroFrontend

    fe, frames = MicroFrontend(), []
    raw = audio.tobytes()
    for i in range(0, len(raw) - 320 + 1, 320):
        out = fe.process_samples(raw[i : i + 320])
        assert out.samples_read == 160
        if out.features:
            u = np.array(out.features, dtype=np.float64) / SCALE
            assert np.all(u == np.round(u)), "feature not a multiple of 0.0390625"
            frames.append(u.astype(np.uint16))
    return np.array(frames, dtype=np.uint16)


def frontend() -> None:
    audio = np.concatenate([piper(PHRASE), np.zeros(8000, dtype=np.int16)])
    audio = audio[: len(audio) // 160 * 160]
    frames = frontend_frames(audio)
    DATA.mkdir(parents=True, exist_ok=True)
    audio.astype("<i2").tofile(DATA / "frontend_in.s16")
    frames.astype("<u2").tofile(DATA / "frontend_out.u16")
    print(f"frontend: {len(audio)} samples -> {len(frames)} frames")


def to_int8(u: np.ndarray, scale: float, zero_point: int) -> np.ndarray:
    """Same formula as src/wake/frontend.rs to_int8 (f32, round half up; inputs are >= 0)."""
    v = u.astype(np.float32) * np.float32(SCALE) / np.float32(scale)
    q = (v + np.float32(0.5)).astype(np.int32) + zero_point
    return np.clip(q, -128, 127).astype(np.int8)


def model(name: str) -> None:
    from tflite_micro.python.tflite_micro import runtime

    out_dir = Path("models/odysseus") if name == "odysseus" else DATA
    tfl = Path(f"models/{name}/{name}.tflite")
    interp = runtime.Interpreter.from_file(str(tfl))
    det = interp.get_input_details(0)
    scale, zp = det["quantization_parameters"]["scales"][0], det["quantization_parameters"]["zero_points"][0]
    frames_per = det["shape"][1]
    u = np.fromfile(DATA / "frontend_out.u16", dtype="<u2").reshape(-1, 40)
    q = to_int8(u, scale, int(zp))
    chunks = [q[i : i + frames_per] for i in range(0, len(q) - frames_per + 1, frames_per)]
    outs = []
    for c in chunks:
        interp.set_input(c.reshape(det["shape"]), 0)
        interp.invoke()
        outs.append(int(interp.get_output(0).reshape(-1)[0]))
    np.concatenate(chunks).astype(np.int8).tofile(out_dir / f"{name}_in.i8")
    np.array(outs, dtype=np.uint8).tofile(out_dir / f"{name}_out.u8")
    print(f"{name}: scale {scale} zp {zp}, {len(chunks)} invokes, max p {max(outs)}/256")


if __name__ == "__main__":
    {"frontend": lambda: frontend(), "model": lambda: model(sys.argv[2])}[sys.argv[1]]()
