//! Port of TensorFlow Lite Micro's audio frontend ("microfrontend", Apache-2.0) and the int16
//! kissfft it uses (BSD-3, Mark Borgerding), for the settings microWakeWord trains with. Every
//! table comes from the C code's own init (`frontend_tables.rs`); the arithmetic here mirrors the
//! C integer widths, shifts and wrap-arounds so the output is bit-exact (host test below).

use super::frontend_tables::*;

pub const CHANNELS: usize = NUM_CHANNELS;

#[derive(Clone, Copy, Default)]
struct Cpx {
    r: i16,
    i: i16,
}

pub struct Frontend {
    input: [i16; WINDOW_SIZE],
    used: usize,
    estimate: [u32; CHANNELS],
}

impl Default for Frontend {
    fn default() -> Self {
        Self::new()
    }
}

impl Frontend {
    pub const fn new() -> Self {
        Frontend { input: [0; WINDOW_SIZE], used: 0, estimate: [0; CHANNELS] }
    }

    pub fn reset(&mut self) {
        *self = Self::new();
    }

    /// Takes one sample; every WINDOW_STEP samples (once a whole window is in) yields a frame.
    pub fn push(&mut self, sample: i16) -> Option<[u16; CHANNELS]> {
        self.input[self.used] = sample;
        self.used += 1;
        if self.used < WINDOW_SIZE {
            return None;
        }
        let frame = self.frame();
        self.input.copy_within(WINDOW_STEP.., 0);
        self.used -= WINDOW_STEP;
        Some(frame)
    }

    fn frame(&mut self) -> [u16; CHANNELS] {
        // window
        let mut windowed = [0i16; WINDOW_SIZE];
        let mut max_abs = 0i16;
        for (i, w) in windowed.iter_mut().enumerate() {
            *w = ((self.input[i] as i32 * WINDOW[i] as i32) >> 12) as i16;
            let a = if *w < 0 { w.wrapping_neg() } else { *w };
            max_abs = max_abs.max(a);
        }
        let shift = 15 - msb32(max_abs as u32);

        // FFT
        let mut time = [0i16; FFT_SIZE];
        for (t, w) in time.iter_mut().zip(windowed) {
            *t = ((w as u16 as u32) << shift) as u16 as i16;
        }
        let spectrum = fftr(&time);

        // energy (written over the FFT output in C: bins outside start..end keep its raw bits)
        let mut energy = [0i32; NCFFT + 1];
        for (e, c) in energy.iter_mut().zip(spectrum.iter()) {
            *e = (c.r as u16 as u32 | (c.i as u16 as u32) << 16) as i32;
        }
        for i in START_INDEX..END_INDEX {
            let (r, im) = (spectrum[i].r as i32, spectrum[i].i as i32);
            energy[i] = r.wrapping_mul(r).wrapping_add(im.wrapping_mul(im));
        }

        // filterbank accumulate
        let mut work = [0u64; CHANNELS + 1];
        let (mut weight_acc, mut unweight_acc) = (0u64, 0u64);
        for (ch, out) in work.iter_mut().enumerate() {
            let freq = CHANNEL_FREQUENCY_STARTS[ch] as usize;
            let ws = CHANNEL_WEIGHT_STARTS[ch] as usize;
            for j in 0..CHANNEL_WIDTHS[ch] as usize {
                let mag = energy[freq + j] as i64 as u64;
                weight_acc = weight_acc.wrapping_add((WEIGHTS[ws + j] as i64 as u64).wrapping_mul(mag));
                unweight_acc = unweight_acc.wrapping_add((UNWEIGHTS[ws + j] as i64 as u64).wrapping_mul(mag));
            }
            *out = weight_acc;
            weight_acc = unweight_acc;
            unweight_acc = 0;
        }

        let mut signal = [0u32; CHANNELS];
        for (s, w) in signal.iter_mut().zip(&work[1..]) {
            *s = sqrt64(*w) >> shift;
        }

        // noise reduction
        for (i, s) in signal.iter_mut().enumerate() {
            let smoothing = if i & 1 == 0 { EVEN_SMOOTHING } else { ODD_SMOOTHING };
            let one_minus = (1u32 << 14) - smoothing;
            let up = *s << SMOOTHING_BITS;
            let mut est = ((up as u64 * smoothing as u64 + self.estimate[i] as u64 * one_minus as u64) >> 14) as u32;
            self.estimate[i] = est;
            if est > up {
                est = up;
            }
            let floor = ((*s as u64 * MIN_SIGNAL_REMAINING as u64) >> 14) as u32;
            let sub = (up - est) >> SMOOTHING_BITS;
            *s = sub.max(floor);
        }

        // PCAN gain control (its noise estimate is the noise reduction's)
        for (s, est) in signal.iter_mut().zip(self.estimate) {
            let gain = wide_dynamic(est) as i32 as u32;
            let snr = ((*s as u64 * gain as u64) >> SNR_SHIFT) as u32;
            *s = pcan_shrink(snr);
        }

        // log scale
        let correction = msb32(FFT_SIZE as u32) - 1 - 6;
        let mut out = [0u16; CHANNELS];
        for (o, s) in out.iter_mut().zip(signal) {
            let v = s << correction;
            let v = if v > 1 { log(v) } else { 0 };
            *o = v.min(0xFFFF) as u16;
        }
        out
    }
}

