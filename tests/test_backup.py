"""The copies on a USB stick named Backup: as frames are scanned, when the stick comes later,
the edits, exports, renaming the roll, ejecting, and a new roll that waits for the copies."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))

from dualscan.backup import Backup, BackupError                                 # noqa: E402
from dualscan.controller import Controller                                      # noqa: E402
from dualscan.scanner import SimulatedScanner                                   # noqa: E402

ANALYSIS = {"lo": [0.2] * 3, "hi": [2.0] * 3}


def wait(check, seconds=60):
    end = time.time() + seconds
    while not check():
        if time.time() > end:
            raise TimeoutError
        time.sleep(0.02)


class Stick(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.TemporaryDirectory()
        self.usb = tempfile.TemporaryDirectory()
        self.addCleanup(self.data.cleanup)
        self.addCleanup(self.usb.cleanup)
        self.plugged = True

    def start(self, plugged=True):
        self.plugged = plugged
        self.c = Controller(lambda: SimulatedScanner(0.01), self.data.name)
        self.c.settings["dpi"] = 800
        b = Backup(self.usb.name, lambda: None, checked=False)
        b._mounted = lambda: self.plugged and not b._pulled
        b.present = plugged
        self.c.backup = b
        threading.Thread(target=b._work, daemon=True).start()
        threading.Thread(target=self.c.run, daemon=True).start()
        wait(lambda: [f.phase for f in self.c.frames] == ["previewed"] * 6 and not self.c.preview_running)

    def scan(self, numbers):
        self.c.queue_frames(numbers)
        self.c.start_queue()
        wait(lambda: all(self.c.frame(n).scanned for n in numbers) and not self.c.queue_running)
        self.c.backup.wait_idle(30)

    def on_stick(self, *parts):
        root = os.path.join(self.usb.name, *parts)
        return sorted(os.listdir(root)) if os.path.isdir(root) else []

    def folder(self):
        return f"{self.c.day}_Roll 01"

    def test_frames_go_to_the_stick_as_they_are_scanned(self):
        self.start()
        self.scan([1, 2])
        self.assertEqual(self.on_stick(), [self.folder()])
        self.assertEqual(self.on_stick(self.folder()), ["Roll01_01_raw.tif", "Roll01_02_raw.tif", "roll.json"])
        self.assertTrue(all(self.c.frame(n).backed_up for n in (1, 2)))
        self.assertEqual(self.c.state()["backup"]["missing"], 0)
        size = os.path.getsize(self.c.frame(1).raw_path)
        self.assertEqual(os.path.getsize(os.path.join(self.usb.name, self.folder(), "Roll01_01_raw.tif")), size)

    def test_without_the_stick_it_scans_and_copies_when_it_comes(self):
        self.start(plugged=False)
        self.scan([1])
        self.assertEqual(self.on_stick(), [])
        self.assertEqual(self.c.state()["backup"]["missing"], 1)
        self.plugged = True
        self.c.backup.on_arrival = self.c.backup_all
        self.c.backup.check()
        self.c.backup.wait_idle(30)
        self.assertIn("Roll01_01_raw.tif", self.on_stick(self.folder()))
        self.assertTrue(self.c.frame(1).backed_up)

    def test_the_edits_follow_to_the_stick(self):
        self.start()
        self.scan([1])
        self.c.set_edit(1, {"cyan": 4}, rotation=90)
        self.c._sidecar_soon()
        self.c.backup.wait_idle(30)
        with open(os.path.join(self.usb.name, self.folder(), "roll.json")) as fh:
            roll = json.load(fh)
        self.assertEqual(roll["frames"]["Roll01_01_raw.tif"]["edit"]["cyan"], 4)
        self.assertEqual(roll["frames"]["Roll01_01_raw.tif"]["rotation"], 90)

    def test_exports_leave_a_copy_but_never_wait_on_it(self):
        self.start()
        self.scan([1, 2])
        e = self.c.prepare_export([1, 2], ["jpeg", "raw"], ANALYSIS, 600)
        b"".join(e.zip_chunks())
        self.assertEqual(self.on_stick(self.folder(), "Export"), ["Roll01_01.jpg", "Roll01_02.jpg"])
        # The stick pulled out: the export still comes, with a message.
        self.plugged = False
        self.c.backup.check()
        os.remove(os.path.join(self.usb.name, self.folder(), "Export", "Roll01_01.jpg"))
        data = self.c.prepare_export([1], ["jpeg"], ANALYSIS, 600).single()
        self.assertTrue(data.startswith(b"\xff\xd8"))
        self.assertNotIn("Roll01_01.jpg", self.on_stick(self.folder(), "Export"))

    def test_a_failed_export_copy_says_so(self):
        self.start()
        self.scan([1])

        def full(rel, data):
            raise OSError(28, "No space left on device")
        self.c.backup.write = full
        data = self.c.prepare_export([1], ["jpeg"], ANALYSIS, 600).single()
        self.assertTrue(data.startswith(b"\xff\xd8"))
        self.assertIn("isn't on the backup stick", self.c.message)

    def test_renaming_the_roll_renames_its_folder(self):
        self.start()
        self.scan([1])
        self.c.set_roll({"name": "Portra 400"})
        self.c.backup.wait_idle(30)
        self.assertEqual(self.on_stick(), [f"{self.c.day}_Portra 400"])
        self.assertEqual(self.c.backup_folder, f"{self.c.day}_Portra 400")

    def test_a_new_roll_asks_while_scans_are_not_on_the_stick(self):
        self.start(plugged=False)
        self.scan([1])
        self.assertEqual(self.c.new_roll(), {"confirm": 1})
        self.assertEqual(self.c.frame(1).phase, "scanned")
        self.assertTrue(self.c.new_roll(force=True))
        self.assertEqual(self.c.roll_name, "Roll 02")

    def test_a_new_roll_goes_ahead_once_everything_is_on_the_stick(self):
        self.start()
        self.scan([1])
        self.assertTrue(self.c.new_roll())
        wait(lambda: not self.c.preview_running and self.c.frames[0].phase == "previewed")
        self.scan([1])
        self.assertEqual(self.on_stick(), [f"{self.c.day}_Roll 01", f"{self.c.day}_Roll 02"])

    def test_a_folder_already_on_the_stick_is_left_alone(self):
        os.makedirs(os.path.join(self.usb.name, f"{time.strftime('%Y-%m-%d')}_Roll 01"))
        self.start()
        self.scan([1])
        self.assertEqual(self.c.backup_folder, f"{self.c.day}_Roll 01_2")
        self.assertEqual(self.on_stick(f"{self.c.day}_Roll 01"), [])

    def test_eject_finishes_the_copies_first(self):
        self.start()
        self.scan([1])
        self.assertTrue(self.c.eject_backup())
        wait(lambda: not self.c.backup.present and not self.c.backup.ejecting)
        self.assertTrue(self.c.frame(1).backed_up)
        self.assertFalse(self.c.eject_backup())

    def test_a_restart_remembers_what_is_on_the_stick(self):
        self.start()
        self.scan([1])
        self.c._dirty = True
        self.c.save()
        c2 = Controller(lambda: None, self.data.name)
        self.assertTrue(c2.frame(1).backed_up)
        self.assertEqual(c2.backup_folder, self.folder())


class Paths(unittest.TestCase):
    def test_nothing_is_written_without_a_mounted_stick(self):
        with tempfile.TemporaryDirectory() as d:
            b = Backup(d, checked=True)             # a plain folder, not a mount
            self.assertFalse(b.present)
            with self.assertRaises(BackupError):
                b.write("x/y.txt", b"hi")
            self.assertEqual(os.listdir(d), [])

    def test_paths_stay_on_the_stick(self):
        with tempfile.TemporaryDirectory() as d:
            b = Backup(d, checked=False)
            with self.assertRaises(BackupError):
                b.path("..", "elsewhere")


if __name__ == "__main__":
    unittest.main()
