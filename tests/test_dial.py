"""The Ulanzi Dial: what its buttons and knob do, and pairing it. The key order is as recorded from a real one."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))

from dualscan.controller import Controller                                      # noqa: E402
from dualscan.dial import Dial, DialError, Gestures, SimulatedBluetooth         # noqa: E402

CMD, SHIFT = 125, 42
COMBOS = {"left upper": [CMD, 47], "left lower": [CMD, 46], "right upper": [CMD, SHIFT, 44], "right lower": [CMD, 44],
          "top left": [165], "top middle": [164], "top right": [163], "knob": [113], "right": [115], "left": [114]}


class Buttons(unittest.TestCase):
    def setUp(self):
        self.done, self.now = [], 100.0
        self.g = Gestures(lambda *a: self.done.append(a))

    def after(self, seconds):
        """Like the reading thread: wakes up when it said it would."""
        end = self.now + seconds
        while (w := self.g.wait(self.now)) is not None and self.now + w <= end:
            self.now += w + 1e-6            # past it, not just before it by rounding
            self.g.tick(self.now)
        self.now = end

    def down(self, name):
        for code in COMBOS[name]:
            self.g.key(code, True, self.now)

    def up(self, name):                 # modifiers first, like the real one
        for code in COMBOS[name]:
            self.g.key(code, False, self.now)

    def press(self, name, seconds=0.12):
        self.down(name)
        self.after(seconds)
        self.up(name)

    def check(self, *actions):
        self.after(2)
        self.assertEqual(self.done, list(actions))

    def test_each_button(self):
        for name in ("top left", "top right", "left upper", "left lower", "right upper", "right lower", "knob", "right", "left"):
            self.press(name)
            self.after(0.1)
        self.check(("previous",), ("next",), ("setting", -1), ("setting", 1), ("undo",), ("redo",), ("press",), ("turn", 1), ("turn", -1))

    def test_holding(self):
        for name in ("top right", "right upper", "right lower"):
            self.down(name)
            self.after(0.5)
            before = len(self.done)
            self.after(0.2)
            self.assertEqual(len(self.done), before + 1)        # while it's still down
            self.after(1)
            self.up(name)
        self.check(("eject",), ("reset",), ("takePrevious",))

    def test_the_middle_button_is_the_big_button_and_held_the_small_one(self):
        self.press("top middle")
        self.after(1)
        self.press("top middle"), self.after(0.06), self.press("top middle")
        self.after(1)
        self.down("top middle")
        self.after(0.7)
        self.up("top middle")
        self.check(("main",), ("main",), ("main",), ("second",))

    def test_holding_a_left_button_zooms(self):
        for name in ("left upper", "left lower"):
            self.down(name)
            self.after(0.2)
            self.press("right", 0), self.press("right", 0), self.press("left", 0)
            self.after(0.2)
            self.up(name)
        self.press("right", 0)
        self.check(*[("zoom", 1), ("zoom", 1), ("zoom", -1)] * 2, ("turn", 1))

    def test_changing_your_mind_about_zooming_does_nothing(self):
        self.press("left upper", 1.5)
        self.check()

    def test_a_dial_that_leaves_mid_press(self):
        self.down("left upper")
        self.g.reset()
        self.press("right", 0)
        self.check(("turn", 1))


class Pairing(unittest.TestCase):
    def setUp(self):
        self.b = SimulatedBluetooth(0)
        self.d = Dial(self.b, lambda *a: None)
        self.d.look(0)

    def state(self):
        j = self.d.to_json()
        return j["paired"], j["connected"], j["pairing"], j["error"]

    def test_pairs(self):
        self.d.ask_pair()
        self.assertEqual(self.state(), (False, False, True, None))
        self.d.pair()
        self.assertEqual(self.state(), (True, True, False, None))

    def test_says_why_not(self):
        def fail():
            raise DialError("No Dial found.")
        self.b.pair = fail
        self.d.ask_pair()
        self.d.pair()
        self.assertEqual(self.state(), (False, False, False, "No Dial found."))

    def test_a_short_silence_is_not_a_disconnect(self):
        self.b.paired = True
        self.d.look(10)
        self.b.status = lambda: (True, False)
        self.d.look(14)
        self.assertTrue(self.d.connected)
        self.d.look(19)
        self.assertFalse(self.d.connected)

    def test_without_bluetooth(self):
        self.b.ready = lambda: False
        self.d.look(1)
        self.assertIsNone(self.d.to_json())
        self.assertRaises(DialError, self.d.ask_pair)


class Pages(unittest.TestCase):
    def test_only_the_page_touched_last_gets_the_dial(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        c = Controller(lambda: None, folder.name)
        c.dial_action("turn", 1)                        # nobody there
        a, b = c.page_opened("a"), c.page_opened("b")
        for action in (("turn", 1), ("turn", 1), ("turn", -1), ("next",), ("turn", 1)):
            c.dial_action(*action)
        self.assertEqual(c.dial_turns(a), [])
        self.assertEqual(c.dial_turns(b), [["turn", 1], ["next"], ["turn", 1]])
        c.page_touched("a")
        c.dial_action("undo")
        self.assertEqual((c.dial_turns(b), c.dial_turns(a)), ([], [["undo"]]))
        again = c.page_opened("a")                      # reconnects before the old stream is gone
        c.page_gone(a)
        c.dial_action("redo")
        self.assertEqual(c.dial_turns(again), [["redo"]])


if __name__ == "__main__":
    unittest.main()
