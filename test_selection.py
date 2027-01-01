import unittest
from model import Model, starter
from solver import solve


class SelectionTests(unittest.TestCase):
    def test_paired_race(self):
        b = Model(starter())
        req = dict(seed=17, iterations=2, report_samples=32)
        result = solve(b, req)
        race = result["metadata"]["selection"]
        self.assertGreaterEqual(len(race["batch_seeds"]), 3)
        self.assertNotIn(race["reporting_seed"], race["batch_seeds"])
        self.assertEqual(race["reporting_trials"], 32)
        self.assertFalse(race["selection_bias_possible"])
        self.assertEqual(race, solve(b, req)["metadata"]["selection"])
        req["report_samples"] = 0
        self.assertTrue(solve(b, req)["metadata"]["selection"]["selection_bias_possible"])
