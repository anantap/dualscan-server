"""Exports over HTTP, with a simulated scanner: python3 -m unittest discover tests"""
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zipfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "server"))

from dualscan.controller import Controller      # noqa: E402
from dualscan.scanner import SimulatedScanner   # noqa: E402
from dualscan.web import serve                  # noqa: E402

ANALYSIS = {"lo": [0.2, 0.5, 0.8], "hi": [1.5, 1.8, 2.1]}


def wait(check, seconds=30):
    end = time.time() + seconds
    while not check():
        if time.time() > end:
            raise TimeoutError
        time.sleep(0.02)


class Exports(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.c = Controller(lambda: SimulatedScanner(0.01), self.dir.name)
        threading.Thread(target=self.c.run, daemon=True).start()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        threading.Thread(target=serve, args=(self.c, os.path.join(ROOT, "web"), "127.0.0.1", port), daemon=True).start()
        self.url = f"http://127.0.0.1:{port}"
        wait(lambda: all(f.phase == "previewed" for f in self.c.frames))

    def scan(self, name, numbers):
        self.c.set_roll({"name": name, "settings": {"dpi": 800}})
        self.c.queue_frames(numbers)
        self.c.start_queue()
        wait(lambda: all(self.c.frame(n).scanned for n in numbers))

    def prepare(self, frames, formats):
        body = json.dumps({"frames": frames, "formats": formats, "analysis": ANALYSIS}).encode()
        with urllib.request.urlopen(urllib.request.Request(self.url + "/api/exports", body)) as r:
            return json.load(r)

    def get(self, path):
        with urllib.request.urlopen(self.url + path) as r:
            return r.headers, r.read()

    def test_several_files_come_as_one_zip(self):
        self.scan("Mum’s roll 12/8 🎞", [1, 2])
        e = self.prepare([1, 2], ["jpeg", "tiff", "raw"])
        headers, data = self.get(e["url"])
        self.assertIn(urllib.parse.quote("Mum’sroll12-8🎞.zip"), headers["Content-Disposition"])
        z = zipfile.ZipFile(io.BytesIO(data))
        self.assertIsNone(z.testzip())
        stem = "Mum’sroll12-8🎞_0"
        self.assertEqual(z.namelist(), [f"{stem}{n}{x}" for n in (1, 2) for x in (".jpg", ".tif", "_raw.tif")])
        # Sizes sit in front of each file, not after it (bit 3), for simple unzippers.
        self.assertFalse(any(i.flag_bits & 8 for i in z.infolist()))
        wait(lambda: [f.phase for f in self.c.frames[:2]] == ["exported"] * 2)

    def test_one_file_comes_as_it_is_and_raw_counts_as_exported(self):
        self.scan("Roll 01", [1])
        e = self.prepare([1], ["raw"])
        headers, data = self.get(e["url"])
        self.assertEqual(e["name"], "Roll01_01_raw.tif")
        with open(self.c.frames[0].raw_path, "rb") as f:
            self.assertEqual(data, f.read())
        wait(lambda: self.c.frames[0].phase == "exported")

    def test_looking_at_a_photo_is_not_an_export(self):
        self.scan("Roll 01", [1])
        e = self.prepare([1], ["tiff"])
        headers, data = self.get(f"/api/exports/{e['id']}/photo/1")
        self.assertEqual((headers["Content-Type"], data[:2]), ("image/jpeg", b"\xff\xd8"))
        self.assertEqual(self.c.frames[0].phase, "scanned")

    def test_a_failed_zip_is_cut_off_and_not_marked_exported(self):
        self.scan("Roll 01", [1, 2])
        e = self.prepare([1, 2], ["raw"])
        os.remove(self.c.frames[1].raw_path)
        with self.assertRaises(Exception):
            self.get(e["url"])
        wait(lambda: self.c.message)
        self.assertEqual([f.phase for f in self.c.frames[:2]], ["scanned"] * 2)

    def test_earlier_strips_can_be_loaded_again(self):
        self.scan("Roll 01", [1])
        self.c.eject()
        wait(lambda: self.c.earlier)
        with urllib.request.urlopen(self.url + "/api/state") as r:
            f = json.load(r)["earlier"][0]
        self.assertTrue(f["sourceVersion"])
        headers, data = self.get("/api/frames/1/source")
        self.assertEqual(len(data), int(headers["X-Width"]) * int(headers["X-Height"]) * 6)

    def test_nothing_scanned(self):
        with self.assertRaises(urllib.error.HTTPError) as r:
            self.prepare([1], ["jpeg"])
        self.assertEqual(r.exception.code, 400)


if __name__ == "__main__":
    unittest.main()
