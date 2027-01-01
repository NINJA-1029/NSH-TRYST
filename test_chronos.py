import unittest
import numpy as np
from fastapi.testclient import TestClient
import main
from data.validate_dataset import Data, check_schedule
from distributions import stats, quantile, cdf
from model import Model, starter, read, overrides, runs, mask
from simulation import Samples
from solver import solve
from planner import S, E


def small():
    d = starter()
    p = d["projects"][0]
    p["activities"] = p["activities"][:1]
    p["temporal_constraints"] = []
    a = p["activities"][0]
    a.update(preemptible=True, checkpoints=[10, 20, 30])
    a["modes"][0]["duration_dist"] = dict(type="mpert", params=dict(a=50, m=50, b=50))
    d["projects"] = [p]
    return d


class MathTests(unittest.TestCase):
    def test_families(self):
        u = np.linspace(0.001, 0.999, 500)
        for d in read("distribution_schema_examples")["examples"].values():
            x = quantile(d, u)
            self.assertTrue(np.all(np.diff(x) >= 0))
            self.assertTrue(np.all(cdf(d, x) >= u - 1e-6), d)
            self.assertAlmostEqual(stats(d)[0], x.mean(), delta=0.2)

    def test_step_and_zero(self):
        d = dict(type="empirical", params=dict(values=[23, 1], weights=[3, 1]))
        self.assertEqual(list(quantile(d, [0.25, 0.3])), [1, 23])
        self.assertEqual(stats(d)[0], 17.5)
        self.assertEqual(
            float(quantile(dict(type="mpert", params=dict(a=0, m=0, b=0)), 0.5)), 0
        )

    def test_bit_calendar(self):
        self.assertEqual(runs(mask(2, 9) | mask(12, 14), 3), mask(2, 7))

    def test_overrides(self):
        d = starter()
        swap = read("distribution_schema_examples")["examples"]["gamma"]
        overrides(d, dict(swap, apply_to_lags=True))
        self.assertEqual(
            d["projects"][0]["temporal_constraints"][0]["min_lag_dist"]["type"], "mpert"
        )
        self.assertEqual(
            d["projects"][0]["temporal_constraints"][2]["min_lag_dist"]["type"], "gamma"
        )
        with self.assertRaises(ValueError):
            overrides(d, {"by_activity": {"unknown": swap}})

    def test_copula(self):
        b = Model(starter())
        sm = Samples(b, 5000, 42)
        a = {"latent_factor": b.factors[0], "rho": 0.91}
        d = b.a["BIO-01-EXT"]["modes"][0]["duration_dist"]
        self.assertGreater(
            np.corrcoef(sm.draw("a", a, d), sm.draw("b", a, d))[0, 1], 0.75
        )

    def test_inventory(self):
        d = small()
        d["resources"][-2]["capacity"] = 0
        a = d["projects"][0]["activities"][0]
        a["modes"][0]["consumables"] = {"REAGENT_KITS": 1}
        d["resupplies"] = [dict(time_min=850, resource_id="REAGENT_KITS", amount=1)]
        self.assertGreaterEqual(
            solve(Model(d), dict(iterations=1))["assignments"][0][S], 850
        )


