//! The device's state, a sticky error flag beside it, and the LEDs both imply (design:
//! docs/api.md).

pub use crate::wake::listen::Mode;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum State {
    Connecting,
    Ready,
    /// Word heard or BOOT pressed: chime playing, socket opening. Nothing sent yet.
    Opening,
    /// The user's turn: mic audio streams to the server.
    Listening,
    /// The server is working on the turn; mic not sent.
    Thinking,
    /// The reply is playing; mic not sent.
    Speaking,
    /// Firmware OTA download and flash write in progress; wake word and sessions paused.
    Updating,
    /// Playing a proactive server alert (timer ring / announcement). Wake word stays active
    /// so saying "Okay Nabu" (or pressing BOOT) silences and dismisses it immediately.
    Alerting,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Event {
    WifiUp,
    WifiDown,
    Woke,
    Pressed,
    /// Socket open (and the chime done).
    Opened,
    /// Server events (docs/api.md). `ServerListening` is sent once playback has drained.
    ServerListening,
    ServerThinking,
    ServerSpeaking,
    /// The server ended the session, or BOOT did.
    Closed,
    /// Connect, handshake or socket failure, or the server went silent.
    Failed,
    /// OTA firmware update started while Ready.
    OtaStart,
    /// OTA firmware update failed; returns to Ready with the error LED lit.
    OtaFailed,
    /// Proactive server alert started while Ready.
    AlertStart,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Machine {
    pub state: State,
    /// Sticky: set by a failure or Wi-Fi down, cleared by Wi-Fi up or a session opening.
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
        let in_session = self.in_session();
        (self.state, self.error) = match (self.state, e) {
            (_, WifiDown) => (Connecting, true),
            (Connecting, WifiUp) => (Ready, false),
            (Ready, Woke | Pressed) => (Opening, self.error),
            (Opening, Opened) => (Listening, false),
            (Listening | Thinking | Speaking, ServerListening) => (Listening, self.error),
            (Listening | Thinking | Speaking, ServerThinking) => (Thinking, self.error),
            (Listening | Thinking | Speaking, ServerSpeaking) => (Speaking, self.error),
            (Listening | Thinking | Speaking, Closed) => (Ready, self.error),
            (_, Failed) if in_session => (Ready, true),
            (Ready, OtaStart) => (Updating, false),
            (Updating, OtaFailed) => (Ready, true),
            (Ready, AlertStart) => (Alerting, false),
            (Alerting, Woke | Pressed | Closed) => (Ready, false),
            (Alerting, Failed) => (Ready, true),
            _ => (self.state, self.error),
        };
    }

    /// Mic audio may go to the server only now: the Recording LED is lit, and the reply isn't
    /// playing.
    pub fn capturing(&self) -> bool {
        self.state == State::Listening
    }

    /// A session is opening or open. When this goes false (Wi-Fi dropped) the session ends.
    pub fn in_session(&self) -> bool {
        matches!(self.state, State::Opening | State::Listening | State::Thinking | State::Speaking)
    }

    /// The wake word is listened for in Ready and Alerting (no warm-up reset between them, so
    /// saying "Okay Nabu" stops a ringing timer immediately).
    pub fn mode(&self) -> Mode {
        if matches!(self.state, State::Ready | State::Alerting) { Mode::Word } else { Mode::Off }
    }

    pub fn leds(&self) -> Leds {
        Leds {
            ready: self.state == State::Ready,
            recording: matches!(self.state, State::Opening | State::Listening | State::Alerting),
            processing: matches!(self.state, State::Thinking | State::Updating),
            playing: matches!(self.state, State::Speaking | State::Updating | State::Alerting),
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

    const SESSION: [State; 3] = [State::Listening, State::Thinking, State::Speaking];

    #[test]
    fn boots_connecting_with_error() {
        let m = Machine::new();
        assert_eq!((m.state, m.error), (State::Connecting, true));
        assert!(m.leds().error && !m.leds().ready);
    }

    #[test]
    fn wifi_up_is_ready_and_clears_error() {
        let mut m = Machine::new();
        m.on(WifiUp);
        assert_eq!((m.state, m.error), (State::Ready, false));
    }

    #[test]
    fn session_flow() {
        let mut m = at(State::Ready, false);
        for (e, s) in [
            (Woke, State::Opening),
            (Opened, State::Listening),
            (ServerThinking, State::Thinking),
            (ServerSpeaking, State::Speaking),
            (ServerListening, State::Listening),
            (ServerThinking, State::Thinking),
            (ServerListening, State::Listening), // empty reply: no speaking
            (Closed, State::Ready),
        ] {
            m.on(e);
            assert_eq!(m.state, s, "after {e:?}");
        }
        assert!(!m.error);
    }

    #[test]
    fn boot_opens_a_session_too() {
        let mut m = at(State::Ready, false);
        m.on(Pressed);
        assert_eq!(m.state, State::Opening);
    }

    #[test]
    fn mic_muted_while_speaking() {
        for s in [State::Connecting, State::Ready, State::Opening, State::Thinking, State::Speaking] {
            assert!(!at(s, false).capturing(), "{s:?}");
        }
        assert!(at(State::Listening, false).capturing());
    }

    #[test]
    fn word_off_in_session() {
        assert_eq!(at(State::Ready, false).mode(), Mode::Word);
        for s in [State::Connecting, State::Opening, State::Listening, State::Thinking, State::Speaking] {
            assert_eq!(at(s, false).mode(), Mode::Off, "{s:?}");
        }
    }

    #[test]
    fn dead_socket_ends_session() {
        for s in [State::Opening, State::Listening, State::Thinking, State::Speaking] {
            let mut m = at(s, false);
            m.on(Failed);
            assert_eq!((m.state, m.error), (State::Ready, true), "from {s:?}");
        }
    }

    #[test]
    fn wake_and_press_ignored_unless_ready() {
        for s in [State::Connecting, State::Opening, State::Listening, State::Thinking, State::Speaking] {
            for e in [Woke, Pressed] {
                let mut m = at(s, false);
                m.on(e);
                assert_eq!(m.state, s, "{e:?} in {s:?}");
            }
        }
    }

    #[test]
    fn wifi_down_from_session() {
        for s in SESSION {
            let mut m = at(s, false);
            m.on(WifiDown);
            assert_eq!((m.state, m.error), (State::Connecting, true));
            assert!(!m.in_session());
        }
    }

    #[test]
    fn good_open_clears_error() {
        let mut m = at(State::Ready, true);
        m.on(Woke);
        assert!(m.error, "still lit while opening");
        m.on(Opened);
        assert!(!m.error);
    }

    #[test]
    fn server_events_ignored_outside_session() {
        for e in [ServerListening, ServerThinking, ServerSpeaking, Closed] {
            let mut m = at(State::Ready, false);
            m.on(e);
            assert_eq!(m.state, State::Ready);
        }
    }

    #[test]
    fn leds_per_state() {
        let l = |s| at(s, false).leds();
        assert!(l(State::Ready).ready);
        assert!(l(State::Opening).recording && l(State::Listening).recording);
        assert!(l(State::Thinking).processing && !l(State::Thinking).recording);
        assert!(l(State::Speaking).playing && !l(State::Speaking).recording);
        assert!(l(State::Updating).processing && l(State::Updating).playing && !l(State::Updating).ready);
    }

    #[test]
    fn ota_updating_pauses_wake_and_recovers_on_failure() {
        let mut m = at(State::Ready, false);
        m.on(OtaStart);
        assert_eq!((m.state, m.error), (State::Updating, false));
        assert_eq!(m.mode(), Mode::Off);
        assert!(!m.capturing());
        assert!(!m.in_session());

        for e in [Woke, Pressed] {
            m.on(e);
            assert_eq!(m.state, State::Updating, "{e:?} during Updating");
        }

        m.on(OtaFailed);
        assert_eq!((m.state, m.error), (State::Ready, true));

        // OtaStart ignored outside Ready
        let mut busy = at(State::Listening, false);
        busy.on(OtaStart);
        assert_eq!(busy.state, State::Listening);
    }

    #[test]
    fn alerting_keeps_wake_word_on_and_dismisses_on_woke_or_boot() {
        let mut m = at(State::Ready, false);
        m.on(AlertStart);
        assert_eq!((m.state, m.error), (State::Alerting, false));
        assert_eq!(m.mode(), Mode::Word);
        assert!(!m.capturing());
        assert!(!m.in_session());
        assert!(m.leds().recording && m.leds().playing && !m.leds().ready);

        // "Okay Nabu" immediately stops the alert and returns to Ready
        m.on(Woke);
        assert_eq!((m.state, m.error), (State::Ready, false));

        // BOOT press also immediately stops the alert
        m.on(AlertStart);
        m.on(Pressed);
        assert_eq!((m.state, m.error), (State::Ready, false));

        // Server close ends cleanly; failure sets error LED
        m.on(AlertStart);
        m.on(Closed);
        assert_eq!((m.state, m.error), (State::Ready, false));
        m.on(AlertStart);
        m.on(Failed);
        assert_eq!((m.state, m.error), (State::Ready, true));

        // AlertStart ignored while in a conversation
        let mut busy = at(State::Speaking, false);
        busy.on(AlertStart);
        assert_eq!(busy.state, State::Speaking);
    }
}
