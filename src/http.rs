//! HTTP/1.1 client side of the turn API (docs/api.md): the request head, chunked request
//! framing, and an incremental response parser. No allocation.

/// Terminates a chunked request body.
pub const LAST_CHUNK: &[u8] = b"0\r\n\r\n";

const HEAD_MAX: usize = 512;

/// Writes the `POST /turn` request head into `out`; returns its length.
/// Panics if `out` is too small (the caller sizes it; the head is ~150 bytes).
pub fn request_head(host_port: &str, out: &mut [u8]) -> usize {
    let mut n = 0;
    for part in [
        "POST /turn HTTP/1.1\r\nHost: ",
        host_port,
        "\r\nContent-Type: application/octet-stream\r\nTransfer-Encoding: chunked\r\n\
         Connection: close\r\n\r\n",
    ] {
        out[n..n + part.len()].copy_from_slice(part.as_bytes());
        n += part.len();
    }
    n
}

/// Writes a chunk-size line (lowercase hex + CRLF); the caller then writes the data and CRLF.
pub fn chunk_header(len: usize, out: &mut [u8; 10]) -> usize {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let digits = if len == 0 { 1 } else { (usize::BITS - len.leading_zeros()).div_ceil(4) as usize };
    for i in 0..digits {
        out[i] = HEX[(len >> (4 * (digits - 1 - i))) & 0xf];
    }
    out[digits..digits + 2].copy_from_slice(b"\r\n");
    digits + 2
}

#[derive(Debug, PartialEq, Eq, Clone, Copy)]
pub enum HttpError {
    BadStatusLine,
    HeaderTooLong,
    BadChunk,
    NotOk(u16),
    /// The connection closed before a `Content-Length` or chunked body was complete.
    Truncated,
}

#[derive(Debug, PartialEq, Eq, Clone, Copy)]
pub struct Fed {
    pub consumed: usize,
    pub produced: usize,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Body {
    Head,
    Length(usize),
    UntilClose,
    ChunkSize,
    ChunkData(usize),
    ChunkCrlf,
    Trailer,
    Done,
}

/// Incremental response parser: feed it bytes as they arrive, get body bytes out.
pub struct Response {
    buf: [u8; HEAD_MAX],
    len: usize,
    status: Option<u16>,
    body: Body,
}

impl Default for Response {
    fn default() -> Self {
        Self::new()
    }
}

impl Response {
    pub fn new() -> Self {
        Response { buf: [0; HEAD_MAX], len: 0, status: None, body: Body::Head }
    }

    pub fn status(&self) -> Option<u16> {
        self.status
    }

    pub fn done(&self) -> bool {
        self.body == Body::Done
    }

    /// The peer closed the connection: ends a close-delimited body, else it's truncated.
    pub fn finish_eof(&mut self) -> Result<(), HttpError> {
        match self.body {
            Body::UntilClose | Body::Done => {
                self.body = Body::Done;
                Ok(())
            }
            _ => Err(HttpError::Truncated),
        }
    }

    /// Consumes bytes from `input`, writing body bytes into `out`. Stops when `out` is full,
    /// `input` is used up, or the response is done.
    pub fn feed(&mut self, input: &[u8], out: &mut [u8]) -> Result<Fed, HttpError> {
        let (mut i, mut o) = (0, 0);
        while i < input.len() {
            match self.body {
                Body::Head => {
                    if self.len == HEAD_MAX {
                        return Err(HttpError::HeaderTooLong);
                    }
                    self.buf[self.len] = input[i];
                    self.len += 1;
                    i += 1;
                    if self.buf[..self.len].ends_with(b"\r\n\r\n") {
                        self.body = self.parse_head()?;
                    }
                }
                Body::Length(left) | Body::ChunkData(left) => {
                    let n = left.min(input.len() - i).min(out.len() - o);
                    if n == 0 {
                        break; // out is full
                    }
                    out[o..o + n].copy_from_slice(&input[i..i + n]);
                    (i, o) = (i + n, o + n);
                    self.body = match (self.body, left - n) {
                        (Body::Length(_), 0) => Body::Done,
                        (Body::Length(_), l) => Body::Length(l),
                        (_, 0) => Body::ChunkCrlf,
                        (_, l) => Body::ChunkData(l),
                    };
                }
                Body::UntilClose => {
                    let n = (input.len() - i).min(out.len() - o);
                    if n == 0 {
                        break;
                    }
                    out[o..o + n].copy_from_slice(&input[i..i + n]);
                    (i, o) = (i + n, o + n);
                }
                Body::ChunkSize | Body::ChunkCrlf | Body::Trailer => {
                    if let Some(line) = self.line(input[i])? {
                        self.body = match (self.body, line) {
                            (Body::ChunkCrlf, 0) => Body::ChunkSize,
                            (Body::ChunkCrlf, _) => return Err(HttpError::BadChunk),
                            (Body::Trailer, 0) => Body::Done,
                            (Body::Trailer, _) => Body::Trailer,
                            _ => match parse_hex(&self.buf[..line]) {
                                Some(0) => Body::Trailer,
                                Some(n) => Body::ChunkData(n),
                                None => return Err(HttpError::BadChunk),
                            },
                        };
                        self.len = 0;
                    }
                    i += 1;
                }
                Body::Done => break,
            }
        }
        Ok(Fed { consumed: i, produced: o })
    }

