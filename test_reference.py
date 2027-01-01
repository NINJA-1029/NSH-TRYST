"""Exhaustively check small single-resource calendars independently of Search."""
import itertools
import unittest
from copy import deepcopy

from model import Model
from solver import NoPlan, solve
from test_chronos import small


class ReferenceTest(unittest.TestCase):
    def test_unary_and_precedence(self):
        for deadline in (489, 510):
            d = small()
            p = d["projects"][0]
            p.update(release_min=390, due_min=deadline, mandatory=True)
            first = p["activities"][0]
            first["tags"] = []
            first["modes"][0]["consumables"] = {}
            p["activities"].append(dict(deepcopy(first), activity_id="second"))
            p["temporal_constraints"] = [dict(
                src=first["activity_id"], tgt="second", type="FS",
                min_lag_dist=dict(type="mpert", params=dict(a=0, m=0, b=0)),
                max_lag=20, same_day=True, perishable=False)]
            feasible = {(a, b) for a, b in itertools.product(range(390, deadline - 49), repeat=2)
                        if 0 <= b - a - 50 <= 20}
            model = Model(d)
            if not feasible:
                with self.assertRaises(NoPlan):
                    solve(model, dict(iterations=1))
            else:
                plan = solve(model, dict(iterations=1))
                self.assertIn(tuple(x["planned_start_min"] for x in plan["assignments"]), feasible)
