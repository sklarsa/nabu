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

/// CONV_2D (`depth_multiplier == 0`, filter `[out_c, h, w, in_c]`) or DEPTHWISE_CONV_2D
/// (filter `[1, h, w, out_c]`), batch 1, NHWC, per-channel requantisation.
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
