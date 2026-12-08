"""What happens when the scanner fails or the holder is pulled out mid-roll."""
import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))

import numpy as np                                                              # noqa: E402

from dualscan import imaging                                                    # noqa: E402
from dualscan.controller import Controller                                      # noqa: E402
from dualscan.scanner import NoHolder, ScannerError, SimulatedScanner           # noqa: E402


def wait(check, seconds=30):
    end = time.time() + seconds
    while not check():
        if time.time() > end:
            raise TimeoutError
        time.sleep(0.02)


class Recovery(unittest.TestCase):
    def start(self, fail_on, error):
        """A scanner whose scan number `fail_on` (previews count) raises `error`."""
        count = [0]

        class Flaky(SimulatedScanner):
            def scan(self, position, settings, preview, progress):
                count[0] += 1
                if count[0] == fail_on:
                    raise error
                return super().scan(position, settings, preview, progress)

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.c = Controller(lambda: Flaky(0.01), folder.name)
        self.c.settings["dpi"] = 800
        threading.Thread(target=self.c.run, daemon=True).start()

    def phases(self):
        return [f.phase for f in self.c.frames]

    def test_a_failed_preview_is_previewed_after_trying_again(self):
        self.start(3, ScannerError("Error during device I/O"))
        wait(lambda: self.c.connection == "failed")
        self.assertEqual(self.phases(), ["previewed"] * 2 + ["empty"] * 4)
        self.c.retry()
        wait(lambda: self.phases() == ["previewed"] * 6)

    def test_a_failed_scan_keeps_the_queue_and_the_finished_scans(self):
        self.start(8, ScannerError("Error during device I/O"))
        wait(lambda: self.phases() == ["previewed"] * 6 and not self.c.preview_running)
        self.c.queue_frames([1, 2, 3])
        self.c.start_queue()
        wait(lambda: self.c.connection == "failed")
        self.assertEqual(self.phases(), ["scanned", "queued", "queued"] + ["previewed"] * 3)
        self.c.retry()
        wait(lambda: self.c.holder_in and self.c.connection == "ready" and not self.c.preview_running)
        self.c.start_queue()
        wait(lambda: self.phases()[:3] == ["scanned"] * 3)

    def test_a_holder_pulled_out_is_previewed_again(self):
        self.start(7, NoHolder())
        wait(lambda: self.phases() == ["previewed"] * 6 and not self.c.preview_running)
        before = self.c.frames[0].source_version
        self.c.queue_frames([1])
        self.c.start_queue()
        wait(lambda: self.c.message)
        wait(lambda: self.phases() == ["previewed"] * 6 and self.c.frames[0].source_version not in (0, before))
        self.assertEqual(self.c.connection, "ready")


class Sizes(unittest.TestCase):
    def test_exports_get_the_size_on_the_button(self):
        img = np.full((3023, 4535, 3), (1000, 30000, 65535), np.uint16)
        for edge in (3000, 2000):
            out = imaging.resize(img, edge)
            self.assertEqual(out.shape, (round(3023 * edge / 4535), edge, 3))
            self.assertTrue((out == (1000, 30000, 65535)).all())
        self.assertEqual(imaging.resize(np.rot90(img), 3000).shape[0], 3000)
        self.assertEqual(imaging.resize(img, 5000).shape, img.shape)


if __name__ == "__main__":
    unittest.main()
