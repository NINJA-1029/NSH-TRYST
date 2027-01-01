import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import main
from test_chronos import small


class DeadlineTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)
        self.client.post("/api/scenario/load", json=small())

    def test_model_and_evaluation_timeout(self):
        url = "/api/schedule/"
        self.assertEqual(self.client.post(url + "optimize", json={"iterations": 1}).status_code, 200)
        previous = self.client.get("/api/session").json()
        for stage, endpoint in (("Model", "reoptimize"), ("evaluate", "evaluate"),
                                ("verified", "reoptimize")):
            with patch.object(main, stage, side_effect=lambda *args: time.sleep(.2)):
                res = self.client.post(url + endpoint, json={"time_budget_sec": .04})
                self.assertEqual(res.status_code, 408)
                self.assertEqual(previous, self.client.get("/api/session").json())

    def test_verified_fallback(self):
        solve = main.solve

        def stall(*args):
            solve(*args)
            time.sleep(.6)

        with patch.object(main, "solve", stall):
            res = self.client.post("/api/schedule/optimize",
                                   json={"iterations": 1, "time_budget_sec": .4})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["metadata"]["timed_out"])
        self.assertEqual(res.json(), self.client.get("/api/session").json()["plan"])
