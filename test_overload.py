from copy import deepcopy
import unittest
from unittest.mock import patch

import numpy as np

from model import Model, penalty
from planner import S, E
from simulation import Samples, evaluate, overload_hits
from solver import solve
from test_chronos import small


def reference(over, rows, sl):
    for left, right, demand, task in rows:
        if demand > 0:
            yield task, np.array([
                any(mask[max(0, lo):max(0, hi)])
                for mask, lo, hi in zip(over, left[sl], right[sl])
            ])


class OverloadTests(unittest.TestCase):
    def test_intervals(self):
        rng = np.random.default_rng(18)
        over = rng.random((128, 80)) < 0.08
        rows = []
        for i in range(40):
            left = rng.integers(-10, 85, 128)
            rows.append((left, left + rng.integers(0, 15, 128), 1, i))
        args = over, rows, slice(None)
        for (_, actual), (_, expected) in zip(overload_hits(*args), reference(*args)):
            np.testing.assert_array_equal(actual, expected)

    def test_disjoint_projects(self):
        d = small()
        project = d["projects"][0]
        for i in range(2):
            other = deepcopy(project)
            other["project_id"] = f"P{i}"
            other["activities"][0]["activity_id"] = f"T{i}"
            d["projects"].append(other)
        b = Model(d)
        plan = {x["activity_id"]: x for x in solve(b, dict(iterations=1))["assignments"]}
        first, middle, last = sorted(plan.values(), key=lambda x: x[S])
        bus = b.capacity["POWER_BUS_A"]
        bus[first[E] - 1] = bus[last[S]] = 0
        profile = d["penalty_profile"]
        for seed in (1, 44, 71):
            args = b, plan, Samples(b, 133, seed), profile
            report = evaluate(*args)
            with patch("simulation.overload_hits", reference):
                self.assertEqual(report, evaluate(*args))
            self.assertEqual(report["hard_violation_breakdown"]["HC-06"], 1)
            self.assertEqual(report["robustness"], 0)
            self.assertEqual({x["activity_id"] for x in report["top_risk_activities"]},
                             {first["activity_id"], last["activity_id"]})
            value = b.p[middle["activity_id"]]["priority_weight"]
            value -= sum(penalty(b.p[x["activity_id"]], profile) for x in (first, last))
            self.assertAlmostEqual(report["expected_utility"], value)
