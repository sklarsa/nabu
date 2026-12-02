"""Scores self-test mic recordings against the clip: good = the speaker played it cleanly.
  python3 scripts/score.py tap/<run>/mic [tap/clip.raw]"""
import glob, sys, wave
import numpy as np

def load(f):
    w = wave.open(f); return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float64)

def env(s):  # 20 ms energy envelope, 10 ms hop
    return np.sqrt(np.convolve(s ** 2, np.ones(320) / 320, "valid")[::160])

clip = np.frombuffer(open(sys.argv[2] if len(sys.argv) > 2 else "tap/clip.raw", "rb").read(), "<i2").astype(np.float64)
ec = env(clip)
good = 0
files = sorted(glob.glob(f"{sys.argv[1]}/*.wav"))
for i, f in enumerate(files, 1):
    x = load(f); x -= x.mean()
    X = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2; fr = np.fft.rfftfreq(len(x), 1 / 16000)
    hf = X[fr >= 3000].sum() / X.sum()
    ex = env(x); n = min(len(ex), len(ec)) - 40
    corr = max(np.corrcoef(ex[l:l + n], ec[:n])[0, 1] for l in range(40))
    ok = corr >= 0.65 and hf < 0.08
    good += ok
    print(f"r{i:2d} rms {np.sqrt((x ** 2).mean()):5.0f} hf {hf:.3f} corr {corr:.2f} {'good' if ok else 'BAD'}")
print(f"{good}/{len(files)} good")
