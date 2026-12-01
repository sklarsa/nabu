//! Wake word detection on the device (design: docs/superpowers/specs/2026-12-01-wake-word-design.md).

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

/// microWakeWord's pretrained "Okay Nabu" (Apache-2.0): the wake word until a trained
/// "Odysseus" exists, and the tests' second model (it covers SPLIT_V and the rest).
pub mod okay_nabu {
    use super::model::*;
    static WEIGHTS: &[u8] = include_bytes!("../../models/okay_nabu/okay_nabu.bin");
    include!("../../models/okay_nabu/okay_nabu.rs");
}

/// The user's trained "Odysseus" (git-ignored; build.rs sets `have_odysseus` when present).
#[cfg(have_odysseus)]
pub mod odysseus {
    use super::model::*;
    static WEIGHTS: &[u8] = include_bytes!("../../models/odysseus/odysseus.bin");
    include!("../../models/odysseus/odysseus.rs");
}

/// The wake word the firmware listens for.
#[cfg(have_odysseus)]
pub use odysseus as word;
#[cfg(not(have_odysseus))]
pub use okay_nabu as word;
