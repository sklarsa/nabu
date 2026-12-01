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

/// Audio kept from just before speech starts, sent at the head of a wake-word turn.
pub const PRE_ROLL: usize = 300 * RATE as usize / 1000 * 2;

/// Ring of the newest `N` bytes of s16le audio.
pub struct PreRoll<const N: usize> {
    buf: [u8; N],
    len: usize,
    at: usize,
}

impl<const N: usize> Default for PreRoll<N> {
    fn default() -> Self {
        Self::new()
    }
}

impl<const N: usize> PreRoll<N> {
    pub const fn new() -> Self {
        PreRoll { buf: [0; N], len: 0, at: 0 }
    }

    pub fn push(&mut self, data: &[u8]) {
        for &b in data {
            self.buf[self.at] = b;
            self.at = (self.at + 1) % N;
            self.len = (self.len + 1).min(N);
        }
    }

    /// Hands over the kept audio, oldest first (in up to two pieces), and empties the ring.
    pub fn take(&mut self, mut f: impl FnMut(&[u8])) {
        let start = (self.at + N - self.len) % N;
        if start + self.len <= N {
            f(&self.buf[start..start + self.len]);
        } else {
            f(&self.buf[start..]);
            f(&self.buf[..self.at]);
        }
        self.clear();
    }

    pub fn clear(&mut self) {
        self.len = 0;
        self.at = 0;
    }
}

pub const CHIME_AMPLITUDE: i32 = 8000;
const CHIME_SAMPLES: usize = 150 * RATE as usize / 1000;
pub const CHIME_BYTES: usize = CHIME_SAMPLES * 4;

/// The "I heard you" chime: 150 ms of an 880 Hz triangle wave with 10 ms fades, as stereo
/// s16le for the amp. Integer math only. Returns bytes written.
pub fn chime(out: &mut [u8]) -> usize {
    const FADE: i32 = 10 * RATE as i32 / 1000;
    const STEP: u32 = (880u64 * (1 << 32) / RATE as u64) as u32; // phase per sample, 2^32 = one cycle
    let mut phase = 0u32;
    for (i, o) in out[..CHIME_BYTES].chunks_exact_mut(4).enumerate() {
        // triangle in -2^15..2^15 from the phase's top 17 bits
        let p = (phase >> 15) as i32; // 0..2^17
        let tri = if p < 1 << 16 { p - (1 << 15) } else { (3 << 15) - p };
        let fade = (i as i32).min(CHIME_SAMPLES as i32 - 1 - i as i32).min(FADE);
        let v = (tri * CHIME_AMPLITUDE >> 15) * fade / FADE;
        let b = (v as i16).to_le_bytes();
        o.copy_from_slice(&[b[0], b[1], b[0], b[1]]);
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

    fn take_all<const N: usize>(p: &mut PreRoll<N>) -> Vec<u8> {
        let mut v = Vec::new();
        p.take(|s| v.extend_from_slice(s));
        v
    }

    #[test]
    fn preroll_keeps_newest() {
        let mut p = PreRoll::<4>::new();
        p.push(&[1, 2]);
        p.push(&[3, 4, 5, 6]);
        assert_eq!(take_all(&mut p), [3, 4, 5, 6]);
    }

    #[test]
    fn preroll_wraps_in_order() {
        let mut p = PreRoll::<4>::new();
        p.push(&[1, 2, 3]);
        p.push(&[4, 5]);
        assert_eq!(take_all(&mut p), [2, 3, 4, 5]);
    }

    #[test]
    fn preroll_take_empties() {
        let mut p = PreRoll::<4>::new();
        p.push(&[1, 2]);
        assert_eq!(take_all(&mut p), [1, 2]);
        assert_eq!(take_all(&mut p), [] as [u8; 0]);
        p.push(&[7, 8]);
        p.clear();
        assert_eq!(take_all(&mut p), [] as [u8; 0]);
    }

    #[test]
    fn preroll_is_300_ms() {
        assert_eq!(PRE_ROLL, 300 * RATE as usize / 1000 * 2);
    }

    #[test]
    fn chime_length_and_fades() {
        let mut out = [0u8; CHIME_BYTES];
        assert_eq!(chime(&mut out), 150 * RATE as usize / 1000 * 4);
        let s: Vec<i16> = out.chunks_exact(2).map(|c| i16::from_le_bytes([c[0], c[1]])).collect();
        assert_eq!(&s[..2], [0, 0]);
        assert_eq!(&s[s.len() - 2..], [0, 0]);
        assert!(s.chunks_exact(2).all(|lr| lr[0] == lr[1]), "stereo slots differ");
        let peak = s.iter().map(|v| v.unsigned_abs()).max().unwrap();
        assert!(peak > CHIME_AMPLITUDE as u16 / 2 && peak <= CHIME_AMPLITUDE as u16, "peak {peak}");
    }
}
