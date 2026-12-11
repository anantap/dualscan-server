"""The iPad's conversion (web/converter.js) and the stick's (imaging.py) agree within 1/255.
Needs Node.js; skipped without it."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "server"))

import numpy as np                              # noqa: E402

from dualscan import imaging                    # noqa: E402
from dualscan.controller import DEFAULT_EDIT    # noqa: E402
from dualscan.scanner import render as fake_negative    # noqa: E402

EDITS = [
    {},
    {"cyan": 3, "magenta": -2, "yellow": 5, "density": -4},
    {"cyan": -10, "yellow": 10, "density": 8, "contrast": 60, "saturation": 140},
    {"magenta": 6, "density": -12, "exposure": 20, "black": 10, "white": -10, "temp": 30, "tint": -20, "wb": [0.02, 0, -0.03]},
]
FILMS = ["color", "bw", "slide"]

JS = """
import * as conv from './converter.mjs';
import { readFileSync } from 'node:fs';
const job = JSON.parse(readFileSync(process.argv[2]));
const raw = readFileSync(process.argv[3]);
const img = { w: job.w, h: job.h, data: new Uint16Array(raw.buffer, raw.byteOffset, raw.length / 2) };
const out = [];
for (const [edit, film] of job.cases) {
  const px = new Uint8ClampedArray(img.w * img.h * 4);
  conv.render(img, conv.params(job.analysis, edit, film), px);
  out.push(Buffer.from(px).toString('base64'));
}
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node"), "needs Node.js")
class Parity(unittest.TestCase):
    def test_js_and_python_agree(self):
        img = np.concatenate([fake_negative(f, 200) for f in (1, 3, 4)], axis=1)
        h, w, _ = img.shape
        analysis = {"lo": [0.25, 0.55, 0.85], "hi": [1.6, 1.9, 2.2]}
        cases = [({**DEFAULT_EDIT, **e}, film) for e in EDITS for film in FILMS]
        with tempfile.TemporaryDirectory() as d:
            shutil.copy(os.path.join(ROOT, "web", "converter.js"), os.path.join(d, "converter.mjs"))
            with open(os.path.join(d, "run.mjs"), "w") as f:
                f.write(JS)
            with open(os.path.join(d, "job.json"), "w") as f:
                json.dump({"w": w, "h": h, "analysis": analysis, "cases": cases}, f)
            np.ascontiguousarray(img, dtype="<u2").tofile(os.path.join(d, "img.raw"))
            out = subprocess.run(["node", "run.mjs", "job.json", "img.raw"], cwd=d, check=True,
                                 capture_output=True, text=True).stdout
        import base64
        for (edit, film), b64 in zip(cases, json.loads(out)):
            js = np.frombuffer(base64.b64decode(b64), np.uint8).reshape(h, w, 4)[..., :3].astype(int)
            py = imaging.render(img, imaging.params(analysis, edit, film), bits=8).astype(int)
            with self.subTest(edit=edit, film=film):
                self.assertLessEqual(np.abs(js - py).max(), 1)

    def test_cmy_goes_the_noritsu_way(self):
        img = np.full((4, 4, 3), (9000, 3000, 1200), np.uint16)     # a mid grey, as a negative
        analysis = {"lo": [0.25, 0.55, 0.85], "hi": [1.6, 1.9, 2.2]}

        def mean(**e):
            return imaging.render(img, imaging.params(analysis, {**DEFAULT_EDIT, **e}, "color")).mean(axis=(0, 1))
        base = mean()
        self.assertLess(mean(cyan=3)[0], base[0])         # C+: less red
        self.assertLess(mean(magenta=3)[1], base[1])      # M+: less green
        self.assertLess(mean(yellow=3)[2], base[2])       # Y+: less blue
        self.assertTrue((mean(density=3) < base).all())   # D+: darker
        self.assertTrue((mean(density=-3) > base).all())


if __name__ == "__main__":
    unittest.main()
