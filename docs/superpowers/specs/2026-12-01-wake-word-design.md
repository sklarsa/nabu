# odysseus, project 2: the "Odysseus" wake word

## Intent

Replace "hold BOOT to talk" with saying **"Odysseus"**, keeping the project's two motives:
**privacy** (no audio leaves the device until the word is heard; everything runs and trains
locally) and **learning** (own the on-device runtime end to end). The user wants their own word,
so we train a model; the network design and training recipe are taken from microWakeWord
(proven, Apache-2.0) rather than invented. Accuracy is weighted to the user's own voice.

Builds on project 1 (push-to-talk, `docs/superpowers/specs/2026-12-01-push-to-talk-design.md`):
same board, same `POST /turn` API, same state machine and LEDs.

## Goals

- Say "Odysseus", then a request; the device sends the request (not the word) to the server and
  plays the reply. No button needed.
- The device decides when you have finished speaking.
- A custom model trained on the user's machine from synthetic voices plus the user's own clips.
- Inference in no_std Rust: a port of microWakeWord's audio frontend and of the int8 ops its
  models use, verified **bit-exact** on the host against reference implementations.
- Measured accuracy before the model is trusted (targets below).
- BOOT push-to-talk keeps working.

## Non-goals

- Inventing a network architecture or training recipe.
- Other wake words, several models at once, or per-person voice ID.
- Speeding up inference with ESP32-S3 SIMD assembly, unless the timing gate below fails.
- Barge-in (saying the word while a reply plays), cancel-by-button.
- Running training in the cloud.

## Anti-goals

- Audio leaving the device before the word is detected, or the word itself being sent.
- A false wake-up sending a full turn of room audio: a wake with no speech after it sends nothing.
- Recording LED off while audio may be sent (unchanged from project 1).
- A model that misses or false-triggers so often it is unusable (see targets).

## Constraints and facts (from microWakeWord's source; see "References")

- **Frontend** (TFLite-Micro microfrontend): 30 ms window, 10 ms step, 512-point fixed-point
  kissfft (`FIXED_POINT=16`), 40 mel channels 125–7500 Hz, noise reduction (smoothing bits 10,
  even 0.025, odd 0.06, min signal 0.05), PCAN (strength 0.95, offset 80, gain bits 21), log
  scale (shift 6). Output: 40 × uint16 per 10 ms. Training multiplies by 0.0390625.
- **Model** (MixedNet, streaming): input int8 `[1,3,40]` (3 frames per inference, every 30 ms),
  input scale 26/255 and zero point −128; output uint8 probability (scale 1/256). Internal
  streaming state in resource variables (6 buffers, all zero at start). Per-channel int8 weights,
  activations fused. Ops: CALL_ONCE, VAR_HANDLE, READ_VARIABLE, ASSIGN_VARIABLE, RESHAPE,
  CONCATENATION, STRIDED_SLICE, CONV_2D, DEPTHWISE_CONV_2D, SPLIT_V, FULLY_CONNECTED, LOGISTIC,
  QUANTIZE. ~55 KB of model, ~25 KB working memory.
