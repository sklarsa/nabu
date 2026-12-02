//! Mic samples in, "heard the word" out: the frontend always runs; the wake model listens in
//! `Word` mode. (Where speech starts and ends is the server's job: docs/api.md.)

use super::detect::Detector;
use super::frontend::{to_int8, Frontend, CHANNELS};
pub use super::model::Interp;

/// Refractory and warm-up of the word detector.
const SECOND_MS: usize = 1000;
const MAX_FRAMES: usize = 4;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mode {
    Off,
    Word,
}

pub struct Listener {
    frontend: Frontend,
    wake: Interp,
    word: Detector,
    mode: Mode,
    frames: [[u16; CHANNELS]; MAX_FRAMES],
    n_frames: usize,
}

impl Listener {
    pub fn new(wake: Interp) -> Self {
        let w = wake.model();
        assert!(w.input_frames <= MAX_FRAMES);
        let steps = SECOND_MS / (10 * w.input_frames);
        Listener {
            frontend: Frontend::new(),
            word: Detector::new(w.cutoff, w.window, steps, steps),
            wake,
            mode: Mode::Off,
            frames: [[0; CHANNELS]; MAX_FRAMES],
            n_frames: 0,
        }
    }

    /// True when this sample completes the wake word.
    pub fn push(&mut self, mode: Mode, sample: i16) -> bool {
        if mode != self.mode {
            self.enter(mode);
        }
        let Some(frame) = self.frontend.push(sample) else { return false };
        if mode == Mode::Off {
            return false;
        }
        self.frames[self.n_frames] = frame;
        self.n_frames += 1;
        let m = self.wake.model();
        if self.n_frames < m.input_frames {
            return false;
        }
        self.n_frames = 0;
        let mut input = [0i8; MAX_FRAMES * CHANNELS];
        for (q, &f) in input.iter_mut().zip(self.frames.iter().flatten()) {
            *q = to_int8(f, m.input_scale, m.input_zero_point);
        }
        let p = self.wake.invoke(&input[..m.input_frames * CHANNELS]);
        self.word.push(p)
    }

    /// Entering `Word` starts the model's stream and the detector afresh (with its warm-up).
    fn enter(&mut self, mode: Mode) {
        self.mode = mode;
        self.n_frames = 0;
        if mode == Mode::Word {
            self.wake.reset();
            self.word.reset();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::wake::model::Model;

    const RATE: usize = 16_000;

    fn listener() -> Listener {
        let m: &'static Model = &crate::wake::okay_nabu::MODEL;
        Listener::new(Interp::new(m, Box::leak(vec![0u8; m.arena].into_boxed_slice())))
    }

    /// Runs `samples` in `mode`; the sample indexes where the word was heard.
    fn run(l: &mut Listener, mode: Mode, samples: impl Iterator<Item = i16>) -> Vec<usize> {
        samples.enumerate().filter_map(|(i, s)| l.push(mode, s).then_some(i)).collect()
    }

    fn phrase() -> impl Iterator<Item = i16> {
        include_bytes!("../../tests/data/frontend_in.s16").chunks_exact(2).map(|c| i16::from_le_bytes([c[0], c[1]]))
    }

    fn silence(secs: f32) -> impl Iterator<Item = i16> {
        core::iter::repeat_n(0, (secs * 16000.0) as usize)
    }

    #[test]
    fn hears_the_word() {
        let mut l = listener();
        // past the warm-up first: the phrase opens with "Okay Nabu"
        assert_eq!(run(&mut l, Mode::Word, silence(1.5).chain(phrase())).len(), 1);
    }

    #[test]
    fn word_ignored_during_warmup() {
        let mut l = listener();
        let repeated = core::iter::repeat_n(phrase().collect::<Vec<_>>(), 3).flatten();
        assert!(run(&mut l, Mode::Word, repeated).iter().all(|&i| i >= RATE));
    }

    #[test]
    fn off_hears_nothing() {
        let mut l = listener();
        assert!(run(&mut l, Mode::Off, silence(1.5).chain(phrase())).is_empty());
    }

    #[test]
    fn back_to_word_warms_up_again() {
        let mut l = listener();
        run(&mut l, Mode::Word, silence(1.5));
        run(&mut l, Mode::Off, silence(0.1));
        // the phrase's word lands inside the fresh warm-up: not heard
        assert!(run(&mut l, Mode::Word, phrase()).iter().all(|&i| i >= RATE));
    }
}
