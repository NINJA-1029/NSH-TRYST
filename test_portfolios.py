from copy import deepcopy
import unittest
from test_chronos import small
from model import Model
from solver import solve


def fixture():
    d = small()
    p = d["projects"].pop()
    for key, length, value in [("core", 20, 100), ("large", 100, 70),
                               ("left", 40, 45), ("right", 40, 45)]:
        project = deepcopy(p)
        project.update(project_id=key, omission_penalty=value, priority_weight=value, mandatory=key == "core",
                       release_min=390, due_min=530)
        a = project["activities"][0]
        a["activity_id"] = key
        m = a["modes"][0]
        m["duration_dist"]["params"] = dict(a=length, m=length, b=length)
        m["failure_prob"] = 0
        m["consumables"] = {}
        d["projects"].append(project)
    return d


class PortfolioTests(unittest.TestCase):
    def test_exchange(self):
        result = solve(Model(fixture()), dict(iterations=1))
        self.assertEqual({x["activity_id"] for x in result["assignments"]},
                         {"core", "left", "right"})
        self.assertLessEqual(len(result["metadata"]["portfolios"]), 8)
