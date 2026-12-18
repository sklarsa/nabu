//! Pure `no_std` OTA helpers: HTTP response head parsing, manifest parsing, hex encoding,
//! and ESP-IDF app image header validation. Tested on the host by `just test`.

/// Parsed `/ota/manifest` payload from the server.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Manifest {
    /// Expected ESP-IDF validation SHA-256 digest of the firmware image.
    pub sha256: [u8; 32],
    /// Expected image size in bytes.
    pub size: u32,
}

/// Parsed HTTP/1.1 response head.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct HttpHead {
    pub status: u16,
    pub content_length: Option<usize>,
    /// Byte offset where the response body starts (immediately after `\r\n\r\n`).
    pub body_offset: usize,
}

/// Formats `GET {path} HTTP/1.1` with `Host` and `Connection: close` into `out`.
pub fn get_request(host: &str, path: &str, out: &mut [u8]) -> Option<usize> {
    let parts: [&[u8]; 5] = [
        b"GET ",
        path.as_bytes(),
        b" HTTP/1.1\r\nHost: ",
        host.as_bytes(),
        b"\r\nConnection: close\r\n\r\n",
    ];
    let total: usize = parts.iter().map(|p| p.len()).sum();
    if total > out.len() {
        return None;
    }
    let mut n = 0;
    for p in parts {
        out[n..n + p.len()].copy_from_slice(p);
        n += p.len();
    }
    Some(n)
}

/// Parses an HTTP response head once `\r\n\r\n` has arrived. Returns `None` while incomplete
/// or malformed.
pub fn parse_http_head(buf: &[u8]) -> Option<HttpHead> {
    let end = buf.windows(4).position(|w| w == b"\r\n\r\n")?;
    let head = &buf[..end];
    let first_end = head.windows(2).position(|w| w == b"\r\n").unwrap_or(head.len());
    let status_line = &head[..first_end];
    if !status_line.starts_with(b"HTTP/1.") {
        return None;
    }
    let sp = status_line.iter().position(|&b| b == b' ')?;
    let code_bytes = status_line.get(sp + 1..sp + 4)?;
    let status = parse_u64(code_bytes)? as u16;

    let mut content_length = None;
    let mut rest = if first_end + 2 <= head.len() { &head[first_end + 2..] } else { &[] };
    while !rest.is_empty() {
        let line_end = rest.windows(2).position(|w| w == b"\r\n").unwrap_or(rest.len());
        let line = &rest[..line_end];
        if let Some(colon) = line.iter().position(|&b| b == b':') {
            let name = trim_ascii(&line[..colon]);
            if name.eq_ignore_ascii_case(b"content-length") {
                let val = trim_ascii(&line[colon + 1..]);
                content_length = Some(parse_u64(val)? as usize);
            }
        }
        rest = if line_end + 2 <= rest.len() { &rest[line_end + 2..] } else { &[] };
    }

    Some(HttpHead { status, content_length, body_offset: end + 4 })
}

/// Parses `{"sha256":"<64 hex>","size":<u32>}` (field order and whitespace flexible).
pub fn parse_manifest(body: &[u8]) -> Option<Manifest> {
    let sha_val = json_string_field(body, b"\"sha256\"")?;
    let sha256 = decode_hex_32(sha_val)?;
    let size = json_u32_field(body, b"\"size\"")?;
    if size == 0 {
        return None;
    }
    Some(Manifest { sha256, size })
}

/// Validates the 24-byte ESP-IDF application image header:
/// - byte 0 must be `0xE9` (ESP image magic)
/// - byte 23 must be `1` (SHA-256 validation digest appended)
pub fn validate_image_header(first_bytes: &[u8]) -> bool {
    first_bytes.len() >= 24 && first_bytes[0] == 0xE9 && first_bytes[23] == 1
}

/// Decodes 64 ASCII hex digits into 32 bytes.
pub fn decode_hex_32(hex: &[u8]) -> Option<[u8; 32]> {
    if hex.len() != 64 {
        return None;
    }
    let mut out = [0u8; 32];
    for (i, pair) in hex.chunks_exact(2).enumerate() {
        let hi = hex_nibble(pair[0])?;
        let lo = hex_nibble(pair[1])?;
        out[i] = (hi << 4) | lo;
    }
    Some(out)
}

