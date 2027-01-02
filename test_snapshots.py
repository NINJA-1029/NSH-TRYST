from concurrent.futures import ThreadPoolExecutor
import threading
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
import main
from test_chronos import small
from model import sequences


class SnapshotTests(unittest.TestCase):
    def test_reload_and_failed_repair(self):
        client = TestClient(main.app)
        client.post("/api/scenario/load", json=small())
        original = client.post("/api/schedule/optimize", json={"iterations": 1}).json()
        url = "/api/visualization/snapshot"
        preview, release = threading.Event(), threading.Event()
        original_solve = main.solve

        def stalled(*args):
            original_solve(*args)
            preview.set()
            release.wait(3)
            raise main.Budget()

        with patch.object(main, "solve", stalled), ThreadPoolExecutor(1) as pool:
            future = pool.submit(client.post, "/api/schedule/reoptimize", json={"iterations": 1})
            try:
                self.assertTrue(preview.wait(2))
                self.assertTrue(client.get(url).json()["preview"])
                self.assertEqual(client.get("/api/session").json()["plan"], original)
                self.assertEqual(client.get(url + "?previews=false").json()["plan_revision"],
                                 original["plan_revision"])
            finally:
                release.set()
            self.assertEqual(future.result().status_code, 200)  # verified fallback
        failure = client.post("/api/schedule/reoptimize", json={"time_budget_sec": 0})
        self.assertEqual(failure.status_code, 408)
        snap = client.get(url).json()
        export = "/api/schedule/export"
        params = {k: snap[k] for k in ("mission_revision", "plan_revision")}
        plan = client.get(export, params=params).json()
        self.assertEqual(plan["assignments"], snap["assignments"])
        self.assertEqual(plan["current_time_min"], snap["current_time_min"])
        self.assertEqual(plan["self_reported_metrics"], snap["metrics"])
        self.assertEqual(plan["resource_sequences"],
                         sequences({x["activity_id"]: x for x in snap["assignments"]}))
        client.post("/api/simulate/step", json={"delta_min": 1}).raise_for_status()
        self.assertEqual(client.get(export, params=params).status_code, 400)
        for _ in range(3):
            client.post("/api/scenario/load", json=small())
            self.assertEqual(client.get(export, params=params).status_code, 400)
