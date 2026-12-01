//! Mic samples in, events out: the frontend always runs; the wake model listens for the word
//! in `Word` mode, the speech detector watches for the request in `Speech` mode.

use super::detect::{Detector, Edge, Speech};
use super::frontend::{to_int8, Frontend, CHANNELS};
pub use super::model::Interp;

const RATE: usize = 16_000;
/// No speech this long after entering `Speech` mode → `Timeout`.
pub const WAIT_SAMPLES: usize = 5 * RATE;
/// Refractory and warm-up of the word detector, and the speech end's hangover.
const SECOND_MS: usize = 1000;
const MAX_FRAMES: usize = 4;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mode {
    Off,
    Word,
    Speech,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Heard {
    Word,
    SpeechStart,
    SpeechEnd,
    Timeout,
}

pub struct Listener {
    frontend: Frontend,
    wake: Interp,
    vad: Interp,
    word: Detector,
    speech: Speech,
    mode: Mode,
    frames: [[u16; CHANNELS]; MAX_FRAMES],
    n_frames: usize,
    /// Samples spent in `Speech` mode with no speech yet; None once speech started.
    waiting: Option<usize>,
}

impl Listener {
    pub fn new(wake: Interp, vad: Interp) -> Self {
        let (w, v) = (wake.model(), vad.model());
        assert_eq!(w.input_frames, v.input_frames, "models step at different rates");
        assert!(w.input_frames <= MAX_FRAMES);
        let steps = |ms: usize| ms / (10 * w.input_frames);
        Listener {
            frontend: Frontend::new(),
            word: Detector::new(w.cutoff, w.window, steps(SECOND_MS), steps(SECOND_MS)),
            speech: Speech::new(v.cutoff, v.window, steps(SECOND_MS)),
            wake,
            vad,
            mode: Mode::Off,
            frames: [[0; CHANNELS]; MAX_FRAMES],
            n_frames: 0,
            waiting: None,
        }
    }

    pub fn push(&mut self, mode: Mode, sample: i16) -> Option<Heard> {
        if mode != self.mode {
            self.enter(mode);
        }
        let mut heard = None;
        if let Some(n) = self.waiting.as_mut() {
            *n += 1;
            if *n >= WAIT_SAMPLES {
                self.waiting = None;
                heard = Some(Heard::Timeout);
            }
        }
        let Some(frame) = self.frontend.push(sample) else { return heard };
        self.frames[self.n_frames] = frame;
        self.n_frames += 1;
        let model = match mode {
            Mode::Off => {
                self.n_frames = 0;
                return heard;
            }
            Mode::Word => &mut self.wake,
            Mode::Speech => &mut self.vad,
        };
        let m = model.model();
        if self.n_frames < m.input_frames {
            return heard;
        }
        self.n_frames = 0;
        let mut input = [0i8; MAX_FRAMES * CHANNELS];
        for (q, &f) in input.iter_mut().zip(self.frames.iter().flatten()) {
            *q = to_int8(f, m.input_scale, m.input_zero_point);
        }
        let p = model.invoke(&input[..m.input_frames * CHANNELS]);
        match mode {
            Mode::Word => self.word.push(p).then_some(Heard::Word).or(heard),
            _ => match self.speech.push(p) {
                Some(Edge::Start) if self.waiting.is_some() => {
                    self.waiting = None;
                    Some(Heard::SpeechStart)
                }
                Some(Edge::Start) => heard,
                Some(Edge::End) => Some(Heard::SpeechEnd),
                None => heard,
            },
        }
    }

    /// A fresh start for the new mode: its model's stream, detector and timers.
    fn enter(&mut self, mode: Mode) {
        self.mode = mode;
        self.n_frames = 0;
        self.waiting = None;
        match mode {
            Mode::Off => {}
            Mode::Word => {
                self.wake.reset();
                self.word.reset();
            }
            Mode::Speech => {
                self.vad.reset();
                self.speech.reset();
                self.waiting = Some(0);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::wake::model::Model;

    fn interp(m: &'static Model) -> Interp {
        Interp::new(m, Box::leak(vec![0u8; m.arena].into_boxed_slice()))
    }

    fn listener() -> Listener {
        Listener::new(interp(&crate::wake::okay_nabu::MODEL), interp(&crate::wake::vad::MODEL))
    }

    /// Runs `samples` in `mode`; each event with the sample index it came at.
    fn run(l: &mut Listener, mode: Mode, samples: impl Iterator<Item = i16>) -> Vec<(usize, Heard)> {
        samples.enumerate().filter_map(|(i, s)| l.push(mode, s).map(|h| (i, h))).collect()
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
        let got = run(&mut l, Mode::Word, silence(1.5).chain(phrase()));
        assert_eq!(got.iter().filter(|(_, h)| *h == Heard::Word).count(), 1, "{got:?}");
    }

    #[test]
    fn word_ignored_during_warmup() {
        let mut l = listener();
        let repeated = core::iter::repeat_n(phrase().collect::<Vec<_>>(), 3).flatten();
        let got = run(&mut l, Mode::Word, repeated);
        assert!(got.iter().all(|&(i, _)| i >= RATE), "{got:?}");
    }

    #[test]
    fn speech_times_out_after_5_s() {
        let mut l = listener();
        assert_eq!(run(&mut l, Mode::Speech, silence(6.0)), [(80_000 - 1, Heard::Timeout)]);
    }

    #[test]
    fn speech_starts_and_ends() {
        let mut l = listener();
        let got: Vec<Heard> = run(&mut l, Mode::Speech, silence(0.5).chain(phrase()).chain(silence(2.0)))
            .into_iter()
            .map(|(_, h)| h)
            .collect();
        assert_eq!(got.first(), Some(&Heard::SpeechStart), "{got:?}");
        assert_eq!(got.last(), Some(&Heard::SpeechEnd), "{got:?}");
        assert!(!got.contains(&Heard::Timeout));
    }

    #[test]
    fn mode_change_restarts_timeout() {
        let mut l = listener();
        run(&mut l, Mode::Speech, silence(4.0));
        run(&mut l, Mode::Off, silence(0.1));
        assert_eq!(run(&mut l, Mode::Speech, silence(4.0)), []);
    }

    #[test]
    fn off_hears_nothing() {
        let mut l = listener();
        assert!(run(&mut l, Mode::Off, silence(1.5).chain(phrase()).chain(silence(6.0))).is_empty());
    }
}
