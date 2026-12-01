//! Turning a model's per-step probabilities into events: the wake word (mean of the last
//! `window` above the cutoff) and speech start/end (same rule, plus a hangover for the end).

const MAX_WINDOW: usize = 8;

/// The last `window` probabilities and their sum.
struct Window {
    vals: [u8; MAX_WINDOW],
    len: usize,
    filled: usize,
    at: usize,
    sum: u32,
}

impl Window {
    fn new(len: usize) -> Self {
        assert!(len > 0 && len <= MAX_WINDOW);
        Window { vals: [0; MAX_WINDOW], len, filled: 0, at: 0, sum: 0 }
    }

    fn clear(&mut self) {
        *self = Window::new(self.len);
    }

    /// Adds `p`; true when the window is full and its mean is above `cutoff`.
    fn push(&mut self, p: u8, cutoff: f32) -> bool {
        if self.filled == self.len {
            self.sum -= self.vals[self.at] as u32;
        } else {
            self.filled += 1;
        }
        self.vals[self.at] = p;
        self.sum += p as u32;
        self.at = (self.at + 1) % self.len;
        self.filled == self.len && self.sum as f32 / (self.len as f32 * 256.0) > cutoff
    }
}

/// Wake word: fires when the mean of the last `window` steps is above `cutoff`, then ignores
/// `refractory` steps and starts a fresh window. Ignores the first `warmup` steps after a reset.
pub struct Detector {
    cutoff: f32,
    win: Window,
    refractory: usize,
    warmup: usize,
    skip: usize,
}

impl Detector {
    pub fn new(cutoff: f32, window: usize, refractory: usize, warmup: usize) -> Self {
        Detector { cutoff, win: Window::new(window), refractory, warmup, skip: warmup }
    }

    pub fn reset(&mut self) {
        self.win.clear();
        self.skip = self.warmup;
    }

    pub fn push(&mut self, p: u8) -> bool {
        if self.skip > 0 {
            self.skip -= 1;
            return false;
        }
        if self.win.push(p, self.cutoff) {
            self.win.clear();
            self.skip = self.refractory;
            return true;
        }
        false
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn feed(d: &mut Detector, p: u8, n: usize) -> Vec<bool> {
        (0..n).map(|_| d.push(p)).collect()
    }

    #[test]
    fn fires_above_cutoff() {
        let mut d = Detector::new(0.5, 5, 0, 0);
        assert_eq!(feed(&mut d, 200, 5), [false, false, false, false, true]);
    }

    #[test]
    fn does_not_fire_at_cutoff() {
        let mut d = Detector::new(0.5, 5, 0, 0);
        assert!(!feed(&mut d, 128, 20).contains(&true)); // mean exactly 0.5
    }

    #[test]
    fn refractory_suppresses() {
        let mut d = Detector::new(0.5, 5, 10, 0);
        assert!(feed(&mut d, 255, 5)[4]);
        let after = feed(&mut d, 255, 15);
        assert_eq!(after.iter().position(|&f| f), Some(14)); // 10 ignored, then a fresh window
    }

    #[test]
    fn detector_warms_up_after_reset() {
        let mut d = Detector::new(0.5, 5, 0, 20);
        assert_eq!(feed(&mut d, 255, 25).iter().position(|&f| f), Some(24));
        d.reset();
        assert_eq!(feed(&mut d, 255, 25).iter().position(|&f| f), Some(24));
    }
}