/// Encodes 32 bytes into 64 lowercase ASCII hex digits.
pub fn encode_hex_32(bytes: &[u8; 32], out: &mut [u8; 64]) {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    for (i, &b) in bytes.iter().enumerate() {
        out[2 * i] = HEX[(b >> 4) as usize];
        out[2 * i + 1] = HEX[(b & 0x0F) as usize];
    }
}

fn hex_nibble(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

fn trim_ascii(mut s: &[u8]) -> &[u8] {
    while let Some(&b) = s.first() {
        if b.is_ascii_whitespace() {
            s = &s[1..];
        } else {
            break;
        }
    }
    while let Some(&b) = s.last() {
        if b.is_ascii_whitespace() {
            s = &s[..s.len() - 1];
        } else {
            break;
        }
    }
    s
}

fn parse_u64(s: &[u8]) -> Option<u64> {
    if s.is_empty() {
        return None;
    }
    let mut v: u64 = 0;
    for &b in s {
        if !b.is_ascii_digit() {
            return None;
        }
        v = v.checked_mul(10)?.checked_add((b - b'0') as u64)?;
    }
    Some(v)
}

fn after_json_colon<'a>(body: &'a [u8], key: &[u8]) -> Option<&'a [u8]> {
    let pos = body.windows(key.len()).position(|w| w == key)? + key.len();
    let rest = trim_ascii(&body[pos..]);
    let rest = rest.strip_prefix(b":")?;
    Some(trim_ascii(rest))
}

fn json_string_field<'a>(body: &'a [u8], key: &[u8]) -> Option<&'a [u8]> {
    let rest = after_json_colon(body, key)?.strip_prefix(b"\"")?;
    let end = rest.iter().position(|&b| b == b'"')?;
    Some(&rest[..end])
}

fn json_u32_field(body: &[u8], key: &[u8]) -> Option<u32> {
    let rest = after_json_colon(body, key)?;
    let len = rest.iter().take_while(|b| b.is_ascii_digit()).count();
    if len == 0 {
        return None;
    }
    u32::try_from(parse_u64(&rest[..len])?).ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn builds_http_get_request() {
        let mut buf = [0u8; 128];
        let n = get_request("192.168.7.10:8080", "/ota/manifest", &mut buf).unwrap();
        assert_eq!(
            &buf[..n],
            b"GET /ota/manifest HTTP/1.1\r\nHost: 192.168.7.10:8080\r\nConnection: close\r\n\r\n"
        );
        assert!(get_request("192.168.7.10:8080", "/ota/manifest", &mut buf[..10]).is_none());
    }

    #[test]
    fn parses_http_head_case_insensitive() {
        let raw = b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\nContent-Length: 92\r\n\r\n{}";
        let h = parse_http_head(raw).unwrap();
        assert_eq!(h.status, 200);
        assert_eq!(h.content_length, Some(92));
        assert_eq!(&raw[h.body_offset..], b"{}");

        let raw404 = b"HTTP/1.1 404 Not Found\r\ncontent-length: 0\r\n\r\n";
        let h404 = parse_http_head(raw404).unwrap();
        assert_eq!(h404.status, 404);
        assert_eq!(h404.content_length, Some(0));

        assert!(parse_http_head(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n").is_none());
    }

    #[test]
    fn parses_manifest_and_hex_roundtrip() {
        let sha_hex = b"3571342e63c7d6e412ed50de7fde03f1bc507385b544cf911f6ee37795752b8e";
        let body = br#"{"size": 610912, "sha256": "3571342e63c7d6e412ed50de7fde03f1bc507385b544cf911f6ee37795752b8e"}"#;
        let m = parse_manifest(body).unwrap();
        assert_eq!(m.size, 610_912);
        let mut encoded = [0u8; 64];
        encode_hex_32(&m.sha256, &mut encoded);
        assert_eq!(&encoded, sha_hex);

        // Rejects zero size or bad hex
        assert!(parse_manifest(br#"{"sha256":"3571342e63c7d6e412ed50de7fde03f1bc507385b544cf911f6ee37795752b8e","size":0}"#).is_none());
        assert!(parse_manifest(br#"{"sha256":"short","size":100}"#).is_none());
    }

    #[test]
    fn validates_esp_image_header() {
        let mut hdr = [0u8; 24];
        hdr[0] = 0xE9;
        hdr[23] = 1;
        assert!(validate_image_header(&hdr));

        hdr[23] = 0;
        assert!(!validate_image_header(&hdr));

        hdr[0] = 0x00;
        hdr[23] = 1;
        assert!(!validate_image_header(&hdr));
        assert!(!validate_image_header(&hdr[..10]));
    }
}
