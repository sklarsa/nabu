//! Wake word and speech detection on the device (design: docs/superpowers/specs/2026-12-01-wake-word-design.md).

pub mod frontend;
mod frontend_tables;
pub mod detect;
pub mod listen;
pub mod model;

/// microWakeWord's pretrained speech detector (Apache-2.0, esphome/micro-wake-word-models).
pub mod vad {
    use super::model::*;
    static WEIGHTS: &[u8] = include_bytes!("../../models/vad/vad.bin");
    include!("../../models/vad/vad.rs");
}

/// A second public model, so the tests cover every op a wake-word model uses (SPLIT_V etc.).
#[cfg(test)]
pub mod okay_nabu {
    use super::model::*;
    static WEIGHTS: &[u8] = include_bytes!("../../models/okay_nabu/okay_nabu.bin");
    include!("../../models/okay_nabu/okay_nabu.rs");
}