class API(unittest.TestCase):
    def test_delayed_dispatch(self):
        from copy import deepcopy
        d = small()
        project = d["projects"][0]
        first = project["activities"][0]
        key = first["activity_id"]
        project["activities"].append(dict(deepcopy(first), activity_id="NEXT"))
        edge = starter()["projects"][0]["temporal_constraints"][0]
        project["temporal_constraints"] = [dict(edge, tgt="NEXT")]
        for steps in ([451], [400, 50, 1]):
            self.post("scenario/load", d)
            self.post("schedule/optimize", dict(iterations=1))
            for delta in steps:
                result = self.post("simulate/step", dict(
                    delta_min=delta, realized_durations={key: 120}))
            self.assertEqual(result["active_ids"], [key])
            snap = self.get("visualization/snapshot")
            task = next(x for x in snap["assignments"] if x["activity_id"] == "NEXT")
            self.assertIsNone(task["realized_start_min"])
            event = self.event("CREW_UNAVAILABLE", 452, dict(
                crew_id=task["crew_ids"][0], start=452, end=500, reason="sick"))
            self.assertEqual(event["locked_activity_count"], 1)
            self.assertNotIn("NEXT", event["affected_active_ids"])
            result = self.post("simulate/step", dict(delta_min=57))
            self.assertNotIn("NEXT", result["active_ids"])

    def setUp(self):
        self.client = TestClient(main.app)

    def post(self, path, data):
        res = self.client.post("/api/" + path, json=data)
        self.assertEqual(res.status_code, 200, res.text[:300])
        return res.json()

    def get(self, path):
        res = self.client.get("/api/" + path)
        self.assertEqual(res.status_code, 200, res.text[:300])
        return res.json()

    def mini(self):
        self.post("scenario/load", small())
        return self.post("schedule/optimize", dict(iterations=1))["assignments"][0]

    def event(self, k, t, p):
        return self.post(
            "events/inject",
            dict(
                current_time_min=t,
                events=[dict(event_type=k, time_min=t, event_id="test", payload=p)],
            ),
        )

    def test_stream(self):
        self.assertEqual(self.get("health")["status"], "ok")
        d = starter()
        self.assertEqual(self.post("scenario/load", d)["activity_count"], 60)
        r = self.post("schedule/optimize", dict(seed=42027))
        val = Data("data")
        self.assertEqual(check_schedule(val, r)[0], [])
        mc = self.post("schedule/evaluate", dict(num_samples=2000, seed=99101))
        self.assertEqual(
            mc, self.post("schedule/evaluate", dict(num_samples=2000, seed=99101))
        )
        self.assertEqual(len(self.get("visualization/snapshot")["lanes"]), 8)
        self.assertIn(
            "critical_chain", self.get("schedule/explain?activity_id=ROB-01-SURVEY")
        )
        for ev in read("events_stream")["events"]:
            t = ev["time_min"]
            self.post("events/inject", dict(current_time_min=t, events=[ev]))
            new = self.post(
                "schedule/reoptimize", dict(current_time_min=t, time_budget_sec=5)
            )
            if ev["event_type"] == "OPPORTUNISTIC_SCI":
                p = ev["payload"]["project_def"]
                val.projects.append(p)
                for a in p["activities"]:
                    val.acts[a["activity_id"]] = a
                    val.project_of[a["activity_id"]] = p
            val.profiles = main.state.source["windows"]["capacity_profiles"]
            self.assertEqual(check_schedule(val, new, r, t)[0], [])
            for x in new["assignments"]:
                for key, s, h in main.state.source.get("_out", []):
                    if key in x["crew_ids"] + x["resource_locks"]:
                        self.assertFalse(x[S] < h and x[E] > s)
            r = new
        self.assertTrue(self.get("logs?since_id=1")["entries"])

    def test_overrun(self):
        x = self.mini()
        t = x[S] + 20
        self.event(
            "ACTIVITY_OVERRUN",
            t,
            dict(activity_id=x["activity_id"], overrun_min=15, actual_end=999),
        )
        y = self.post("schedule/reoptimize", dict(iterations=1))["assignments"][0]
        self.assertEqual(y[E], x[E] + 15)

    def test_pause(self):
        x = self.mini()
        t = x[S] + 23
        self.event(
            "RESOURCE_OUTAGE", t, dict(resource_id="GLOVEBOX_1", start=t, end=t + 40)
        )
        y = self.post("schedule/reoptimize", dict(iterations=1))["assignments"][0]
        a, b = y["segments"]
        self.assertEqual(a["end"], t)
        self.assertGreaterEqual(b["start"], t + 40)
        self.assertEqual(b["end"] - b["start"], 40)

    def test_failure(self):
        x = self.mini()
        t = x[S] + 12
        a = small()["projects"][0]["activities"][0]
        a["activity_id"] = "redo"
        self.event("TASK_FAILURE", t, dict(activity_id=x["activity_id"], rework_task=a))
        result = self.post("schedule/reoptimize", dict(iterations=1))
        self.assertEqual(result["assignments"][1]["activity_id"], "redo")

    def test_step(self):
        x = self.mini()
        r = self.post(
            "simulate/step",
            dict(delta_min=x[S] + 41, realized_durations={x["activity_id"]: 40}),
        )
        self.assertIn(x["activity_id"], r["completed_ids"])

    def test_rejected_step_is_atomic(self):
        from copy import deepcopy
        d = small()
        d["events"] = [dict(
            event_id="D", time_min=410, event_type="CREW_UNAVAILABLE",
            payload=dict(crew_id="C03", start=410, end=500, reason="sick"))]
        self.post("scenario/load", d)
        x = self.post("schedule/optimize", dict(iterations=1))["assignments"][0]
        key = x["activity_id"]
        before = deepcopy(main.state.plan)
        audit = list(main.logs)
        for failures in ([key, "MISSING"], [dict(activity_id=key, rework_task={})]):
            res = self.client.post("/api/simulate/step", json=dict(
                delta_min=420, task_failures=failures))
            self.assertEqual(res.status_code, 400)
            self.assertEqual(main.state.now, -1)
            self.assertEqual(main.state.plan, before)
            self.assertFalse(main.state.pending)
            self.assertFalse(main.state.seen)
            self.assertEqual(main.logs, audit)
        self.post("simulate/step", dict(delta_min=420))
        self.post("simulate/step", dict(delta_min=1))
        self.assertEqual(main.state.now, 411)
        self.assertEqual(main.state.seen, {"D"})
        self.assertEqual(main.state.pending, ["CREW_UNAVAILABLE"])

    def test_queued_event(self):
        d = small()
        d["events"] = [
            dict(
                event_id="D",
                time_min=240,
                event_type="CREW_UNAVAILABLE",
                payload=dict(crew_id="C03", start=240, end=1000, reason="sick"),
            )
        ]
        self.post("scenario/load", d)
        self.post("schedule/optimize", dict(iterations=1))
        y = self.post("simulate/step", dict(delta_min=500))
        self.assertEqual(y["current_time_min"], 240)
        self.assertTrue(y["requires_replan"])
        x = self.post("schedule/reoptimize", dict(iterations=1))["assignments"][0]
        self.assertTrue("C03" not in x["crew_ids"] or x[S] >= 1000)

    def test_window_shift(self):
        d = small()
        d["projects"][0]["activities"][0]["window_id"] = "COMMS_KU"
        self.post("scenario/load", d)
        x = self.post("schedule/optimize", dict(iterations=1))["assignments"][0]
        t = x[S] + 15
        self.event(
            "WINDOW_SHIFT", t, dict(window_id="COMMS_KU", new_intervals=[[810, 1000]])
        )
        y = self.post("schedule/reoptimize", dict(iterations=1))["assignments"][0]
        self.assertGreaterEqual(y["segments"][1]["start"], 810)

    def test_power_advance_notice(self):
        x = self.mini()
        t = x[S] + 11
        self.event(
            "POWER_DERATING",
            t,
            dict(
                resource_id="POWER_BUS_A",
                profile=[dict(start=t + 14, end=t + 100, capacity=0)],
            ),
        )
        y = self.post("schedule/reoptimize", dict(iterations=1))["assignments"][0]
        self.assertEqual(y["segments"][0]["end"], x[S] + 20)
        self.assertGreaterEqual(y["segments"][1]["start"], t + 100)

    def test_handover(self):
        x = self.mini()
        t = x[S] + 20
        self.event(
            "CREW_UNAVAILABLE",
            t,
            dict(crew_id=x["crew_ids"][0], start=t, end=5760, reason="sick"),
        )
        y = self.post("schedule/reoptimize", dict(iterations=1))["assignments"][0]
        self.assertEqual(y["segments"][0]["crew_ids"], x["crew_ids"])
        self.assertNotEqual(y["segments"][1]["crew_ids"], x["crew_ids"])

    def test_errors(self):
        self.mini()
        self.assertEqual(
            self.client.post(
                "/api/schedule/optimize",
                json={"distribution_override": {"type": "fake"}},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/schedule/optimize", json={"time_budget_sec": 0}
            ).status_code,
            408,
        )
        d = small()
        d["crew"] = []
        d["windows"]["protected_blocks"] = []
        self.post("scenario/load", d)
        self.assertEqual(
            self.client.post(
                "/api/schedule/optimize", json={"iterations": 1}
            ).status_code,
            422,
        )