/// Feature -> a model's int8 input (the formula golden.py uses too). Inputs are >= 0, so
/// `+ 0.5` then truncation rounds half up exactly in this range.
pub fn to_int8(f: u16, scale: f32, zero_point: i32) -> i8 {
    let v = f as f32 * 0.0390625 / scale;
    ((v + 0.5) as i32 + zero_point).clamp(-128, 127) as i8
}

fn msb32(n: u32) -> u32 {
    32 - n.leading_zeros()
}

fn sround(x: i32) -> i16 {
    (x.wrapping_add(1 << 14) >> 15) as i16
}

fn fixdiv(c: Cpx, k: i32) -> Cpx {
    let d = 32767 / k;
    Cpx { r: sround(c.r as i32 * d), i: sround(c.i as i32 * d) }
}

fn cmul(a: Cpx, b: Cpx) -> Cpx {
    let (ar, ai, br, bi) = (a.r as i32, a.i as i32, b.r as i32, b.i as i32);
    Cpx {
        r: sround((ar * br).wrapping_sub(ai * bi)),
        i: sround((ar * bi).wrapping_add(ai * br)),
    }
}

fn add(a: Cpx, b: Cpx) -> Cpx {
    Cpx { r: a.r.wrapping_add(b.r), i: a.i.wrapping_add(b.i) }
}

fn sub(a: Cpx, b: Cpx) -> Cpx {
    Cpx { r: a.r.wrapping_sub(b.r), i: a.i.wrapping_sub(b.i) }
}

fn tw(t: (i16, i16)) -> Cpx {
    Cpx { r: t.0, i: t.1 }
}

