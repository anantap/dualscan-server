"""Rolls on the NAS: a folder per roll, scans only there, loud when the NAS is gone; and the library."""
import datetime
import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))

import numpy as np                                                              # noqa: E402
from PIL import Image                                                           # noqa: E402

from dualscan.controller import Controller                                      # noqa: E402
from dualscan.library import Library                                            # noqa: E402
from dualscan.nas import Nas, NasError, mounted_fs                              # noqa: E402
from dualscan.scanner import SimulatedScanner                                   # noqa: E402


def wait(check, seconds=60):
    end = time.time() + seconds
    while not check():
        if time.time() > end:
            raise TimeoutError
        time.sleep(0.02)


def files_under(root):
    return sorted(os.path.relpath(os.path.join(d, f), root) for d, _, fs in os.walk(root) for f in fs)


class Mounts(unittest.TestCase):
    def mountinfo(self, *lines):
        f = tempfile.NamedTemporaryFile("w", delete=False, suffix=".mountinfo")
        f.write("".join(lines))
        f.close()
        self.addCleanup(os.remove, f.name)
        return f.name

    def test_finds_the_cifs_mount_and_nothing_else(self):
        info = self.mountinfo(
            "22 1 8:1 / / rw,relatime shared:1 - ext4 /dev/sda1 rw\n",
            "90 22 0:50 / /mnt/nas rw,relatime shared:40 - autofs systemd-1 rw\n",
            "91 90 0:51 / /mnt/nas rw,relatime shared:41 - cifs //192.168.1.20/photo rw,vers=3.0\n",
            "92 22 0:52 / /mnt/my\\040disk rw - ext4 /dev/sdb1 rw\n")
        self.assertEqual(mounted_fs("/mnt/nas", info), "cifs")          # the share on top of the automount
        self.assertEqual(mounted_fs("/mnt/my disk", info), "ext4")
        self.assertIsNone(mounted_fs("/mnt/other", info))

    def test_an_empty_mount_point_is_not_the_nas_and_nothing_is_written_there(self):
        with tempfile.TemporaryDirectory() as root:
            info = self.mountinfo("22 1 8:1 / / rw - ext4 /dev/sda1 rw\n")
            nas = Nas(root, mountinfo=info, timeout=2)
            with self.assertRaises(NasError) as e:
                nas.check()
            self.assertIn("isn't mounted", str(e.exception))
            with self.assertRaises(NasError):
                nas.write(os.path.join(root, "x.tif"), b"data")
            self.assertEqual(os.listdir(root), [])

    def test_writes_nowhere_but_inside_the_share(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as other:
            nas = Nas(root, check_mount=False)
            with self.assertRaises(NasError):
                nas.write(os.path.join(other, "x.tif"), b"data")
            with self.assertRaises(NasError):
                nas.write(os.path.join(root, "..", os.path.basename(other), "x.tif"), b"data")
            self.assertEqual(os.listdir(other), [])


class Rolls(unittest.TestCase):
    def start(self, nas_root=None, nas=None):
        self.stick = tempfile.TemporaryDirectory()
        self.addCleanup(self.stick.cleanup)
        if nas is None:
            self.share = tempfile.TemporaryDirectory()
            self.addCleanup(self.share.cleanup)
            nas = Nas(self.share.name, check_mount=False)
        self.nas = nas
        self.c = Controller(lambda: SimulatedScanner(0.01), self.stick.name, nas=nas)
        self.c.settings["dpi"] = 800
        threading.Thread(target=self.c.run, daemon=True).start()
        wait(lambda: self.c.nas_status in ("ok", "failed"))

    def folder_name(self, roll="Roll 01"):
        return f"{datetime.date.today().isoformat()}_{roll}"

    def scan(self, numbers):
        wait(lambda: all(f.phase == "previewed" for f in self.c.frames) and not self.c.preview_running)
        self.c.queue_frames(numbers)
        self.c.start_queue()
        wait(lambda: not self.c.queue_running and all(self.c.frame(n).phase != "queued" for n in numbers) or self.c.nas_status == "failed")
        wait(lambda: not self.c.queue_running)

    def stick_files(self):
        return [f for f in files_under(self.stick.name) if not f.startswith(("state.json", "network.json"))]

    def test_a_roll_gets_its_folder_when_it_starts(self):
        self.start()
        self.assertEqual(self.c.nas_status, "ok")
        self.assertEqual(os.listdir(self.share.name), [self.folder_name()])
        self.assertEqual(self.c.state()["nas"]["folder"], self.folder_name())

    def test_scans_go_to_the_nas_as_they_are_made_and_never_to_the_stick(self):
        self.start()
        self.scan([1, 2])
        folder = os.path.join(self.share.name, self.folder_name())
        names = sorted(n for n in os.listdir(folder) if not n.startswith("."))
        self.assertEqual(names, ["Roll01_01_raw.tif", "Roll01_02_raw.tif"])
        side = os.listdir(os.path.join(folder, ".dualscan"))
        self.assertIn("001.npy", side)
        self.assertIn("001.hist.npy", side)
        self.assertEqual(self.stick_files(), [])
        self.c._dirty = True
        self.c.save()
        self.assertIn("roll.json", os.listdir(os.path.join(folder, ".dualscan")))
        self.assertIsNotNone(self.c.source_bytes(1))             # the iPad edits on the copy on the NAS

    def test_no_nas_when_the_roll_starts_means_no_scanning_and_says_so(self):
        with tempfile.TemporaryDirectory() as root:
            gone = Nas(os.path.join(root, "not-mounted"), check_mount=False)
            self.start(nas=gone)
            self.assertEqual(self.c.nas_status, "failed")
            self.assertIn("No such file", self.c.state()["nas"]["error"])
            wait(lambda: all(f.phase == "previewed" for f in self.c.frames))
            self.c.queue_frames([1])
            self.c.start_queue()
            time.sleep(0.3)
            self.assertEqual(self.c.frame(1).phase, "queued")
            self.assertIn("NAS", self.c.message)
            self.assertEqual(self.stick_files(), [])
            # Back: trying again makes the folder, and the scan goes there.
            os.mkdir(os.path.join(root, "not-mounted"))
            self.c.retry_nas()
            wait(lambda: self.c.nas_status == "ok")
            self.c.start_queue()
            wait(lambda: self.c.frame(1).phase == "scanned")
            self.assertTrue(os.path.exists(os.path.join(root, "not-mounted", self.folder_name(), "Roll01_01_raw.tif")))

    def test_the_nas_going_away_mid_roll_stops_the_queue_and_keeps_the_frame_queued(self):
        self.start()
        real_write = self.nas.write
        writes = [0]

        def flaky(path, data):
            writes[0] += 1
            if writes[0] > 4:                   # session.json, then frame 1's three files; frame 2 fails
                raise NasError("Writing to the NAS failed: Host is down.")
            return real_write(path, data)
        self.nas.write = flaky
        self.scan([1, 2, 3])
        self.assertEqual([self.c.frame(n).phase for n in (1, 2, 3)], ["scanned", "queued", "queued"])
        self.assertEqual(self.c.nas_status, "failed")
        self.assertIn("couldn't be saved", self.c.message)
        self.assertEqual(self.stick_files(), [])

    def test_a_new_roll_keeps_the_old_folder_and_names_clashes(self):
        self.start()
        self.scan([1])
        self.c.new_roll("Roll 01")             # the same name on the same day
        wait(lambda: self.c.nas_status == "ok" and self.c.roll_folder.endswith("_2"))
        self.assertEqual(sorted(os.listdir(self.share.name)), [self.folder_name(), self.folder_name() + "_2"])
        self.assertTrue(os.path.exists(os.path.join(self.share.name, self.folder_name(), "Roll01_01_raw.tif")))

    def test_renaming_the_roll_renames_its_folder(self):
        self.start()
        self.scan([1])
        self.c.set_roll({"name": "Portra 400"})
        new = os.path.join(self.share.name, self.folder_name("Portra 400"))
        self.assertEqual(self.c.roll_folder, new)
        self.assertTrue(os.path.exists(self.c.frame(1).raw_path))
        self.assertTrue(self.c.frame(1).raw_path.startswith(new))

    def test_exports_leave_a_copy_in_the_rolls_folder(self):
        self.start()
        self.scan([1, 2])
        analysis = {"lo": [0.2] * 3, "hi": [2.0] * 3}
        e = self.c.prepare_export([1, 2], ["jpeg", "raw"], analysis, 600)
        b"".join(e.zip_chunks())
        e.photo(1)
        export = os.path.join(self.share.name, self.folder_name(), "Export")
        self.assertEqual(sorted(os.listdir(export)), ["Roll01_01.jpg", "Roll01_02.jpg"])   # no copy of the raw scans
        # Exported again after a correction: the copy is replaced.
        self.c.set_edit(1, {"density": 10})
        before = open(os.path.join(export, "Roll01_01.jpg"), "rb").read()
        self.c.prepare_export([1], ["jpeg"], analysis, 600).single()
        self.assertNotEqual(open(os.path.join(export, "Roll01_01.jpg"), "rb").read(), before)
        self.assertEqual(self.stick_files(), [])

    def test_an_export_goes_ahead_when_its_nas_copy_fails(self):
        self.start()
        self.scan([1])
        def gone(path, data):
            raise NasError("Writing to the NAS failed: Host is down.")
        self.nas.write = gone
        data = self.c.prepare_export([1], ["jpeg"], {"lo": [0.2] * 3, "hi": [2.0] * 3}, 600).single()
        self.assertTrue(data.startswith(b"\xff\xd8"))
        self.assertIn("isn't on the NAS", self.c.message)
        self.assertEqual(self.stick_files(), [])

    def test_a_restart_keeps_the_folder(self):
        self.start()
        self.scan([1])
        self.c._dirty = True
        self.c.save()
        again = Controller(lambda: SimulatedScanner(0.01), self.stick.name, nas=self.nas)
        again.open_session()
        self.assertEqual(again.roll_folder, os.path.join(self.share.name, self.folder_name()))
        self.assertEqual(again.frame(1).phase, "scanned")


class Libraries(unittest.TestCase):
    def setUp(self):
        self.share = tempfile.TemporaryDirectory()
        self.cache = tempfile.TemporaryDirectory()
        self.addCleanup(self.share.cleanup)
        self.addCleanup(self.cache.cleanup)
        self.nas = Nas(self.share.name, check_mount=False)
        self.lib = Library(self.nas, self.cache.name)

    def photo(self, folder, name, color=(200, 120, 60)):
        os.makedirs(os.path.join(self.share.name, folder), exist_ok=True)
        Image.new("RGB", (3000, 2000), color).save(os.path.join(self.share.name, folder, name), quality=90)

    def test_folders_newest_first_with_counts_and_covers(self):
        self.photo("2025-06-01_Holiday", "01.jpg")
        self.photo("2025-06-01_Holiday", "02.jpg")
        self.photo("2026-12-20_Roll 01", "a.jpg")
        self.photo("Old scans", "x.png")
        old = datetime.datetime(2019, 3, 1).timestamp()
        os.utime(os.path.join(self.share.name, "Old scans"), (old, old))    # no date in the name: its own date
        os.makedirs(os.path.join(self.share.name, "@eaDir"))
        os.makedirs(os.path.join(self.share.name, "#recycle"))
        open(os.path.join(self.share.name, "2026-12-20_Roll 01", "b.jpg.part"), "w").close()
        folders = self.lib.folders()
        self.assertEqual([f["name"] for f in folders], ["2026-12-20_Roll 01", "2025-06-01_Holiday", "Old scans"])
        self.assertEqual({f["name"]: f["count"] for f in folders}, {"2026-12-20_Roll 01": 1, "2025-06-01_Holiday": 2, "Old scans": 1})
        self.assertEqual(folders[1]["cover"], "01.jpg")

    def test_pictures_are_made_once_and_kept_on_the_stick(self):
        self.photo("2025-06-01_Holiday", "01.jpg")
        made = []
        real = self.lib._make
        self.lib._make = lambda *a: made.append(a) or real(*a)
        data, key = self.lib.picture("2025-06-01_Holiday", "01.jpg", "thumb")
        again, key2 = self.lib.picture("2025-06-01_Holiday", "01.jpg", "thumb")
        self.assertEqual((data, key), (again, key2))
        self.assertEqual(len(made), 1)
        self.assertEqual(max(Image.open(__import__("io").BytesIO(data)).size), 960)
        self.assertEqual(len(os.listdir(self.cache.name)), 1)
        # A changed file is a new picture.
        time.sleep(0.01)
        self.photo("2025-06-01_Holiday", "01.jpg", (10, 10, 10))
        self.lib.picture("2025-06-01_Holiday", "01.jpg", "thumb")
        self.assertEqual(len(made), 2)

    def test_names_from_the_page_stay_inside_the_share(self):
        self.photo("2025-06-01_Holiday", "01.jpg")
        for folder, file in (("..", "etc"), ("2025-06-01_Holiday", "../../x"), (".dualscan", "x"), ("2025-06-01_Holiday", ".hidden")):
            with self.assertRaises(FileNotFoundError):
                self.lib.picture(folder, file, "thumb")

    def test_a_dual_scan_roll_is_shown_as_a_positive_with_its_edits(self):
        stick = tempfile.TemporaryDirectory()
        self.addCleanup(stick.cleanup)
        c = Controller(lambda: SimulatedScanner(0.01), stick.name, nas=self.nas)
        c.settings["dpi"] = 800
        threading.Thread(target=c.run, daemon=True).start()
        wait(lambda: c.nas_status == "ok" and all(f.phase == "previewed" for f in c.frames) and not c.preview_running)
        c.queue_frames([1, 2])
        c.start_queue()
        wait(lambda: c.frame(2).phase == "scanned")
        c._dirty = True
        c.save()
        folder = self.lib.folders()[0]
        self.assertEqual(folder["count"], 2)
        data, key = self.lib.picture(folder["name"], folder["cover"], "thumb")
        img = np.asarray(Image.open(__import__("io").BytesIO(data)))
        self.assertGreater(img.std(), 5)                         # a picture, not a flat grey
        # An edit is a new picture; the other frame keeps its own.
        other = self.lib.folder(folder["name"])["frames"][1]["v"]
        c.set_edit(1, {"density": 10})
        c.save()
        self.assertNotEqual(self.lib.folder(folder["name"])["frames"][0]["v"], key)
        self.assertEqual(self.lib.folder(folder["name"])["frames"][1]["v"], other)


if __name__ == "__main__":
    unittest.main()
