import sys, wave, struct
t = open(sys.argv[1], errors="ignore").read()
block = t.split("START\n")[1].split("END")[0]  # first complete recording
s = [int(l, 16) for l in block.split("\n") if len(l) == 4]
s = [v - 65536 if v >= 32768 else v for v in s]
m = sum(s) // len(s)
s = [max(-32768, min(32767, v - m)) for v in s]  # remove DC offset, clamp
print(len(s), "samples =", len(s) / 16000, "s; DC", m, "min", min(s), "max", max(s))
with wave.open(sys.argv[2], "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
    w.writeframes(struct.pack(f"<{len(s)}h", *s))
