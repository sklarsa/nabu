//! Wake word detection on the device: microWakeWord models on a port of TFLM's audio frontend.

pub mod frontend;
mod frontend_tables;
pub mod detect;
pub mod listen;
pub mod model;

/// microWakeWord's pretrained speech detector (Apache-2.0, esphome/micro-wake-word-models).
/// Not used by the firmware (the server finds speech); kept as an interpreter test model.
#[cfg(test)]
pub mod vad {
    use super::model::*;
    static WEIGHTS: &[u8] = include_bytes!("../../models/vad/vad.bin");
    include!("../../models/vad/vad.rs");
}

/// microWakeWord's pretrained "Okay Nabu" (Apache-2.0): the wake word, and the tests' second
/// model (it covers SPLIT_V and the rest).
pub mod okay_nabu {
    use super::model::*;
    static WEIGHTS: &[u8] = include_bytes!("../../models/okay_nabu/okay_nabu.bin");
    include!("../../models/okay_nabu/okay_nabu.rs");
}

/// The wake word the firmware listens for.
pub use okay_nabu as word;
