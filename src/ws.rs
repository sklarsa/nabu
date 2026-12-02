//! Client side of the session API (docs/api.md): a minimal RFC 6455 WebSocket client. No
//! allocation. LAN only, so: the handshake checks for `101` but not `Sec-WebSocket-Accept`, and
//! frames are masked with a zero key (legal framing; the mask only matters through proxies).

/// Any fixed key does: the server's accept value is not checked (see the module doc).
const KEY: &str = "dGhlIHNhbXBsZSBub25jZQ==";
const HEAD_MAX: usize = 512;
const CONTROL_MAX: usize = 125;

#[derive(Debug, PartialEq, Eq, Clone, Copy)]
pub enum WsError {
    /// Not a `101` reply, or headers too long.
    Handshake,
    /// A frame this client doesn't accept: masked, fragmented, reserved opcode, or a
    /// text/control frame over 125 bytes.
    Protocol,
}

#[derive(Debug, PartialEq, Eq, Clone, Copy)]
pub enum Op {
    Binary = 2,
    Close = 8,
    Ping = 9,
    Pong = 10,
}

/// One message (or, for Binary, the next piece of one) from the server.
#[derive(Debug, PartialEq, Eq)]
pub enum Msg<'a> {
    Binary(&'a [u8]),
    Text(&'a [u8]),
    Ping(&'a [u8]),
    Close,
}

/// Writes the upgrade request into `out`; returns its length. Panics if `out` is too small.
pub fn handshake_request(host_port: &str, path: &str, out: &mut [u8]) -> usize {
    let mut n = 0;
    for part in [
        "GET ", path, " HTTP/1.1\r\nHost: ", host_port,
        "\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\n\
         Sec-WebSocket-Key: ", KEY, "\r\n\r\n",
    ] {
        out[n..n + part.len()].copy_from_slice(part.as_bytes());
        n += part.len();
    }
    n
}

/// `resp` = bytes received so far. Ok(Some(len)) once the reply headers (len bytes, frames
/// follow) say `101`; Ok(None) while they are incomplete.
pub fn check_handshake(resp: &[u8]) -> Result<Option<usize>, WsError> {
    let Some(end) = resp.windows(4).position(|w| w == b"\r\n\r\n") else {
        return if resp.len() > HEAD_MAX { Err(WsError::Handshake) } else { Ok(None) };
    };
    if resp.starts_with(b"HTTP/1.1 101") { Ok(Some(end + 4)) } else { Err(WsError::Handshake) }
}

/// Header of a final, masked (zero key) client frame carrying `len` payload bytes.
pub fn frame_header(op: Op, len: usize, out: &mut [u8; 14]) -> usize {
    out[0] = 0x80 | op as u8;
    let n = if len < 126 {
        out[1] = 0x80 | len as u8;
        2
    } else if len <= u16::MAX as usize {
        out[1] = 0x80 | 126;
        out[2..4].copy_from_slice(&(len as u16).to_be_bytes());
        4
    } else {
        out[1] = 0x80 | 127;
        out[2..10].copy_from_slice(&(len as u64).to_be_bytes());
        10
    };
    out[n..n + 4].fill(0);
    n + 4
}

/// Incremental reader of server frames. Binary payloads are handed over as they arrive; text
/// and control payloads (≤ 125 bytes) whole.
pub struct Parser {
    head: [u8; 10],
    have: usize,
    /// Some((opcode, bytes left)) while inside a payload.
    body: Option<(u8, u64)>,
    ctl: [u8; CONTROL_MAX],
    ctl_len: usize,
}

impl Default for Parser {
    fn default() -> Self {
        Self::new()
    }
}

impl Parser {
    pub const fn new() -> Self {
        Parser { head: [0; 10], have: 0, body: None, ctl: [0; CONTROL_MAX], ctl_len: 0 }
    }

    pub fn feed(&mut self, mut data: &[u8], mut out: impl FnMut(Msg)) -> Result<(), WsError> {
        loop {
            if let Some((op, left)) = self.body {
                let take = (left.min(data.len() as u64)) as usize;
                let (piece, rest) = data.split_at(take);
                data = rest;
                if op == 2 {
                    if take > 0 {
                        out(Msg::Binary(piece));
                    }
                } else {
                    self.ctl[self.ctl_len..self.ctl_len + take].copy_from_slice(piece);
                    self.ctl_len += take;
                }
                let left = left - take as u64;
                if left > 0 {
                    self.body = Some((op, left));
                    return Ok(());
                }
                self.body = None;
                let c = &self.ctl[..self.ctl_len];
                match op {
                    1 => out(Msg::Text(c)),
                    8 => out(Msg::Close),
                    9 => out(Msg::Ping(c)),
                    _ => {} // binary done, pong ignored
                }
                self.ctl_len = 0;
            }
            if data.is_empty() {
                return Ok(());
            }
            // header: 2 bytes, then 0, 2 or 8 bytes of extended length (server frames are unmasked)
            let need = match self.have {
                0 | 1 => 2,
                _ => match self.head[1] & 0x7f {
                    126 => 4,
                    127 => 10,
                    _ => 2,
                },
            };
            let take = (need - self.have).min(data.len());
            self.head[self.have..self.have + take].copy_from_slice(&data[..take]);
            self.have += take;
            data = &data[take..];
            let complete = self.have >= 2 && self.have == match self.head[1] & 0x7f {
                126 => 4,
                127 => 10,
                _ => 2,
            };
            if !complete {
                continue;
            }
            let (b0, b1) = (self.head[0], self.head[1]);
            let op = b0 & 0x0f;
            let len = match b1 & 0x7f {
                126 => u16::from_be_bytes([self.head[2], self.head[3]]) as u64,
                127 => u64::from_be_bytes(self.head[2..10].try_into().unwrap()),
                l => l as u64,
            };
            self.have = 0;
            let fin = b0 & 0x80 != 0;
            let ok_op = matches!(op, 1 | 2 | 8 | 9 | 10);
            if !fin || b0 & 0x70 != 0 || b1 & 0x80 != 0 || !ok_op || (op != 2 && len > CONTROL_MAX as u64) {
                return Err(WsError::Protocol);
            }
            self.body = Some((op, len));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn frames(data: &[u8], piece: usize) -> Vec<(u8, Vec<u8>)> {
        let mut p = Parser::new();
        let mut got: Vec<(u8, Vec<u8>)> = Vec::new();
        for c in data.chunks(piece) {
            p.feed(c, |m| {
                let (op, d) = match m {
                    Msg::Binary(d) => (2, d),
                    Msg::Text(d) => (1, d),
                    Msg::Ping(d) => (9, d),
                    Msg::Close => (8, &[][..]),
                };
                match got.last_mut() {
                    Some((o, v)) if *o == 2 && op == 2 => v.extend_from_slice(d),
                    _ => got.push((op, d.to_vec())),
                }
            })
            .unwrap();
        }
        got
    }

    #[test]
    fn handshake_request_has_upgrade_headers() {
        let mut out = [0u8; 256];
        let n = handshake_request("192.168.7.73:8080", "/session", &mut out);
        let s = core::str::from_utf8(&out[..n]).unwrap();
        assert!(s.starts_with("GET /session HTTP/1.1\r\nHost: 192.168.7.73:8080\r\n"));
        for h in ["Upgrade: websocket\r\n", "Connection: Upgrade\r\n", "Sec-WebSocket-Version: 13\r\n",
                  "Sec-WebSocket-Key: "] {
            assert!(s.contains(h), "{h}");
        }
        assert!(s.ends_with("\r\n\r\n"));
    }

    #[test]
    fn handshake_101_returns_header_length() {
        let r = b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n\r\n\x81\x02hi";
        assert_eq!(check_handshake(r), Ok(Some(r.len() - 4)));
    }

    #[test]
    fn handshake_incomplete_needs_more() {
        assert_eq!(check_handshake(b"HTTP/1.1 101 Switching"), Ok(None));
    }

    #[test]
    fn handshake_rejects_other_status() {
        assert_eq!(check_handshake(b"HTTP/1.1 404 Not Found\r\n\r\n"), Err(WsError::Handshake));
    }

    #[test]
    fn client_frames_are_masked() {
        let hdr = |op, len| {
            let mut h = [0u8; 14];
            let n = frame_header(op, len, &mut h);
            h[..n].to_vec()
        };
        assert_eq!(hdr(Op::Binary, 5), [0x82, 0x85, 0, 0, 0, 0]);
        assert_eq!(hdr(Op::Binary, 300), [0x82, 0xfe, 1, 44, 0, 0, 0, 0]);
        assert_eq!(hdr(Op::Pong, 0), [0x8a, 0x80, 0, 0, 0, 0]);
        assert_eq!(hdr(Op::Ping, 0), [0x89, 0x80, 0, 0, 0, 0]);
        assert_eq!(hdr(Op::Close, 0), [0x88, 0x80, 0, 0, 0, 0]);
    }

    #[test]
    fn parser_binary_split_across_feeds() {
        let data = [&[0x82u8, 6][..], b"abcdef"].concat();
        for piece in 1..=data.len() {
            assert_eq!(frames(&data, piece), [(2, b"abcdef".to_vec())], "piece {piece}");
        }
    }

    #[test]
    fn parser_text_event() {
        let data = [&[0x81u8, 20][..], br#"{"type":"listening"}"#].concat();
        assert_eq!(frames(&data, 3), [(1, br#"{"type":"listening"}"#.to_vec())]);
    }

    #[test]
    fn parser_ping() {
        assert_eq!(frames(&[0x89, 2, b'h', b'i'], 1), [(9, b"hi".to_vec())]);
    }

    #[test]
    fn parser_close() {
        assert_eq!(frames(&[0x88, 2, 3, 0xe8], 4), [(8, vec![])]);
    }

    #[test]
    fn parser_126_length() {
        let body: Vec<u8> = (0..300u16).map(|i| i as u8).collect();
        let data = [&[0x82u8, 126, 1, 44][..], &body].concat();
        assert_eq!(frames(&data, 7), [(2, body)]);
    }

    #[test]
    fn parser_frames_back_to_back() {
        let data = [&[0x82u8, 2, 1, 2, 0x81, 1, b'x', 0x82, 1, 3][..]].concat();
        assert_eq!(frames(&data, 64), [(2, vec![1, 2]), (1, b"x".to_vec()), (2, vec![3])]);
    }

    #[test]
    fn parser_rejects_masked_and_fragmented() {
        let mut p = Parser::new();
        assert_eq!(p.feed(&[0x82, 0x81, 0, 0, 0, 0, 1], |_| {}), Err(WsError::Protocol));
        let mut p = Parser::new();
        assert_eq!(p.feed(&[0x02, 1, 1], |_| {}), Err(WsError::Protocol));
    }

    #[test]
    fn parser_rejects_oversized_control() {
        let mut p = Parser::new();
        let data = [&[0x81u8, 126, 0, 200][..], &[b'x'; 200]].concat();
        assert_eq!(p.feed(&data, |_| {}), Err(WsError::Protocol));
    }
}
