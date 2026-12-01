#!/usr/bin/env python3
"""Stub odysseus server: implements POST /turn (docs/api.md) by echoing the request audio,
or replying with a fixed WAV. Saves nothing unless --save is given."""
import argparse
import os
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

RATE = 16000


def read_body(h):
    if "chunked" in h.headers.get("Transfer-Encoding", "").lower():
        out = bytearray()
        while True:
            size = int(h.rfile.readline().split(b";")[0].strip(), 16)
            if size == 0:
                while h.rfile.readline() not in (b"\r\n", b"\n", b""):
                    pass  # trailers
                return bytes(out)
            out += h.rfile.read(size)
            h.rfile.readline()  # CRLF after chunk data
    return h.rfile.read(int(h.headers.get("Content-Length", 0)))


def write_wav(path, frames):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(frames)


def load_reply(path):
    with wave.open(path) as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (RATE, 1, 2):
            raise ValueError(f"{path}: need a 16 kHz mono 16-bit WAV")
        return w.readframes(w.getnframes())


def make_server(port, save_dir=None, reply=None):
    fixed = load_reply(reply) if reply else None
    turns = [0]

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            if self.path != "/turn":
                self.send_error(404)
                return
            t0 = time.monotonic()
            body = read_body(self)
            turns[0] += 1
            if save_dir:
                name = time.strftime("turn-%Y%m%d-%H%M%S") + f"-{turns[0]}.wav"
                write_wav(os.path.join(save_dir, name), body)
            out = body if fixed is None else fixed
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            print(f"turn {turns[0]}: {len(body)} B in ({len(body) / 2 / RATE:.1f} s), "
                  f"{len(out)} B out, {time.monotonic() - t0:.1f} s", flush=True)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer(("0.0.0.0", port), Handler)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--save", metavar="DIR", help="write each turn's request audio as a WAV")
    p.add_argument("--reply", metavar="FILE.wav", help="reply with this 16 kHz mono WAV")
    a = p.parse_args()
    if a.save:
        os.makedirs(a.save, exist_ok=True)
    srv = make_server(a.port, a.save, a.reply)
    print(f"odysseus stub on :{a.port}", "(echo)" if not a.reply else f"(reply {a.reply})", flush=True)
    srv.serve_forever()