- **Detection** (behaviour reimplemented, not copied — ESPHome's C++ is GPLv3): average of the
  last 5 probabilities > cutoff; after a detection, ignore ~1 s.
- **Licensing:** code, frontend, recipe and pretrained models are Apache-2.0; the negative
  training datasets are **CC-BY-NC-4.0**, so the trained "Odysseus" model is for **personal,
  non-commercial use**. The trained model is **not committed** (git-ignored; it is tuned to
  the user's voice and the licence stays out of the repo). Only the public, Apache-2.0 VAD
  model is committed.
- **Training machine:** the user's desktop (Ryzen 9 9900X, 24 threads, 60 GB RAM, 91 GB free,
  2× Radeon AI PRO R9700). CPU training is the baseline; ROCm is an optional speed-up, not
  required.

## Approaches considered

| | Approach | Trade-off | Verdict |
|---|---|---|---|
| A | microWakeWord training; frontend + ops ported to Rust, verified bit-exact against references | Pure Rust, host-tested, most learning; most code, the frontend must match exactly | **Chosen** |
| B | Link TFLite Micro (C++) via FFI | Proven, optimised kernels; fragile no_std C++ build, little learning | Rejected |
| C | Own simpler model in PyTorch, weights exported to Rust | No format to match; loses the proven recipe that gets false wakes down | Rejected |

## Design

### 1. Training (`training/`)

- A Docker image pinning microWakeWord (current HEAD of OHF-Voice/micro-wake-word, Python 3.10,
  TensorFlow ≥ 2.18 CPU), piper-sample-generator, and the `tflite-micro` Python interpreter.
  `just train-image` builds it. Datasets and generated clips live in `training/data/`
  (git-ignored, ~15 GB).
- Scripted steps (`just train-*`), equivalent to the upstream notebook:
  1. Generate ~10 000 synthetic "Odysseus" positives with piper (`en_US-libritts_r-medium`),
     using phonetic spellings to steer pronunciation (e.g. "oh dissy us", "uh disseus" — the
     builder tries spellings and listens).
  2. Augment (upstream settings: room impulse responses, background noise, EQ, pitch, gain).
  3. Download upstream negative feature sets (speech, no-speech, dinner-party, their
     backgrounds, ~10 GB). **Use the 10 ms feature-step versions**; if only 20 ms ones exist,
     regenerate negatives from the raw audio sets at 10 ms.
  4. **First pass is synthetic-only.** The user's word clips (below) are the test set. If recall
     on them misses the target, the first retrain adds 80 % of them as an extra positive set
     with a higher sampling weight (20 % held out).
  5. Train MixedNet with the upstream notebook's settings (kernels `[5],[7,11],[9,15],[23]`,
     64 filters, first conv 32/5/3, 10 000 steps, negative class weight 20), picking the
     checkpoint that minimises ambient false accepts per hour, then maximises recall.
  6. Export: quantised `.tflite` + a manifest (cutoff, window 5, step 10 ms) in
     `models/odysseus/` (git-ignored; the firmware build reads it from there).
- **Accuracy gate** before flashing, on held-out data: **≤ 0.5 false accepts per hour** on the
  public ambient sets, **≥ 90 % recall** on the user's clips (held-out ones once they are in
  training), **≥ 80 %** on held-out synthetic clips. The cutoff is chosen from the sweep to meet
  these; if it can't, retrain (more user clips, more steps). **At most two retrains**, then stop
  and show the user the measured rates; the user decides whether to ship at those rates
  (recorded in the README) or keep working. Home ambient recording is deferred: added only if
  false wakes show up in use. Optimise for iteration speed: one command retrains, exports and
  rebuilds.

### 2. Collecting the user's audio (all through the board's own mic)

- **Word clips:** stub server `--save DIR --silent` (new flag: reply empty, so nothing plays);
  hold BOOT, say "Odysseus", release. Target ~50 clips (~5 min), varied tone/speed, 0.5–4 m, several
  rooms, some with TV/music.
- `training/` has a script that trims silence from the word clips into the set testing and
  training expect. The clips stay in `training/data/` (git-ignored).

### 3. On-device runtime (`src/wake/`, host-tested in `src/lib.rs`)

- `frontend.rs` — port of the microfrontend from its C source (pymicro-features /
  esp-micro-speech-features): windowing, fixed-point real FFT (same radix order and rounding as
  kissfft), filterbank + integer sqrt, noise reduction, PCAN, log scale. Tables computed on the
  host by a script and embedded as constants (no libm differences). Stateful; `push(&[i16])`
  yields 40-channel uint16 frames.
- Feature → int8: `round(u16 × 0.0390625 / input_scale) + input_zero_point`, clamped, with
  each model's **own** exported input scale and zero point (wake word: 26/255, −128; the VAD
  model: 0.10217524), matching that model's input quantisation exactly. (ESPHome's `(u·256+333)/666` and the Python reference's
  truncating cast both differ by up to 1 LSB; the reference vectors use this same formula.)
