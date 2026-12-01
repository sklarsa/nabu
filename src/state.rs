//! The device's turn state, a sticky error flag beside it, and the LEDs both imply
//! (design: Device behaviour).

pub use crate::wake::listen::Mode;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum State {
    Connecting,
    Ready,
    /// Heard the word (chime, then listening for the request); nothing sent yet.
    Waiting,
    Recording,
    Processing,
    Playing,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Event {
    WifiUp,
    WifiDown,
    Pressed,
    Released,
    CapReached,
    ConnectFailed,
    FirstReplyByte,
    ReplyDone,
    TurnFailed,
    Woke,
    SpeechStarted,
    SpeechEnded,
    WaitTimedOut,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Machine {
    pub state: State,
    /// Sticky: set by a failed turn or Wi-Fi down, cleared by a good turn or Wi-Fi up.
    pub error: bool,
    /// This turn began with the wake word (its end is speech ending, not BOOT's release).
    pub woke: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct Leds {
    pub ready: bool,
    pub recording: bool,
    pub processing: bool,
    pub playing: bool,
    pub error: bool,
}

impl Default for Machine {
    fn default() -> Self {
        Self::new()
    }
}

impl Machine {
    pub const fn new() -> Self {
        Machine { state: State::Connecting, error: true, woke: false }
    }

    /// Applies an event; pairs not listed leave the machine unchanged.
    pub fn on(&mut self, e: Event) {
        use {Event::*, State::*};
        (self.state, self.error) = match (self.state, e) {
            (_, WifiDown) => (Connecting, true),
            (Connecting, WifiUp) => (Ready, false),
            (Ready, Pressed) => {
                self.woke = false;
                (Recording, self.error)
            }
            (Ready, Woke) => {
                self.woke = true;
                (Waiting, self.error)
            }
            (Waiting, SpeechStarted) => (Recording, self.error),
            (Waiting, WaitTimedOut) => (Ready, self.error),
            (Recording, Released | CapReached | SpeechEnded) => (Processing, self.error),
            (Recording | Processing, ConnectFailed) => (Ready, true),
            (Processing, FirstReplyByte) => (Playing, self.error),
            (Processing | Playing, ReplyDone) => (Ready, false),
            (Recording | Processing | Playing, TurnFailed) => (Ready, true),
            _ => (self.state, self.error),
        };
    }

    /// Mic audio may go to the server only now: the Recording LED is lit in this state alone.
    pub fn capturing(&self) -> bool {
        self.state == State::Recording
    }

    /// A turn is running. When this goes false mid-turn (Wi-Fi dropped), the turn must end.
    pub fn in_turn(&self) -> bool {
        matches!(self.state, State::Recording | State::Processing | State::Playing)
    }

    /// What the listener should do now. `chiming`: the wake chime is playing (its sound must
    /// not reach the speech detector or the request).
    pub fn mode(&self, chiming: bool) -> Mode {
        match self.state {
            State::Ready => Mode::Word,
            State::Waiting if !chiming => Mode::Speech,
            State::Recording if self.woke => Mode::Speech,
            _ => Mode::Off,
        }
    }

    pub fn leds(&self) -> Leds {
        Leds {
            ready: self.state == State::Ready,
            recording: matches!(self.state, State::Recording | State::Waiting),
            processing: self.state == State::Processing,
            playing: self.state == State::Playing,
            error: self.error,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use Event::*;

    fn at(state: State, error: bool) -> Machine {
        Machine { state, error, woke: false }
    }

    #[test]
    fn boots_connecting_with_error() {
        let m = Machine::new();
        assert_eq!((m.state, m.error), (State::Connecting, true));
        let l = m.leds();
        assert!(l.error && !l.ready);
    }

    #[test]
    fn wifi_up_is_ready_and_clears_error() {
        let mut m = Machine::new();
        m.on(WifiUp);
        assert_eq!((m.state, m.error), (State::Ready, false));
    }

    #[test]
    fn happy_turn() {
        let mut m = at(State::Ready, false);
        for (e, s) in [
            (Pressed, State::Recording),
            (Released, State::Processing),
            (FirstReplyByte, State::Playing),
            (ReplyDone, State::Ready),
        ] {
            m.on(e);
            assert_eq!(m.state, s);
        }
        assert!(!m.error);
    }

    #[test]
    fn cap_ends_like_release() {
        let mut m = at(State::Recording, false);
        m.on(CapReached);
        assert_eq!(m.state, State::Processing);
    }

    #[test]
    fn connect_fail_sets_error() {
        let mut m = at(State::Recording, false);
        m.on(ConnectFailed);
        assert_eq!((m.state, m.error), (State::Ready, true));
        let l = m.leds();
        assert!(l.ready && l.error);
    }

    #[test]
    fn turn_failed_from_any_turn_state() {
        for s in [State::Recording, State::Processing, State::Playing] {
            let mut m = at(s, false);
            m.on(TurnFailed);
            assert_eq!((m.state, m.error), (State::Ready, true), "from {s:?}");
        }
    }

    #[test]
    fn next_good_turn_clears_error() {
        let mut m = at(State::Ready, true);
        for e in [Pressed, Released, FirstReplyByte, ReplyDone] {
            m.on(e);
        }
        assert_eq!((m.state, m.error), (State::Ready, false));
    }

    #[test]
    fn error_stays_lit_during_next_turn() {
        let mut m = at(State::Ready, true);
        m.on(Pressed);
        assert!(m.leds().error && m.leds().recording);
    }

    #[test]
    fn press_ignored_while_busy() {
        for s in [State::Processing, State::Playing, State::Connecting] {
            let mut m = at(s, false);
            m.on(Pressed);
            assert_eq!(m.state, s);
        }
    }

    #[test]
    fn wifi_down_mid_turn() {
        for s in [State::Ready, State::Recording, State::Processing, State::Playing] {
            let mut m = at(s, false);
            m.on(WifiDown);
            assert_eq!((m.state, m.error), (State::Connecting, true), "from {s:?}");
        }
    }

    #[test]
    fn empty_reply_is_good() {
        let mut m = at(State::Processing, true);
        m.on(ReplyDone);
        assert_eq!((m.state, m.error), (State::Ready, false));
    }

    #[test]
    fn capturing_only_while_recording() {
        for s in [State::Connecting, State::Ready, State::Processing, State::Playing] {
            assert!(!at(s, false).capturing(), "{s:?}");
        }
        assert!(at(State::Recording, false).capturing());
    }

    #[test]
    fn wifi_down_ends_the_turn() {
        for s in [State::Recording, State::Processing, State::Playing] {
            let mut m = at(s, false);
            assert!(m.in_turn(), "{s:?}");
            m.on(WifiDown);
            assert!(!m.in_turn() && !m.capturing(), "{s:?}");
            m.on(WifiUp); // Ready again: the old turn must stay over
            assert!(!m.in_turn(), "{s:?}");
        }
    }

    #[test]
    fn one_led_per_state() {
        for s in [State::Ready, State::Waiting, State::Recording, State::Processing, State::Playing] {
            let l = at(s, false).leds();
            let lit = [l.ready, l.recording, l.processing, l.playing].iter().filter(|&&b| b).count();
            assert_eq!(lit, 1, "{s:?}");
        }
        let l = at(State::Connecting, false).leds();
        assert!(!(l.ready || l.recording || l.processing || l.playing));
    }

    #[test]
    fn woke_ignored_unless_ready() {
        for s in [State::Connecting, State::Waiting, State::Recording, State::Processing, State::Playing] {
            let mut m = at(s, false);
            m.on(Woke);
            assert_eq!(m.state, s);
        }
    }

    #[test]
    fn wake_turn_flow() {
        let mut m = at(State::Ready, false);
        for (e, s) in [
            (Woke, State::Waiting),
            (SpeechStarted, State::Recording),
            (SpeechEnded, State::Processing),
            (FirstReplyByte, State::Playing),
            (ReplyDone, State::Ready),
        ] {
            m.on(e);
            assert_eq!(m.state, s, "after {e:?}");
        }
    }

    #[test]
    fn wait_timeout_returns_ready() {
        let mut m = at(State::Waiting, true);
        m.on(WaitTimedOut);
        assert_eq!((m.state, m.error), (State::Ready, true));
    }

    #[test]
    fn pressed_in_waiting_is_ignored() {
        let mut m = at(State::Ready, false);
        m.on(Woke);
        m.on(Pressed);
        assert_eq!((m.state, m.woke), (State::Waiting, true));
    }

    #[test]
    fn cap_ends_wake_turn() {
        let mut m = at(State::Ready, false);
        for e in [Woke, SpeechStarted, CapReached] {
            m.on(e);
        }
        assert_eq!(m.state, State::Processing);
    }

    #[test]
    fn woke_marks_the_turn_until_a_press() {
        let mut m = at(State::Ready, false);
        m.on(Woke);
        assert!(m.woke);
        m.on(WaitTimedOut);
        m.on(Pressed);
        assert_eq!((m.state, m.woke), (State::Recording, false));
    }

    #[test]
    fn waiting_lights_recording_but_does_not_capture() {
        let m = at(State::Waiting, false);
        assert!(m.leds().recording && !m.capturing() && !m.in_turn());
    }

    #[test]
    fn wifi_down_while_waiting() {
        let mut m = at(State::Waiting, false);
        m.on(WifiDown);
        assert_eq!((m.state, m.error), (State::Connecting, true));
    }

    #[test]
    fn listens_for_the_word_only_when_ready() {
        assert_eq!(at(State::Ready, false).mode(false), Mode::Word);
        for s in [State::Connecting, State::Processing, State::Playing] {
            assert_eq!(at(s, false).mode(false), Mode::Off, "{s:?}");
        }
    }

    #[test]
    fn mode_is_off_while_chiming() {
        let mut m = at(State::Ready, false);
        m.on(Woke);
        assert_eq!(m.mode(true), Mode::Off);
        assert_eq!(m.mode(false), Mode::Speech);
    }

    #[test]
    fn mode_is_off_during_reply() {
        let mut m = at(State::Ready, false);
        for e in [Woke, SpeechStarted, SpeechEnded] {
            m.on(e);
        }
        assert_eq!(m.mode(false), Mode::Off);
        m.on(FirstReplyByte);
        assert_eq!(m.mode(false), Mode::Off);
    }

    #[test]
    fn wake_recording_listens_for_the_end() {
        let mut m = at(State::Ready, false);
        m.on(Woke);
        m.on(SpeechStarted);
        assert_eq!(m.mode(false), Mode::Speech);
    }

    #[test]
    fn boot_turn_mode_off() {
        let mut m = at(State::Ready, false);
        m.on(Pressed);
        assert_eq!(m.mode(false), Mode::Off);
    }

    #[test]
    fn connect_failed_after_speech_ended() {
        // a short wake request can end while the turn is still connecting
        let mut m = at(State::Ready, false);
        for e in [Woke, SpeechStarted, SpeechEnded, ConnectFailed] {
            m.on(e);
        }
        assert_eq!((m.state, m.error), (State::Ready, true));
    }
}
