//! Sample formats: INMP441 I2S frames in, the API's s16le mono, and stereo frames for the amp.

pub const RATE: u32 = 16_000;
pub const MAX_TURN_SAMPLES: u32 = 30 * RATE;

/// Mic I2S frames (8 bytes: left then right 32-bit LE slot word) to s16le mono: the top 16 bits
/// of the left word. `frames.len()` must be a multiple of 8. Returns bytes written.
pub fn mic_frames_to_pcm(frames: &[u8], out: &mut [u8]) -> usize {
    debug_assert!(frames.len() % 8 == 0);
    for (f, o) in frames.chunks_exact(8).zip(out.chunks_exact_mut(2)) {
        o.copy_from_slice(&f[2..4]); // bytes 2..4 of the LE left word = its top 16 bits
    }
    frames.len() / 4
}

/// s16le mono to s16le stereo (the sample in both slots). A trailing odd byte is ignored.
/// Returns bytes written.
pub fn pcm_to_stereo(pcm: &[u8], out: &mut [u8]) -> usize {
    for (s, o) in pcm.chunks_exact(2).zip(out.chunks_exact_mut(4)) {
        o[..2].copy_from_slice(s);
        o[2..].copy_from_slice(s);
    }
    pcm.len() / 2 * 4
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
        let mut out = [0u8; 8];
        assert_eq!(pcm_to_stereo(&[1, 2, 3, 4], &mut out), 8);
        assert_eq!(out, [1, 2, 1, 2, 3, 4, 3, 4]);
    }

    #[test]
    fn stereo_ignores_odd_tail() {
        let mut out = [0u8; 8];
        assert_eq!(pcm_to_stereo(&[1, 2, 3], &mut out), 4);
        assert_eq!(&out[..4], [1, 2, 1, 2]);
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
    fn max_turn_is_30s() {
        assert_eq!(MAX_TURN_SAMPLES, 480_000);
    }
}
