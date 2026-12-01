import http.client
import io
import os
import tempfile
import threading
import unittest
import wave

from stub import make_server


def wav_of(frames, rate=16000, channels=1):
    f = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    with wave.open(f.name, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frames)
    return f.name


class StubTest(unittest.TestCase):
    def start(self, save_dir=None, reply=None):
        srv = make_server(0, save_dir, reply)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def post(self, path="/turn", body=None, chunks=None, save_dir=None, reply=None):
        port = self.start(save_dir, reply)
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        if chunks is not None:
            c.request("POST", path, body=iter(chunks), encode_chunked=True,
                      headers={"Transfer-Encoding": "chunked"})
        else:
            c.request("POST", path, body=body)
        r = c.getresponse()
        return r.status, r.read()

    def test_echo_chunked(self):
        self.assertEqual(self.post(chunks=[b"\x01\x00", b"\x02\x00\x03", b"\x00"]),
                         (200, b"\x01\x00\x02\x00\x03\x00"))

    def test_echo_content_length(self):
        self.assertEqual(self.post(body=b"\x05\x00"), (200, b"\x05\x00"))

    def test_empty_body(self):
        self.assertEqual(self.post(chunks=[]), (200, b""))

    def test_wrong_path_404(self):
        self.assertEqual(self.post(path="/nope", body=b"")[0], 404)

    def test_reply_file(self):
        self.assertEqual(self.post(body=b"\x00\x00", reply=wav_of(b"\x07\x00\x08\x00")),
                         (200, b"\x07\x00\x08\x00"))

    def test_save_writes_wav(self):
        d = tempfile.mkdtemp()
        self.post(body=b"\x01\x00\x02\x00", save_dir=d)
        files = os.listdir(d)
        self.assertEqual(len(files), 1)
        with wave.open(os.path.join(d, files[0])) as w:
            self.assertEqual((w.getframerate(), w.getnchannels(), w.getsampwidth()), (16000, 1, 2))
            self.assertEqual(w.readframes(10), b"\x01\x00\x02\x00")

    def test_no_save_by_default(self):
        d = tempfile.mkdtemp()
        cwd = os.getcwd()
        os.chdir(d)
        try:
            self.post(body=b"\x01\x00")
        finally:
            os.chdir(cwd)
        self.assertEqual(os.listdir(d), [])

    def test_reply_wav_wrong_format_rejected(self):
        with self.assertRaises(ValueError):
            make_server(0, None, wav_of(b"\x00\x00", rate=44100))
        with self.assertRaises(ValueError):
            make_server(0, None, wav_of(b"\x00\x00\x00\x00", channels=2))


if __name__ == "__main__":
    unittest.main()
