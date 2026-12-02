//! Debug telemetry (only built in with ODYSSEUS_TELEMETRY): 20 ms windows of supply voltage,
//! playback and mic stats, sent to QuestDB as line protocol. For chasing speaker crackle:
//! `out_jump` is the biggest sample-to-sample step in what was played (a click in the data),
//! `mic_jump` the same in what the mic heard (a click in the air).

use core::fmt::Write;

/// Peak and biggest step of a s16le mono stream; the last sample carries across windows.
#[derive(Clone, Copy, Default)]
pub struct Peaks {
    last: i16,
    pub peak: u16,
    pub jump: u16,
}

impl Peaks {
    pub fn feed(&mut self, pcm: &[u8]) {
        for c in pcm.chunks_exact(2) {
            let s = i16::from_le_bytes([c[0], c[1]]);
            self.peak = self.peak.max(s.unsigned_abs());
            self.jump = self.jump.max((s as i32 - self.last as i32).unsigned_abs().min(u16::MAX as u32) as u16);
            self.last = s;
        }
    }
}

#[derive(Clone, Copy)]
pub struct Window {
    pub vbus_min: u16,
    pub vbus_max: u16,
    vbus_sum: u32,
    vbus_n: u32,
    /// Fewest bytes queued for the amp while it played; None if it didn't.
    pub dma_min: Option<u32>,
    pub rx: u32,
    pub underruns: u16,
    pub out: Peaks,
    pub mic: Peaks,
    /// Self-test round playing in this window (0: none).
    pub round: u32,
}

impl Default for Window {
    fn default() -> Self {
        Self::new()
    }
}

impl Window {
    pub const fn new() -> Self {
        Window {
            vbus_min: u16::MAX,
            vbus_max: 0,
            vbus_sum: 0,
            vbus_n: 0,
            dma_min: None,
            rx: 0,
            underruns: 0,
            out: Peaks { last: 0, peak: 0, jump: 0 },
            mic: Peaks { last: 0, peak: 0, jump: 0 },
            round: 0,
        }
    }

    pub fn vbus(&mut self, mv: u16) {
        self.vbus_min = self.vbus_min.min(mv);
        self.vbus_max = self.vbus_max.max(mv);
        self.vbus_sum += mv as u32;
        self.vbus_n += 1;
    }

    pub fn dma(&mut self, queued: u32) {
        self.dma_min = Some(self.dma_min.map_or(queued, |m| m.min(queued)));
    }

    /// This window's stats; starts the next one (keeping the streams' last samples).
    pub fn take(&mut self) -> Window {
        let w = *self;
        *self = Window::new();
        self.out.last = w.out.last;
        self.mic.last = w.mic.last;
        w
    }

    /// One line-protocol row (table `odysseus`). Returns bytes written, 0 if `out` is too small.
    pub fn line(&self, state: impl core::fmt::Debug, ts_ns: u64, out: &mut [u8]) -> usize {
        let mut w = Buf { out, n: 0 };
        let mut row = || -> core::fmt::Result {
            write!(w, "odysseus,state={state:?} rx={}i,underruns={}i,out_peak={}i,out_jump={}i,mic_peak={}i,mic_jump={}i",
                   self.rx, self.underruns, self.out.peak, self.out.jump, self.mic.peak, self.mic.jump)?;
            if let Some(avg) = self.vbus_sum.checked_div(self.vbus_n) {
                write!(w, ",vbus_min={}i,vbus_max={}i,vbus_avg={avg}i", self.vbus_min, self.vbus_max)?;
            }
            if let Some(d) = self.dma_min {
                write!(w, ",dma_min={d}i")?;
            }
            if self.round > 0 {
                write!(w, ",round={}i", self.round)?;
            }
            writeln!(w, " {ts_ns}")
        };
        if row().is_ok() { w.n } else { 0 }
    }
}

/// QuestDB's clock, in µs, from the reply to `/exec?query=select systimestamp()::long`.
pub fn parse_clock(reply: &[u8]) -> Option<u64> {
    let key = b"\"dataset\":[[";
    let at = reply.windows(key.len()).position(|w| w == key)? + key.len();
    let digits = reply[at..].iter().take_while(|b| b.is_ascii_digit()).count();
    core::str::from_utf8(&reply[at..at + digits]).ok()?.parse().ok()
}

struct Buf<'a> {
    out: &'a mut [u8],
    n: usize,
}

impl Write for Buf<'_> {
    fn write_str(&mut self, s: &str) -> core::fmt::Result {
        let end = self.n + s.len();
        if end > self.out.len() {
            return Err(core::fmt::Error);
        }
        self.out[self.n..end].copy_from_slice(s.as_bytes());
        self.n = end;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::state::State;

    fn pcm(s: &[i16]) -> Vec<u8> {
        s.iter().flat_map(|v| v.to_le_bytes()).collect()
    }

    #[test]
    fn peaks_track_jump_across_feeds() {
        let mut p = Peaks::default();
        p.feed(&pcm(&[100, 200]));
        p.feed(&pcm(&[-300]));
        assert_eq!((p.peak, p.jump), (300, 500));
        p.feed(&pcm(&[i16::MAX, i16::MIN]));
        assert_eq!(p.jump, u16::MAX);
    }

    #[test]
    fn take_resets_stats_keeps_last_sample() {
        let mut w = Window::new();
        w.out.feed(&pcm(&[1000]));
        w.rx = 5;
        let first = w.take();
        assert_eq!((first.rx, first.out.jump), (5, 1000));
        w.out.feed(&pcm(&[1010]));
        assert_eq!((w.rx, w.out.jump, w.out.peak), (0, 10, 1010));
    }

    #[test]
    fn line_has_optional_fields_only_when_measured() {
        let mut w = Window::new();
        let mut out = [0u8; 256];
        let n = w.line(State::Ready, 7, &mut out);
        assert_eq!(&out[..n], b"odysseus,state=Ready rx=0i,underruns=0i,out_peak=0i,out_jump=0i,mic_peak=0i,mic_jump=0i 7\n");
        w.vbus(5000);
        w.vbus(4900);
        w.dma(9000);
        w.dma(8000);
        let n = w.line(State::Speaking, 7, &mut out);
        let s = core::str::from_utf8(&out[..n]).unwrap();
        assert!(s.ends_with(",vbus_min=4900i,vbus_max=5000i,vbus_avg=4950i,dma_min=8000i 7\n"), "{s}");
        assert_eq!(w.line(State::Speaking, 7, &mut out[..20]), 0);
    }

    #[test]
    fn line_tags_self_test_round() {
        let mut w = Window::new();
        w.round = 3;
        let mut out = [0u8; 256];
        let n = w.line(State::Ready, 7, &mut out);
        assert!(core::str::from_utf8(&out[..n]).unwrap().ends_with(",round=3i 7\n"));
    }

    #[test]
    fn clock_from_exec_reply() {
        let r = br#"{"query":"x","columns":[{"name":"t","type":"LONG"}],"timestamp":-1,"dataset":[[1796172433373452]],"count":1}"#;
        assert_eq!(parse_clock(r), Some(1796172433373452));
        assert_eq!(parse_clock(b"HTTP/1.1 500"), None);
    }
}
