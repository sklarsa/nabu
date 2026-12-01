//! A microWakeWord streaming model, as `training/export_model.py` lowers it: block copies,
//! int8 convolutions, fully-connected layers and 256-entry tables over one byte arena.
//! Offsets are bytes: into the arena for activations and variables, into `weights` for filters,
//! biases (int32 LE) and tables.

pub struct Model {
    pub ops: &'static [Op],
    /// `[weights offset, arena offset, len]`: streaming state's initial values.
    pub var_init: &'static [[u32; 3]],
    pub arena: usize,
    /// Arena offset of the int8 input, `input_frames` × 40 features.
    pub input: usize,
    pub input_frames: usize,
    pub input_scale: f32,
    pub input_zero_point: i32,
    /// Arena offset of the uint8 output (probability × 256).
    pub output: usize,
    pub cutoff: f32,
    pub window: usize,
    pub weights: &'static [u8],
}

pub enum Op {
    /// `[from, to, len]` arena byte ranges, copied in order.
    Copy(&'static [[u32; 3]]),
    Conv(Conv),
    Fc(Fc),
    /// `to[i] = table[from[i] as i8 + 128]`.
    Lut { from: u32, to: u32, len: u32, table: u32 },
}

pub const NO_BIAS: u32 = u32::MAX;

/// CONV_2D (filter `[out_c, h, w, in_c]`) or DEPTHWISE_CONV_2D (`depthwise`, filter
/// `[1, h, w, out_c]`), batch 1, NHWC, per-channel requantisation.
pub struct Conv {
    pub input: u32,
    pub in_shape: [u16; 3],
    pub filter: u32,
    pub f_shape: [u16; 4],
    pub bias: u32,
    pub output: u32,
    pub out_shape: [u16; 3],
    pub stride: [u16; 2],
    pub pad: [u16; 2],
    pub depthwise: bool,
    /// Never 0 (the exporter writes 1 for CONV_2D), so dividing by it can't trap.
    pub depth_multiplier: u16,
    pub in_zp: i32,
    pub out_zp: i32,
    pub act: [i32; 2],
    pub mult: &'static [i32],
    pub shift: &'static [i32],
}

/// FULLY_CONNECTED, batch 1, per-tensor requantisation, filter zero point 0.
pub struct Fc {
    pub input: u32,
    pub in_depth: u32,
    pub filter: u32,
    pub bias: u32,
    pub output: u32,
    pub out_depth: u32,
    pub in_zp: i32,
    pub out_zp: i32,
    pub act: [i32; 2],
    pub mult: i32,
    pub shift: i32,
}

/// Runs a [`Model`] over its arena: the int8 reference kernels of TensorFlow Lite Micro
/// (Apache-2.0), integer for integer, so outputs match the tflite-micro interpreter bit for bit.
pub struct Interp {
    model: &'static Model,
    arena: &'static mut [u8],
}

impl Interp {
    pub fn new(model: &'static Model, arena: &'static mut [u8]) -> Self {
        assert!(arena.len() >= model.arena, "arena too small");
        let mut it = Interp { model, arena };
        it.reset();
        it
    }

    pub fn model(&self) -> &'static Model {
        self.model
    }

    /// Back to the start of the stream: streaming state to its initial values.
    pub fn reset(&mut self) {
        for &[w, a, n] in self.model.var_init {
            let (w, a, n) = (w as usize, a as usize, n as usize);
            self.arena[a..a + n].copy_from_slice(&self.model.weights[w..w + n]);
        }
    }

    /// One step: `input_frames` × 40 int8 features in, uint8 probability (× 256) out.
    pub fn invoke(&mut self, input: &[i8]) -> u8 {
        let m = self.model;
        for (d, &s) in self.arena[m.input..m.input + input.len()].iter_mut().zip(input) {
            *d = s as u8;
        }
        for op in m.ops {
            match op {
                Op::Copy(runs) => {
                    for &[from, to, len] in *runs {
                        let (f, t, n) = (from as usize, to as usize, len as usize);
                        self.arena.copy_within(f..f + n, t);
                    }
                }
                Op::Lut { from, to, len, table } => {
                    let t = &m.weights[*table as usize..*table as usize + 256];
                    for i in 0..*len as usize {
                        let x = self.arena[*from as usize + i] as i8;
                        self.arena[*to as usize + i] = t[(x as i32 + 128) as usize];
                    }
                }
                Op::Conv(c) => conv(c, m.weights, self.arena),
                Op::Fc(f) => fc(f, m.weights, self.arena),
            }
        }
        self.arena[m.output]
    }
}

fn weight(w: &[u8], at: usize) -> i32 {
    w[at] as i8 as i32
}

fn bias(w: &[u8], base: u32, i: usize) -> i32 {
    if base == NO_BIAS {
        return 0;
    }
    let at = base as usize + 4 * i;
    i32::from_le_bytes([w[at], w[at + 1], w[at + 2], w[at + 3]])
}

