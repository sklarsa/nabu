# Turn API

The only contract between a odysseus device and its server. Anything that implements it can be the
server. It runs on the home LAN: no TLS, no auth.

## Request

One HTTP/1.1 request per turn, sent while the button is held:

```
POST /turn HTTP/1.1
Host: <server>
Content-Type: application/octet-stream
Transfer-Encoding: chunked

<raw audio, chunked, until the button is released or 30 s pass>
```

The body is chunked because its length is unknown while recording. Servers must also accept
`Content-Length` bodies (handy with curl). An empty body is a valid turn.

## Response

```
HTTP/1.1 200 OK
Content-Type: application/octet-stream
Transfer-Encoding: chunked   (or Content-Length, or close-delimited)

<raw reply audio>
```

- The server answers after the request body ends. It may stream the reply.
- An empty `200` body is a valid turn with nothing to say.
- Any other status, a refused connection, or a timeout is a failed turn (device: Error LED).
  Device timeouts: connect 3 s, first reply byte 30 s, reply stalled 5 s.

## Audio

Both directions: **16 kHz, signed 16-bit little-endian, mono, no header.** Fixed; no negotiation.

## Try it

```sh
# 3 s of a WAV as raw audio: ffmpeg -i in.wav -f s16le -ar 16000 -ac 1 in.raw
curl -H 'Transfer-Encoding: chunked' --data-binary @in.raw http://HOST:8080/turn > out.raw
ffplay -f s16le -ar 16000 -ac 1 out.raw   # or: aplay -f S16_LE -r 16000 -c 1 out.raw
```
