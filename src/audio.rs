//! Sample formats: INMP441 I2S frames in, the API's s16le mono, and stereo frames for the amp.

pub const RATE: u32 = 16_000;
/// Bytes per amp frame: two 32-bit slots (64 bit clocks per sample, the amp's usual ratio).
pub const FRAME: usize = 8;

/// Mic I2S frames (8 bytes: left then right 32-bit LE slot word) to s16le mono: the top 16 bits
/// of the left word. `frames.len()` must be a multiple of 8. Returns bytes written.
pub fn mic_frames_to_pcm(frames: &[u8], out: &mut [u8]) -> usize {
    debug_assert!(frames.len() % 8 == 0);
    for (f, o) in frames.chunks_exact(8).zip(out.chunks_exact_mut(2)) {
        o.copy_from_slice(&f[2..4]); // bytes 2..4 of the LE left word = its top 16 bits
    }
    frames.len() / 4
}

/// s16le mono to amp frames: the sample in the top 16 bits of both 32-bit LE slots. A trailing
/// odd byte is ignored. Returns bytes written.
pub fn pcm_to_stereo(pcm: &[u8], out: &mut [u8]) -> usize {
    for (s, o) in pcm.chunks_exact(2).zip(out.chunks_exact_mut(FRAME)) {
        o.copy_from_slice(&[0, 0, s[0], s[1], 0, 0, s[0], s[1]]);
    }
    pcm.len() / 2 * FRAME
}

/// Joins samples split across reads: holds a trailing odd byte for the next push.
#[derive(Default)]
pub struct Carry {
    held: Option<u8>,
}

impl Carry {
    /// Returns whole samples: the held byte (if any) then `input`, minus a new odd tail.
    /// `scratch` must be at least `input.len() + 1` bytes.
    pub fn push<'a>(&mut self, input: &[u8], scratch: &'a mut [u8]) -> &'a [u8] {
        let mut n = 0;
        if let Some(b) = self.held.take() {
            scratch[0] = b;
            n = 1;
        }
        scratch[n..n + input.len()].copy_from_slice(input);
        n += input.len();
        if n % 2 == 1 {
            n -= 1;
            self.held = Some(scratch[n]);
        }
        &scratch[..n]
    }
}

pub const CHIME_AMPLITUDE: i32 = 2830;
const CHIME_SAMPLES: usize = 150 * RATE as usize / 1000;
pub const CHIME_BYTES: usize = CHIME_SAMPLES * FRAME;

/// The "I heard you" chime: 150 ms of an 880 Hz triangle wave with 10 ms fades, as amp
/// frames. Integer math only. Returns bytes written.
pub fn chime(out: &mut [u8]) -> usize {
    const FADE: i32 = 10 * RATE as i32 / 1000;
    const STEP: u32 = (880u64 * (1 << 32) / RATE as u64) as u32; // phase per sample, 2^32 = one cycle
    let mut phase = 0u32;
    for (i, o) in out[..CHIME_BYTES].chunks_exact_mut(FRAME).enumerate() {
        // triangle in -2^15..2^15 from the phase's top 17 bits
        let p = (phase >> 15) as i32; // 0..2^17
        let tri = if p < 1 << 16 { p - (1 << 15) } else { (3 << 15) - p };
        let fade = (i as i32).min(CHIME_SAMPLES as i32 - 1 - i as i32).min(FADE);
        let v = (tri * CHIME_AMPLITUDE >> 15) * fade / FADE;
        let b = (v as i16).to_le_bytes();
        o.copy_from_slice(&[0, 0, b[0], b[1], 0, 0, b[0], b[1]]);
        phase = phase.wrapping_add(STEP);
    }
    CHIME_BYTES
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mic_takes_top_16_of_left() {
        let frames = [0x00, 0x50, 0x4f, 0xf8, 1, 0, 0, 0, 0x00, 0x00, 0x34, 0x12, 9, 9, 9, 9];
        let mut out = [0u8; 4];
        assert_eq!(mic_frames_to_pcm(&frames, &mut out), 4);
        assert_eq!(out, [0x4f, 0xf8, 0x34, 0x12]);
    }

    #[test]
    fn stereo_duplicates() {
        let mut out = [0u8; 16];
        assert_eq!(pcm_to_stereo(&[1, 2, 3, 4], &mut out), 16);
        assert_eq!(out, [0, 0, 1, 2, 0, 0, 1, 2, 0, 0, 3, 4, 0, 0, 3, 4]);
    }

    #[test]
    fn stereo_ignores_odd_tail() {
        let mut out = [0u8; 16];
        assert_eq!(pcm_to_stereo(&[1, 2, 3], &mut out), 8);
        assert_eq!(&out[..8], [0, 0, 1, 2, 0, 0, 1, 2]);
    }

    #[test]
    fn carry_joins_split_sample() {
        let mut c = Carry::default();
        let mut scratch = [0u8; 8];
        assert_eq!(c.push(&[1], &mut scratch), &[] as &[u8]);
        let mut scratch = [0u8; 8];
        assert_eq!(c.push(&[0, 2, 0], &mut scratch), &[1, 0, 2, 0]);
        let mut scratch = [0u8; 8];
        assert_eq!(c.push(&[3, 0, 4], &mut scratch), &[3, 0]);
        let mut scratch = [0u8; 8];
        assert_eq!(c.push(&[0], &mut scratch), &[4, 0]);
    }

    #[test]
    fn chime_length_and_fades() {
        let mut out = [0u8; CHIME_BYTES];
        assert_eq!(chime(&mut out), 150 * RATE as usize / 1000 * FRAME);
        assert!(out.chunks_exact(4).all(|w| w[..2] == [0, 0]), "low halves of the slots");
        let s: Vec<i16> = out.chunks_exact(4).map(|c| i16::from_le_bytes([c[2], c[3]])).collect();
        assert_eq!(&s[..2], [0, 0]);
        assert_eq!(&s[s.len() - 2..], [0, 0]);
        assert!(s.chunks_exact(2).all(|lr| lr[0] == lr[1]), "stereo slots differ");
        let peak = s.iter().map(|v| v.unsigned_abs()).max().unwrap();
        assert!(peak > CHIME_AMPLITUDE as u16 / 2 && peak <= CHIME_AMPLITUDE as u16, "peak {peak}");
    }
}