fn conv(c: &Conv, w: &[u8], arena: &mut [u8]) {
    let [ih, iw, ic] = c.in_shape.map(|d| d as i32);
    let [oh, ow, oc] = c.out_shape.map(|d| d as usize);
    let [fh, fw] = [c.f_shape[1] as i32, c.f_shape[2] as i32];
    let [sh, sw] = c.stride.map(|d| d as i32);
    let [ph, pw] = c.pad.map(|d| d as i32);
    let (input, output) = (c.input as usize, c.output as usize);
    let at = |y: i32, x: i32, ch: i32| input + ((y * iw + x) * ic + ch) as usize;
    for oy in 0..oh {
        for ox in 0..ow {
            let (y0, x0) = (oy as i32 * sh - ph, ox as i32 * sw - pw);
            for o in 0..oc {
                let mut acc = 0i32;
                for ky in 0..fh {
                    for kx in 0..fw {
                        let (y, x) = (y0 + ky, x0 + kx);
                        if y < 0 || y >= ih || x < 0 || x >= iw {
                            continue;
                        }
                        if !c.depthwise {
                            // filter [oc, fh, fw, ic]
                            let f = c.filter as usize + (((o as i32 * fh + ky) * fw + kx) * ic) as usize;
                            for ch in 0..ic {
                                let v = arena[at(y, x, ch)] as i8 as i32;
                                acc += weight(w, f + ch as usize) * (v - c.in_zp);
                            }
                        } else {
                            // filter [1, fh, fw, oc]; output channel o reads input channel o / dm
                            let ch = (o / c.depth_multiplier as usize) as i32;
                            let f = c.filter as usize + ((ky * fw + kx) as usize) * oc + o;
                            let v = arena[at(y, x, ch)] as i8 as i32;
                            acc += weight(w, f) * (v - c.in_zp);
                        }
                    }
                }
                acc += bias(w, c.bias, o);
                let k = if c.mult.len() == 1 { 0 } else { o };
                let v = (mbqm(acc, c.mult[k], c.shift[k]) + c.out_zp).clamp(c.act[0], c.act[1]);
                arena[output + (oy * ow + ox) * oc + o] = v as i8 as u8;
            }
        }
    }
}

fn fc(f: &Fc, w: &[u8], arena: &mut [u8]) {
    let (n, input) = (f.in_depth as usize, f.input as usize);
    for o in 0..f.out_depth as usize {
        let mut acc = 0i32;
        for d in 0..n {
            let v = arena[input + d] as i8 as i32;
            acc += weight(w, f.filter as usize + o * n + d) * (v - f.in_zp);
        }
        acc += bias(w, f.bias, o);
        let v = (mbqm(acc, f.mult, f.shift) + f.out_zp).clamp(f.act[0], f.act[1]);
        arena[f.output as usize + o] = v as i8 as u8;
    }
}

/// gemmlowp SaturatingRoundingDoublingHighMul.
fn srdhm(a: i32, b: i32) -> i32 {
    if a == i32::MIN && b == i32::MIN {
        return i32::MAX;
    }
    let ab = a as i64 * b as i64;
    let nudge = if ab >= 0 { 1i64 << 30 } else { 1 - (1i64 << 30) };
    ((ab + nudge) / (1i64 << 31)) as i32
}

/// gemmlowp RoundingDivideByPOT.
fn rdbpot(x: i32, exponent: i32) -> i32 {
    let mask = (1i32 << exponent) - 1;
    let remainder = x & mask;
    let threshold = (mask >> 1) + (x < 0) as i32;
    (x >> exponent) + (remainder > threshold) as i32
}

/// TFLM MultiplyByQuantizedMultiplier (int32, double-rounding build).
fn mbqm(x: i32, multiplier: i32, shift: i32) -> i32 {
    let left = if shift > 0 { shift } else { 0 };
    let right = if shift > 0 { 0 } else { -shift };
    rdbpot(srdhm(x.wrapping_mul(1 << left), multiplier), right)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn arena(m: &Model) -> &'static mut [u8] {
        Box::leak(vec![0u8; m.arena].into_boxed_slice())
    }

    fn chunks(input: &'static [u8], m: &Model) -> Vec<Vec<i8>> {
        input.chunks_exact(m.input_frames * 40).map(|c| c.iter().map(|&b| b as i8).collect()).collect()
    }

    fn check(m: &'static Model, input: &'static [u8], want: &[u8]) {
        let mut it = Interp::new(m, arena(m));
        let got: Vec<u8> = chunks(input, m).iter().map(|c| it.invoke(c)).collect();
        assert_eq!(got.len(), want.len(), "invoke count");
        if let Some(i) = got.iter().zip(want).position(|(g, w)| g != w) {
            panic!("invoke {i}: got {} want {} (all: {got:?})", got[i], want[i]);
        }
    }

    #[test]
    fn requant_helpers() {
        assert_eq!(srdhm(i32::MIN, i32::MIN), i32::MAX);
        assert_eq!(srdhm(1 << 30, 1 << 30), 1 << 29);
        assert_eq!(srdhm(-3, 1 << 30), -1); // -1.5: gemmlowp's nudge rounds ties up
        assert_eq!(rdbpot(3, 1), 2);
        assert_eq!(rdbpot(-3, 1), -2);
        assert_eq!(rdbpot(5, 2), 1);
        assert_eq!(rdbpot(-5, 2), -1);
        assert_eq!(mbqm(100, 1 << 30, 1), 100);
        assert_eq!(mbqm(100, 1 << 30, -1), 25);
    }

    #[test]
    fn vad_matches_reference() {
        check(&crate::wake::vad::MODEL, include_bytes!("../../tests/data/vad_in.i8"),
              include_bytes!("../../tests/data/vad_out.u8"));
    }

    #[test]
    fn okay_nabu_matches_reference() {
        check(&crate::wake::okay_nabu::MODEL, include_bytes!("../../tests/data/okay_nabu_in.i8"),
              include_bytes!("../../tests/data/okay_nabu_out.u8"));
    }

    #[test]
    fn reset_restarts_stream() {
        let m = &crate::wake::okay_nabu::MODEL;
        let input = chunks(include_bytes!("../../tests/data/okay_nabu_in.i8"), m);
        let want = include_bytes!("../../tests/data/okay_nabu_out.u8");
        let mut it = Interp::new(m, arena(m));
        for c in &input[..input.len() / 2] {
            it.invoke(c);
        }
        it.reset();
        let got: Vec<u8> = input.iter().map(|c| it.invoke(c)).collect();
        assert_eq!(&got[..], &want[..]);
    }
}