/// kiss_fftr: real FFT of FFT_SIZE samples via a complex FFT of NCFFT packed pairs.
fn fftr(time: &[i16; FFT_SIZE]) -> [Cpx; NCFFT + 1] {
    let mut packed = [Cpx::default(); NCFFT];
    for (k, p) in packed.iter_mut().enumerate() {
        *p = Cpx { r: time[2 * k], i: time[2 * k + 1] };
    }
    let mut tmp = [Cpx::default(); NCFFT];
    kf_work(&mut tmp, &packed, 0, 1, &FACTORS);

    let mut freq = [Cpx::default(); NCFFT + 1];
    let tdc = fixdiv(tmp[0], 2);
    freq[0] = Cpx { r: tdc.r.wrapping_add(tdc.i), i: 0 };
    freq[NCFFT] = Cpx { r: tdc.r.wrapping_sub(tdc.i), i: 0 };
    for k in 1..=NCFFT / 2 {
        let fpk = fixdiv(tmp[k], 2);
        let fpnk = fixdiv(Cpx { r: tmp[NCFFT - k].r, i: tmp[NCFFT - k].i.wrapping_neg() }, 2);
        let f1k = add(fpk, fpnk);
        let f2k = sub(fpk, fpnk);
        let t = cmul(f2k, tw(SUPER_TWIDDLES[k - 1]));
        let half = |x: i32| (x >> 1) as i16;
        freq[k] = Cpx { r: half(f1k.r as i32 + t.r as i32), i: half(f1k.i as i32 + t.i as i32) };
        freq[NCFFT - k] = Cpx { r: half(f1k.r as i32 - t.r as i32), i: half(t.i as i32 - f1k.i as i32) };
    }
    freq
}

/// kissfft's recursive decimation; NCFFT is a power of 4, so every stage is radix 4.
fn kf_work(out: &mut [Cpx], f: &[Cpx], at: usize, fstride: usize, factors: &[usize]) {
    let (p, m) = (factors[0], factors[1]);
    debug_assert_eq!(p, 4);
    if m == 1 {
        for (k, o) in out[..p].iter_mut().enumerate() {
            *o = f[at + k * fstride];
        }
    } else {
        for k in 0..p {
            kf_work(&mut out[k * m..(k + 1) * m], f, at + k * fstride, fstride * p, &factors[2..]);
        }
    }
    bfly4(out, fstride, m);
}

fn bfly4(out: &mut [Cpx], fstride: usize, m: usize) {
    for k in 0..m {
        let (a, b, c, d) = (k, k + m, k + 2 * m, k + 3 * m);
        let f0 = fixdiv(out[a], 4);
        let f1 = fixdiv(out[b], 4);
        let f2 = fixdiv(out[c], 4);
        let f3 = fixdiv(out[d], 4);
        let s0 = cmul(f1, tw(TWIDDLES[k * fstride]));
        let s1 = cmul(f2, tw(TWIDDLES[2 * k * fstride]));
        let s2 = cmul(f3, tw(TWIDDLES[3 * k * fstride]));
        let s5 = sub(f0, s1);
        let f0 = add(f0, s1);
        let s3 = add(s0, s2);
        let s4 = sub(s0, s2);
        out[c] = sub(f0, s3);
        out[a] = add(f0, s3);
        out[b] = Cpx { r: s5.r.wrapping_add(s4.i), i: s5.i.wrapping_sub(s4.r) };
        out[d] = Cpx { r: s5.r.wrapping_sub(s4.i), i: s5.i.wrapping_add(s4.r) };
    }
}

fn sqrt32(mut num: u32) -> u16 {
    if num == 0 {
        return 0;
    }
    let mut res = 0u32;
    let max_bit = (32 - msb32(num)) | 1;
    let mut bit = 1u32 << (31 - max_bit);
    for _ in 0..(31 - max_bit) / 2 + 1 {
        if num >= res + bit {
            num -= res + bit;
            res = (res >> 1) + bit;
        } else {
            res >>= 1;
        }
        bit >>= 2;
    }
    if num > res && res != 0xFFFF {
        res += 1;
    }
    res as u16
}

fn sqrt64(mut num: u64) -> u32 {
    if num >> 32 == 0 {
        return sqrt32(num as u32) as u32;
    }
    let mut res = 0u64;
    let max_bit = (64 - (64 - num.leading_zeros())) | 1;
    let mut bit = 1u64 << (63 - max_bit);
    for _ in 0..(63 - max_bit) / 2 + 1 {
        if num >= res + bit {
            num -= res + bit;
            res = (res >> 1) + bit;
        } else {
            res >>= 1;
        }
        bit >>= 2;
    }
    if num > res && res != 0xFFFF_FFFF {
        res += 1;
    }
    res as u32
}

