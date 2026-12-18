# nabu Rev 1 Enclosure — Braun / Nothing Studio (Bambu AMS Multi-Color)

Parametric 3D-printable enclosure for `nabu` (`184 × 62 × 55 mm`), leaning **12° backward** toward
your eyes on an integrated flat desk foot. Minimal Braun/Nothing multi-color front (Normal White +
Matte Black + Red mic ring + clickable Red `BOOT`/talk button + `RESET` pinhole + 4 built-in
translucent LED windows) with the 3 W speaker behind a flush centered rear grille.

Designed for a **Bambu P2S + AMS** with **zero supports**, **zero glue**, and only **4 color-swap
layers** (`0.8 mm` flush face-down inlay).

---

## Step 1: Fast Fit-Test Prints (~5–10 min each)

1. **`test_pcb_fit.stl`** — Left & right Perma-Proto M3 standoffs + top/bottom center edge cradles.
2. **`test_speaker_fit.stl`** — Flush rear speaker grille, oval acoustic sealing rim, and 4 M3 bosses.
3. **`test_controls_leds.stl`** — Left `RESET`/`BOOT` patch + captive `BOOT` plunger + right roomy
   baffled LED light-box with built-in `0.60 mm` (3-layer) diffuser skin.

---

## Step 2: Final AMS Enclosure Parts

### Multi-color Front Bezel (load as ONE multi-part object in Bambu Studio!)
Select all 3 files together, drag them onto the build plate, click **"Yes — load as a single object
with multiple parts"**, and assign each body to its AMS slot (already flipped face-down; only 4
color-swap layers, **zero separate LED diffuser pieces**):

| File | AMS Filament | What it is |
|---|---|---|
| `nabu_front_white.stl` | **Normal White PLA** | Main front bezel, 7 vertical fluted ribs, mic chimney, roomy baffled LED light-box + built-in `0.6 mm` (3-layer) translucent LED windows, USB-C slot |
| `nabu_front_black.stl` | **Matte Black PLA** | `0.8 mm` flush inlays: midline stripe, left `RESET`/`BOOT` pill, `nabu` wordmark, 4-LED pill frame |
| `nabu_front_red.stl` | **Red PLA** | `0.8 mm` flush inlay: bold circular mic ring |

### Separate Single-Color Parts
| File | AMS Filament | What it is |
|---|---|---|
| `nabu_back.stl` | **Matte Black PLA** | Rear shell + 12° backward-tilt foot + flush rear speaker grille & bosses + PCB standoffs + 3 internal cable zip-tie anchors (prints flat back-down) |
| `nabu_boot_button.stl` | **Red PLA** | Captive clickable `BOOT`/talk button plunger (prints flange-down, zero supports) |

## Bambu Studio Print Settings (P2S)

- **Layer height:** `0.20 mm` (`0.80 mm` front inlay = 4 layers; `0.60 mm` built-in LED windows = 3 layers)
- **Walls:** `3` loops (**Arachne** wall generator for crisp `nabu` text)
- **Infill:** `15%` gyroid
- **Supports:** **None**

## Assembly (all M3 self-tapping into Ø 2.75 mm pilot holes, zero glue!)

1. **Mount Speaker in `nabu_back`:** seat the speaker onto the 4 bosses & oval sealing rim inside
   the back wall, tighten **`4 × M3×6`** (or `M3×8`) screws, and zip-tie any extra speaker cable
   slack to the internal side anchors (`2` on the right/amp side, `1` on the left).
2. **Mount Perma-Proto in `nabu_back`:** unplug the ESP32-S3 Feather from its female headers, seat
   the Perma-Proto onto the 2 tall outer standoffs + 2 center edge cradles (`5.2 mm` clear in front
   of the speaker), tighten **`2 × M3×6`** (or `M3×8`) screws, then plug the Feather back in.
3. **Drop `BOOT` Button into `nabu_front`:** lay `nabu_front` face-down on the desk and drop the
   Red `nabu_boot_button` plunger into the `BOOT` bore from the inside (its flange keeps it captive).
4. **Close Case:** lower `nabu_back` (with speaker + board mounted) straight down onto face-down
   `nabu_front`, align the seam, and tighten **`4 × M3×10`** (or `M3×12`) screws into the 4 recessed
   rear corners.