    /// Accumulates one byte of a CRLF-terminated line; returns its length (sans CRLF) when complete.
    fn line(&mut self, b: u8) -> Result<Option<usize>, HttpError> {
        if self.len == HEAD_MAX {
            return Err(HttpError::BadChunk);
        }
        self.buf[self.len] = b;
        self.len += 1;
        Ok(if self.buf[..self.len].ends_with(b"\r\n") { Some(self.len - 2) } else { None })
    }

    fn parse_head(&mut self) -> Result<Body, HttpError> {
        let head = &self.buf[..self.len];
        let mut lines = head.split(|&b| b == b'\n').map(|l| l.strip_suffix(b"\r").unwrap_or(l));
        let status = lines
            .next()
            .filter(|l| l.starts_with(b"HTTP/1."))
            .and_then(|l| l.get(9..12))
            .and_then(|d| core::str::from_utf8(d).ok()?.parse::<u16>().ok())
            .ok_or(HttpError::BadStatusLine)?;
        self.status = Some(status);
        if status != 200 {
            return Err(HttpError::NotOk(status));
        }
        let mut body = Body::UntilClose;
        for l in lines {
            let Some(colon) = l.iter().position(|&b| b == b':') else { continue };
            let (name, value) = (&l[..colon], trim(&l[colon + 1..]));
            if name.eq_ignore_ascii_case(b"content-length") {
                let n = core::str::from_utf8(value).ok().and_then(|v| v.parse().ok());
                body = match n.ok_or(HttpError::BadStatusLine)? {
                    0 => Body::Done,
                    n => Body::Length(n),
                };
            } else if name.eq_ignore_ascii_case(b"transfer-encoding")
                && value.eq_ignore_ascii_case(b"chunked")
            {
                body = Body::ChunkSize;
                break; // chunked wins over Content-Length (RFC 9112 6.3)
            }
        }
        self.len = 0;
        Ok(body)
    }
}

fn trim(mut s: &[u8]) -> &[u8] {
    while let [b' ' | b'\t', rest @ ..] = s {
        s = rest;
    }
    while let [rest @ .., b' ' | b'\t'] = s {
        s = rest;
    }
    s
}

/// Chunk-size line: hex digits, optional `;extensions`.
fn parse_hex(line: &[u8]) -> Option<usize> {
    let digits = trim(line.split(|&b| b == b';').next()?);
    if digits.is_empty() || digits.len() > 8 {
        return None;
    }
    let mut n = 0usize;
    for &d in digits {
        n = n * 16 + (d as char).to_digit(16)? as usize;
    }
    Some(n)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parse(resp: &[u8], step: usize) -> Result<(Option<u16>, Vec<u8>, bool), HttpError> {
        let mut r = Response::new();
        let mut body = Vec::new();
        let mut out = [0u8; 64];
        for piece in resp.chunks(step) {
            let mut piece = piece;
            while !piece.is_empty() {
                let f = r.feed(piece, &mut out)?;
                body.extend_from_slice(&out[..f.produced]);
                piece = &piece[f.consumed..];
                if f.consumed == 0 && f.produced == 0 {
                    break;
                }
            }
        }
        Ok((r.status(), body, r.done()))
    }

    const CL: &[u8] = b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\nabcd";
    const CHUNKED: &[u8] =
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\nab\r\n3\r\ncde\r\n0\r\n\r\n";

    #[test]
    fn head_has_chunked_and_host() {
        let mut b = [0u8; 256];
        let n = request_head("10.0.0.5:8080", &mut b);
        let h = core::str::from_utf8(&b[..n]).unwrap();
        assert!(h.starts_with("POST /turn HTTP/1.1\r\n"));
        assert!(h.contains("Host: 10.0.0.5:8080\r\n"));
        assert!(h.contains("Transfer-Encoding: chunked\r\n"));
        assert!(h.contains("Content-Type: application/octet-stream\r\n"));
        assert!(h.ends_with("\r\n\r\n"));
    }

    #[test]
    fn chunk_header_hex() {
        let mut b = [0u8; 10];
        let n = chunk_header(1024, &mut b);
        assert_eq!(&b[..n], b"400\r\n");
        let n = chunk_header(0, &mut b);
        assert_eq!(&b[..n], b"0\r\n");
        let n = chunk_header(10, &mut b);
        assert_eq!(&b[..n], b"a\r\n");
        assert_eq!(LAST_CHUNK, b"0\r\n\r\n");
    }

    #[test]
    fn content_length_body() {
        assert_eq!(parse(CL, 1000).unwrap(), (Some(200), b"abcd".to_vec(), true));
    }

    #[test]
    fn chunked_body() {
        assert_eq!(parse(CHUNKED, 1000).unwrap(), (Some(200), b"abcde".to_vec(), true));
    }

    #[test]
    fn fed_one_byte_at_a_time() {
        assert_eq!(parse(CL, 1).unwrap(), (Some(200), b"abcd".to_vec(), true));
        assert_eq!(parse(CHUNKED, 1).unwrap(), (Some(200), b"abcde".to_vec(), true));
    }

    #[test]
    fn odd_bytes_across_chunks() {
        let r = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n1\r\nd\r\n0\r\n\r\n";
        assert_eq!(parse(r, 5).unwrap(), (Some(200), b"abcd".to_vec(), true));
    }

    #[test]
    fn non_200_is_error() {
        let r = b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 0\r\n\r\n";
        assert_eq!(parse(r, 1000), Err(HttpError::NotOk(500)));
    }

    #[test]
    fn empty_200() {
        let r = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n";
        assert_eq!(parse(r, 1000).unwrap(), (Some(200), vec![], true));
    }

    #[test]
    fn close_delimited_body() {
        let mut r = Response::new();
        let mut out = [0u8; 64];
        let resp = b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\nxyz";
        let f = r.feed(resp, &mut out).unwrap();
        assert_eq!(f.consumed, resp.len());
        assert_eq!(&out[..f.produced], b"xyz");
        assert!(!r.done());
        r.finish_eof().unwrap();
        assert!(r.done());
    }

    #[test]
    fn eof_mid_length_body_is_error() {
        let mut r = Response::new();
        let mut out = [0u8; 64];
        r.feed(b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\nab", &mut out).unwrap();
        assert_eq!(r.finish_eof(), Err(HttpError::Truncated));
    }

    #[test]
    fn header_case_insensitive() {
        let r = b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\n\r\nhi";
        assert_eq!(parse(r, 1000).unwrap(), (Some(200), b"hi".to_vec(), true));
    }

    #[test]
    fn small_out_buffer_backpressure() {
        let mut r = Response::new();
        let mut out = [0u8; 1];
        let f = r.feed(CL, &mut out).unwrap();
        assert_eq!(f.produced, 1);
        assert!(f.consumed < CL.len());
    }

    #[test]
    fn header_too_long() {
        let mut resp = b"HTTP/1.1 200 OK\r\nX: ".to_vec();
        resp.extend(std::iter::repeat_n(b'a', 600));
        assert_eq!(parse(&resp, 1000), Err(HttpError::HeaderTooLong));
    }

    #[test]
    fn bad_status_line() {
        assert_eq!(parse(b"garbage\r\n\r\n", 1000), Err(HttpError::BadStatusLine));
    }

    #[test]
    fn bad_chunk_size() {
        let r = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\n";
        assert_eq!(parse(r, 1000), Err(HttpError::BadChunk));
    }
}
