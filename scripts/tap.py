"""Receives the board's played samples (ODYSSEUS_TAP builds) and saves one WAV per reply:
a pause of over 0.5 s starts a new file.  python3 scripts/tap.py [port] [dir]"""
import socket, sys, time, wave
from pathlib import Path

port = int(sys.argv[1]) if len(sys.argv) > 1 else 9999
out = Path(sys.argv[2] if len(sys.argv) > 2 else "tap"); out.mkdir(parents=True, exist_ok=True)
srv = socket.create_server(("0.0.0.0", port))
print(f"tap: listening on :{port}, saving to {out}/", flush=True)
while True:
    conn, peer = srv.accept()
    print(f"tap: board connected from {peer[0]}", flush=True)
    conn.settimeout(0.5)
    w, odd = None, b""
    while True:
        try:
            data = conn.recv(8192)
        except TimeoutError:
            if w:
                w.close(); print(f"tap: saved {name}", flush=True); w = None
            continue
        except OSError:
            data = b""
        if not data:
            break
        if not w:
            name = out / time.strftime("reply-%H%M%S.wav")
            w = wave.open(str(name), "wb"); w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        data = odd + data
        cut = len(data) // 2 * 2
        w.writeframes(data[:cut]); odd = data[cut:]
    if w:
        w.close(); print(f"tap: saved {name}", flush=True)
    print("tap: board disconnected", flush=True)
