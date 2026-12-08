"""Wi-Fi, Direct and the fallback between them, with a simulated NetworkManager."""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))

from dualscan.network import DIRECT, Network, NetworkError, SimulatedNetworkManager     # noqa: E402


class Switching(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "network.json")
        self.nm = SimulatedNetworkManager(0)
        self.used = False
        self.n = self.network()

    def network(self):
        n = Network(self.nm, self.path, in_use=lambda: self.used)
        n.every, n.patience, n.look_again, n.search = 0.01, 0.1, 0.1, 0.05
        n.step()
        return n

    def do(self, *command):
        self.n.ask(*command)
        self.n.handle(*self.n.commands.get_nowait())

    def steps(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            self.n.step()
            time.sleep(0.01)

    def test_stays_on_wifi(self):
        self.steps(0.2)
        self.assertEqual(self.nm.wifi, "Home")

    def test_direct_is_remembered_after_a_restart(self):
        self.do("direct")
        self.assertEqual(self.nm.wifi, DIRECT)
        self.nm.wifi = "Home"               # what NetworkManager does when the stick starts
        self.n = self.network()
        self.assertEqual((self.n.mode, self.nm.wifi), ("direct", DIRECT))
        self.steps(0.3)
        self.assertEqual(self.nm.wifi, DIRECT)

    def test_makes_its_own_network_without_wifi_and_goes_back_when_nobody_is_on_it(self):
        self.nm.air.clear()
        self.n.step()
        self.assertIsNone(self.nm.wifi)     # patient first
        self.steps(0.2)
        self.assertEqual(self.nm.wifi, DIRECT)
        self.nm.air["Home"] = "filmfilm"
        self.used = True
        self.steps(0.2)
        self.assertEqual(self.nm.wifi, DIRECT)
        self.used = False
        self.steps(0.2)
        self.assertEqual((self.nm.wifi, self.n.mode), ("Home", "wifi"))

    def test_a_cable_is_enough(self):
        self.nm.air.clear()
        self.nm.wired = True
        self.steps(0.2)
        self.assertIsNone(self.nm.wifi)

    def test_joins_a_new_network_from_direct(self):
        self.nm.air["Studio"] = "ektar100"
        self.do("direct")
        self.do("join", "Studio", "ektar100")
        self.assertEqual((self.nm.wifi, self.n.mode, self.n.error), ("Studio", "wifi", None))

    def test_a_wrong_password_goes_back(self):
        for start in ("Home", DIRECT):
            if start == DIRECT:
                self.do("direct")
            self.nm.air["Studio"] = "ektar100"
            self.do("join", "Studio", "portra400")
            self.assertEqual(self.nm.wifi, start)
            self.assertIn("Studio", self.n.error)
            self.assertEqual(list(self.nm.known()), ["Home"])

    def test_a_network_saved_for_later_is_joined_there(self):
        self.do("save", "Studio", "ektar100")
        self.assertEqual(self.nm.wifi, "Home")
        self.nm.air = {"Studio": "ektar100"}
        self.steps(0.5)
        self.assertEqual(self.nm.wifi, "Studio")

    def test_back_to_wifi_without_one_stays_direct(self):
        self.do("direct")
        self.nm.air.clear()
        self.do("wifi")
        self.assertEqual((self.nm.wifi, self.n.mode), (DIRECT, "direct"))
        self.assertTrue(self.n.error)

    def test_refuses_what_cannot_work(self):
        for bad in (("join", "", ""), ("join", "Studio", "short"), ("save", "x" * 33, ""), ("explode",)):
            with self.assertRaises(NetworkError):
                self.n.ask(*bad)


if __name__ == "__main__":
    unittest.main()
