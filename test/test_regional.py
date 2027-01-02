"""The regional gate: silence is unknown, one error is not a pause, and a small region can still be paused.

    python3 -m unittest discover -s test -p test_regional.py
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "regional"))
import gate  # noqa: E402

BUDGET = 0.005


class Bounds(unittest.TestCase):
    def test_known_values(self):
        # With no failures in n requests, the 95% upper bound is 1 - 0.05 ** (1 / n).
        self.assertAlmostEqual(gate.upper_bound(0, 100), 1 - 0.05 ** (1 / 100), places=6)
        # With every request failing, the 95% lower bound is 0.05 ** (1 / n).
        self.assertAlmostEqual(gate.lower_bound(10, 10), 0.05 ** (1 / 10), places=6)

    def test_bounds_straddle_the_observed_rate(self):
        for failed, n in ((1, 3), (5, 200), (40, 4000)):
            self.assertLess(gate.lower_bound(failed, n), failed / n)
            self.assertGreater(gate.upper_bound(failed, n), failed / n)


class Decide(unittest.TestCase):
    def test_no_requests_is_unknown_not_healthy(self):
        self.assertEqual(gate.decide([(0, 0)] * 12, 11, BUDGET)["state"], "unknown")

    def test_two_failures_of_two_do_not_pause(self):
        self.assertEqual(gate.decide([(1, 1), (1, 1)], 1, BUDGET)["state"], "watching")

    def test_three_failures_of_three_pause(self):
        self.assertEqual(gate.decide([(1, 1)] * 3, 2, BUDGET)["state"], "pause")

    def test_a_few_good_requests_are_not_enough_to_call_healthy(self):
        self.assertEqual(gate.decide([(20, 0)] * 12, 11, BUDGET)["state"], "watching")
        self.assertEqual(gate.decide([(30, 0)] * 12, 11, BUDGET)["state"], "healthy")

    def test_a_bad_minute_alone_does_not_pause(self):
        log = [(333, 0)] * 10 + [(333, 30)]
        self.assertTrue(gate.lower_bound(30, 333) > 2 * BUDGET)
        self.assertNotEqual(gate.decide(log, 10, BUDGET)["state"], "pause")


class Workloads(unittest.TestCase):
    def test_no_traffic_gives_no_global_clearance(self):
        silent = {"id": "silent", "why": "no traffic", "regions": {"A": {"per_minute": 0}}}
        result = gate.replay(silent, gate.CASES["objective"])
        self.assertIsNone(result["global_success"])
        self.assertEqual(result["global"], "unknown")

    def test_every_workload_gets_what_was_written_down(self):
        for case in gate.CASES["workloads"]:
            with self.subTest(case["id"]):
                self.assertEqual(gate.check(gate.replay(case, gate.CASES["objective"]), case["expect"]), [])

    def test_the_plain_rate_fails_both_controls(self):
        cases = {c["id"]: gate.replay(c, gate.CASES["objective"]) for c in gate.CASES["workloads"]}
        self.assertEqual(cases["quiet-region"]["plain_final"]["C"], "healthy")
        self.assertIn("B", cases["one-error-tiny-sample"]["plain_paused_at"])


if __name__ == "__main__":
    unittest.main()