fn wide_dynamic(x: u32) -> i16 {
    if x <= 2 {
        return GAIN_LUT[x as usize];
    }
    let interval = msb32(x) as i32;
    let lut = &GAIN_LUT[(4 * interval - 6) as usize..];
    let scaled = if interval < 11 { x << (11 - interval) } else { x >> (interval - 11) };
    let frac = (scaled & 0x3FF) as i32;
    let mut r = (lut[2] as i32 * frac) >> 5;
    r = r.wrapping_add(((lut[1] as i32 as u32) << 5) as i32);
    r = r.wrapping_mul(frac);
    r = r.wrapping_add(1 << 14) >> 15;
    r = r.wrapping_add(lut[0] as i32);
    r as i16
}

fn pcan_shrink(x: u32) -> u32 {
    if x < 2 << 12 {
        x.wrapping_mul(x) >> (2 + 2 * 12 - 6)
    } else {
        (x >> (12 - 6)).wrapping_sub(1 << 6)
    }
}

fn log(x: u32) -> u32 {
    let integer = msb32(x) - 1;
    let mut frac = (x as i64 - (1i64 << integer)) as i32;
    if integer < 16 {
        frac <<= 16 - integer;
    } else {
        frac >>= integer - 16;
    }
    let base_seg = (frac as u32) >> (16 - 7);
    let c0 = LOG_LUT[base_seg as usize] as i32;
    let c1 = LOG_LUT[base_seg as usize + 1] as i32;
    let seg_base = (512 * base_seg) as i32;
    let rel_pos = ((c1 - c0).wrapping_mul(frac - seg_base)) >> 16;
    let fraction = (frac + c0 + rel_pos) as u32;
    let log2 = (integer << 16).wrapping_add(fraction);
    let round = 1u32 << 15;
    let loge = ((45426u64 * log2 as u64 + round as u64) >> 16) as u32;
    (loge << SCALE_SHIFT).wrapping_add(round) >> 16
}

#[cfg(test)]
mod tests {
    use super::*;

    fn le_i16(b: &[u8]) -> impl Iterator<Item = i16> + '_ {
        b.chunks_exact(2).map(|c| i16::from_le_bytes([c[0], c[1]]))
    }

    fn reference() -> (Vec<i16>, Vec<u16>) {
        let input = le_i16(include_bytes!("../../tests/data/frontend_in.s16")).collect();
        let out = le_i16(include_bytes!("../../tests/data/frontend_out.u16")).map(|v| v as u16).collect();
        (input, out)
    }

    fn run(fe: &mut Frontend, input: &[i16]) -> Vec<u16> {
        input.iter().filter_map(|&s| fe.push(s)).flatten().collect()
    }

    fn assert_frames(got: &[u16], want: &[u16]) {
        assert_eq!(got.len(), want.len(), "frame count");
        if let Some(i) = got.iter().zip(want).position(|(g, w)| g != w) {
            panic!("frame {} channel {}: got {} want {}", i / CHANNELS, i % CHANNELS, got[i], want[i]);
        }
    }

    #[test]
    fn matches_reference() {
        let (input, want) = reference();
        assert_frames(&run(&mut Frontend::new(), &input), &want);
    }

    #[test]
    fn reset_matches_fresh() {
        let (input, want) = reference();
        let mut fe = Frontend::new();
        run(&mut fe, &input[..16000]);
        fe.reset();
        assert_frames(&run(&mut fe, &input), &want);
    }

    #[test]
    fn to_int8_cases() {
        let s = 26.0f32 / 255.0;
        assert_eq!(to_int8(0, s, -128), -128);
        assert_eq!(to_int8(u16::MAX, s, -128), 127);
        assert_eq!(to_int8(50, s, -128), -109); // 50 * 0.0390625 / (26/255) = 19.16 -> 19
        assert_eq!(to_int8(1000, s, -128), 127); // 383 clamps
    }
}