- `model.rs` — a small interpreter for the 13 ops over an **op list exported from the
  `.tflite`** by a host script into generated Rust (a few hundred lines: ops, tensor shapes, per-channel
  quant params) plus a binary weights file (~55 KB) loaded with `include_bytes!`. For the
  user's model both are written next to it in `models/odysseus/` (git-ignored); for the VAD
  model they are committed. The exporter is a Python script run inside
  the training image, using only the `tflite` flatbuffer-parsing package plus the standard
  library. It walks the main and init (CALL_ONCE) subgraphs in execution order, emits each op's
  options, tensors and constant buffers, and precomputes per-channel requantisation multipliers
  and shifts with TFLM's `QuantizeMultiplier` algorithm. The same script exports the VAD model.
  Requantisation follows TFLM's reference
  kernels (gemmlowp `SaturatingRoundingDoublingHighMul` + `RoundingDivideByPOT`), LOGISTIC as
  TFLM's int8 reference does it. Streaming state lives in the interpreter, zeroed at start.
  Retraining = re-running the exporter; no hand-written per-model code.
- `detect.rs` — sliding average of 5, cutoff from the manifest, ~1 s refractory, and a warm-up
  block of ~1 s after start.
- **Bit-exact verification:** host tests feed synthetic (piper) audio through the Rust frontend and
  compare every frame with pymicro-features' output; feed the same int8 features through the
  Rust interpreter and compare every output with the `tflite-micro` Python interpreter (not
  desktop TFLite, whose kernels differ). Golden vectors are generated by a script into
  `tests/data/` (small, committed) from synthetic audio and the public VAD model only — never the
  user's voice. Interpreter tests against the user's model run only when it exists locally.
- **Timing gate:** frontend + one inference must take **< 15 ms per 30 ms** of audio on the
  ESP32-S3 at 240 MHz (measured and logged). If it fails, optimise hot loops (or add SIMD) as a
  follow-up before going further.

### 4. Turn flow with the word

New state `Waiting` between Ready and Recording (state machine in `src/state.rs`, host-tested):

1. **Ready** (listening): every mic sample also goes to the frontend; the model runs every
   30 ms. Nothing is kept beyond the frontend's state.
2. **Word detected → chime → Waiting**: Recording LED on; the speaker plays a short
   (~150 ms) tone generated on the device. Mic audio captured while the chime plays is
   discarded (the speech detector never hears it). The user is expected to pause until the
   chime; there is no pre-word or during-chime audio, so the word itself can never be sent.
   After the chime the device buffers audio locally (in PSRAM) and watches for speech.
   Nothing is sent yet.
3. **Speech starts → Recording**: connect and stream from ~300 ms before speech start (never
   earlier than the chime's end), then live. **No speech within 5 s of the chime → back to
   Ready, nothing sent.**
4. **End of speech**: ~1 s without speech after speech ends `Released`-equivalent
   (`SpeechEnded`); the 30 s cap still applies.
5. Processing / Playing / Ready as in project 1. The detector is muted while a reply plays (no
   barge-in) and its window reset afterwards, so the speaker can't wake it.

**Speech detection:** microWakeWord's pretrained **VAD model** (Apache-2.0, ~34 KB, same ops)
run on the same runtime and the same features — no second detector to write. Speech = VAD
probability above its manifest cutoff; thresholds for start/end are tunable constants. If it
performs badly on this mic, stop and choose another proper VAD model with the user (e.g. Silero
VAD, which would need extra ops). No loudness-based detector.

BOOT push-to-talk keeps working from Ready exactly as in project 1 (no chime).

LEDs: Waiting lights Recording (audio may be sent soon); otherwise as project 1.

## Left to the builder

- Docker base image details, how datasets are cached, the exact piper spellings.
- Task split on the device (frontend/model in `mic_task` or their own task), buffer sizes.
- The op-list export format, as long as it is generated, committed, and host-tested.
- Start/end-of-speech thresholds and pre-roll length within the stated ranges.
- Whether ROCm is used for training.

## References

- microWakeWord: github.com/OHF-Voice/micro-wake-word (mirror kahrendt/microWakeWord), notebook
  `basic_training_notebook.ipynb`, `microwakeword/audio/audio_utils.py`, `mixednet.py`,
  `train.py`, `test.py`.
- Frontend C: github.com/rhasspy/pymicro-features, esphome-libs/esp-micro-speech-features.
- Models + VAD: github.com/esphome/micro-wake-word-models.
- Negative datasets: huggingface.co/datasets/kahrendt/microwakeword (CC-BY-NC-4.0).
