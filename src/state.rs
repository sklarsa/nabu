//! The device's turn state, a sticky error flag beside it, and the LEDs both imply
//! (design: Device behaviour).

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum State {
    Connecting,
    Ready,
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
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Machine {
    pub state: State,
    /// Sticky: set by a failed turn or Wi-Fi down, cleared by a good turn or Wi-Fi up.
    pub error: bool,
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
        Machine { state: State::Connecting, error: true }
    }

    /// Applies an event; pairs not listed leave the machine unchanged.
    pub fn on(&mut self, e: Event) {
        use {Event::*, State::*};
        (self.state, self.error) = match (self.state, e) {
            (_, WifiDown) => (Connecting, true),
            (Connecting, WifiUp) => (Ready, false),
            (Ready, Pressed) => (Recording, self.error),
            (Recording, Released | CapReached) => (Processing, self.error),
            (Recording, ConnectFailed) => (Ready, true),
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

    pub fn leds(&self) -> Leds {
        Leds {
            ready: self.state == State::Ready,
            recording: self.state == State::Recording,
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
        Machine { state, error }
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
        for s in [State::Ready, State::Recording, State::Processing, State::Playing] {
            let l = at(s, false).leds();
            let lit = [l.ready, l.recording, l.processing, l.playing].iter().filter(|&&b| b).count();
            assert_eq!(lit, 1, "{s:?}");
        }
        let l = at(State::Connecting, false).leds();
        assert!(!(l.ready || l.recording || l.processing || l.playing));
    }
}
