import argparse, resource, threading
from copy import deepcopy
from contextlib import contextmanager
from pathlib import Path
import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from solver import Budget, NoPlan, solve
from planner import started, S, E
from model import Model, starter, read, require
from simulation import evaluate, Samples
from insights import explain, snapshot
from events import apply

app = FastAPI(title="CHRONOS", version="1.0.0")
mutex = threading.Lock()
logs = []


class Busy(Exception):
    pass


class Mission:
    def __init__(self):
        self.b = None
        self.source = None
        self.plan = {}
        self.now = -1
        self.report = {}
        self.previous = {}
        self.seen = set()
        self.pending = []
        self.faults = []
        self.profile = None
        self.override = None
        self.fatigue = False
        self.policy = "REACTIVE_ORDER"
        self.preview = None
        self.result = {}

    def log(self, kind, message, **data):
        self.__dict__.get("_audit", logs).append(
            dict(
                id=len(logs) + len(getattr(self, "_audit", [])) + 1,
                time_min=max(self.now, 0),
                kind=kind,
                message=message,
                data=data,
            )
        )

    def active(self):
        if not self.b:
            raise NoPlan("Load a scenario first")

    def planned(self):
        self.active()
        if not self.plan:
            raise NoPlan("Optimize first")

    def progress(self, plan, report, history):
        self.preview = (
            plan,
            dict(report, robustness_est=report["robustness"]),
            history.copy(),
        )


state = Mission()


@contextmanager
def writing():
    if not mutex.acquire(False):
        raise Busy()
    try:
        yield
    finally:
        state.preview = None
        mutex.release()


async def error(request, exc):
    code, name = 400, "INVALID_SCHEMA"
    if isinstance(exc, NoPlan):
        code, name = 422, "INFEASIBLE"
    if isinstance(exc, Budget):
        code, name = 408, "TIME_BUDGET_EXCEEDED"
    if isinstance(exc, Busy):
        code, name = 503, "BUSY"
    return JSONResponse(
        dict(error=name, message=str(exc) or name, details={}), status_code=code
    )


for typ in (
    RequestValidationError,
    KeyError,
    TypeError,
    ValueError,
    AttributeError,
    IndexError,
    NoPlan,
    Budget,
    Busy,
    OverflowError,
):
    app.add_exception_handler(typ, error)


@app.get("/api/health")
def health():
    return dict(
        status="ok",
        solver_version="1.0.0",
        rss_mb=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024,
        busy=mutex.locked(),
    )


@app.get("/api/synthetic")
def large():
    from benchmark import synthetic

    return synthetic()


@app.get("/api/session")
def session():
    return (
        dict(
            scenario=state.source,
            plan=state.result,
            fatigue=state.fatigue,
            policy=state.policy,
        )
        if state.source
        else {}
    )


@app.get("/api/demo")
def demo():
    return dict(
        scenario=starter(),
        events=read("events_stream")["events"],
        examples=read("distribution_schema_examples")["examples"],
    )


@app.post("/api/scenario/load")
def load(req: dict):
    global state
    with writing():
        b = Model(req)
        new = Mission()
        new.source = deepcopy(req)
        new.b = b
        new.profile = req.get("penalty_profile") or read("penalty_profile_example")
        for ev in req.get("events", []):
            if ev["time_min"] <= 0:
                apply(new.source, b, {}, ev, 0, new.faults)
                new.seen.add(ev["event_id"])
                b = new.b = Model(new.source)
        state = new
        state.log("LOAD", "Loaded " + req["scenario_id"])
        return dict(
            status="loaded",
            scenario_id=req["scenario_id"],
            crew_count=len(b.crew),
            project_count=len(b.orders),
            activity_count=len(b.a),
        )


def optimize(req, replan):
    with writing():
        state.active()
        if replan:
            state.planned()
        require(
            req.get("scenario_id", state.source["scenario_id"])
            == state.source["scenario_id"],
            "Unknown scenario",
        )
        old = state.plan if replan else {}
        now = req.get("current_time_min", state.now) if replan else -1
        require(not replan or now >= state.now, "Cannot rewind clock")
        require(replan or state.now < 0, "Use reoptimize after mission start")
        profile = req.get("penalty_profile") or state.profile
        override = req.get("distribution_override")
        if override is None:
            override = profile.get("distribution_override")
        b = Model(state.source, override)
        opts = dict(req, penalty_profile=profile)
        opts.setdefault(
            "fatigue_bonus_enabled",
            state.fatigue if replan else profile.get("fatigue_bonus_enabled", False),
        )
        opts.setdefault("policy_preference", state.policy)
        result = solve(b, opts, old, now, state.progress)
        plan = {x["activity_id"]: x for x in result["assignments"]}
        if old:

            def points(xs):
                return sum(
                    p["priority_weight"]
                    for p in b.d["projects"]
                    if all(i in xs for i in b.orders[p["project_id"]])
                )

            reason = ", ".join(state.pending) or "Updated reserves"
            diff = []
            for i in sorted(set(old) | set(plan)):
                x = old.get(i, {})
                y = plan.get(i, {})
                if any(x.get(k) != y.get(k) for k in (S, E, "crew_ids", "mode_id")):
                    diff.append(
                        dict(
                            activity_id=i,
                            old_start=x.get(S),
                            new_start=y.get(S),
                            old_crew=x.get("crew_ids"),
                            new_crew=y.get("crew_ids"),
                            reason=reason,
                        )
                    )
            result.update(
                diff_summary=diff,
                utility_retained_pct=round(100 * points(plan) / max(1, points(old)), 2),
                deferred_or_dropped=result["dropped_optional_projects"],
                robustness_before=state.report.get("robustness_est"),
            )
        state.previous = old
        state.plan = plan
        state.b = b
        state.now = now
        state.profile = profile
        state.override = override
        state.fatigue = result["fatigue_bonus_enabled"]
        state.policy = result["policy_type"]
        state.result = result
        state.report = result["self_reported_metrics"]
        state.pending = []
        for key in ("_resume", "_restart"):
            state.source.pop(key, None)
        state.source["_prefixes"] = [
            x
            for x in state.source.get("_prefixes", [])
            if not b.a[x["activity_id"]]["preemptible"]
        ]
        state.log(
            "REOPTIMIZE" if old else "OPTIMIZE",
            f"{len(plan)} tasks reserved in {result['solve_time_ms']} ms",
            dropped=result["dropped_optional_projects"],
            churn=result["churn_score"],
            robustness=result["robustness_after"],
            decisions=result.get("diff_summary", []),
        )
        return result


@app.post("/api/schedule/optimize")
def baseline(req: dict):
    return optimize(req, False)


@app.post("/api/schedule/reoptimize")
def reopt(req: dict):
    return optimize(req, True)


@app.post("/api/schedule/evaluate")
def assess(req: dict):
    with writing():
        state.planned()
        n = req.get("num_samples", 2000)
        require(isinstance(n, int) and 1 <= n <= 20000, "Invalid sample count")
        sm = Samples(
            state.b,
            n,
            req.get("seed", 99101),
            req.get("include_correlated_shocks", True),
        )
        result = evaluate(
            state.b,
            state.plan,
            sm,
            state.profile,
            state.now,
            state.fatigue,
            policy=state.policy,
        )
        state.report = dict(result, robustness_est=result["robustness"])
        state.result["self_reported_metrics"] = state.report
        state.log("EVALUATE", f"{n} seeded rollouts", robustness=result["robustness"])
        return result


def dispatch(state, plan, now, actual):
    metrics, clock = evaluate(
        state.b,
        plan,
        Samples(state.b, 1, 0),
        state.profile,
        state.now,
        state.fatigue,
        actual,
        state.policy,
    )
    for i, (s, h) in clock.items():
        x = plan[i]
        if started(x, state.now) and x[E] <= state.now:
            continue
        x["realized_start_min"] = s if s <= now else None
        if s > now:
            continue
        x[S] = x["earliest_dispatch_min"] = s
        x[E] = h
    return metrics


def inject_events(state, req):
    state.active()
    now = req["current_time_min"]
    require(
        isinstance(now, int) and max(0, state.now) <= now <= state.b.H, "Invalid clock"
    )
    d = deepcopy(state.source)
    plan = deepcopy(state.plan)
    if now > state.now and any("realized_start_min" in x for x in plan.values()):
        dispatch(state, plan, now, {})
    b = state.b
    accepted = []
    rejected = []
    affected = []
    faults = []
    kinds = []
    for ev in req["events"]:
        key = ev["event_id"]
        if key in state.seen or key in accepted or ev["time_min"] > now:
            rejected.append(key)
            continue
        impacted = apply(d, b, plan, ev, now, faults)
        affected += impacted
        accepted.append(key)
        kinds.append(ev["event_type"])
        b = Model(d, state.override)
    state.b = b
    state.source = d
    state.now = now
    state.plan = plan
    state.seen.update(accepted)
    state.faults.extend(faults)
    state.pending.extend(kinds)
    state.log(
        "EVENT",
        ", ".join(kinds) or "No new event",
        accepted=accepted,
        rejected=rejected,
        affected=affected,
        faults=faults,
    )
    return dict(
        status="applied",
        current_time_min=now,
        locked_activity_count=sum(started(x, now) for x in plan.values()),
        affected_active_ids=affected,
        events_accepted=accepted,
        events_rejected=rejected,
        violations=faults,
    )


@app.post("/api/events/inject")
def inject(req: dict):
    with writing():
        return inject_events(state, req)


@app.post("/api/simulate/step")
def step(req: dict):
    global state
    with writing():
        state.planned()
        staged = deepcopy(state)
        staged._audit = []
        result = advance(req, staged)
        entries = staged.__dict__.pop("_audit")
        state = staged
        logs.extend(entries)
        return result


def advance(req, state):
    require(isinstance(req.get("task_failures", []), list), "Invalid failures")
    delta = req["delta_min"]
    now = max(0, state.now) + delta
    require(
        isinstance(delta, int) and delta >= 0 and now <= state.b.H, "Invalid step"
    )
    # Stop at the first queued decision epoch so dispatch never crosses
    # an unprocessed disruption. A repeated event ID is idempotent.
    stream = [
        ev
        for ev in state.source.get("events", [])
        if ev["event_id"] not in state.seen and state.now < ev["time_min"] <= now
    ]
    if stream:
        now = min(ev["time_min"] for ev in stream)
    elapsed = now - max(0, state.now)
    actual = req.get("realized_durations", {})
    require(
        all(
            i in state.plan and isinstance(v, int) and v > 0
            for i, v in actual.items()
        ),
        "Invalid durations",
    )
    metrics = dispatch(state, state.plan, now, actual)
    state.now = now
    if stream:
        inject_events(state, dict(
                current_time_min=now,
                events=[ev for ev in stream if ev["time_min"] == now],
            )
        )
    for ev in req.get("task_failures", []):
        if isinstance(ev, str):
            require(ev in state.plan, "Unknown failed activity")
            state.plan[ev]["failed"] = True
            state.pending.append("TASK_FAILURE")
        else:
            inject_events(state, dict(
                    current_time_min=now,
                    events=[
                        dict(
                            event_id="failure-" + str(len(logs) + len(state._audit)),
                            time_min=now,
                            event_type="TASK_FAILURE",
                            payload=ev,
                        )
                    ],
                )
            )
    state.log("STEP", f"Advanced {elapsed} minutes", actuals=actual)
    return dict(
        current_time_min=now,
        requires_replan=bool(state.pending),
        completed_ids=[
            i for i, x in state.plan.items() if started(x, now) and x[E] <= now and not x.get("failed")
        ],
        active_ids=[i for i, x in state.plan.items() if started(x, now) and now < x[E]],
        failed_ids=[i for i, x in state.plan.items() if x.get("failed")],
        violations=list(metrics["hard_violation_breakdown"]) + state.faults,
    )


@app.get("/api/schedule/explain")
def why(activity_id: str):
    state.planned()
    return explain(state.b, state.plan, activity_id, state.profile, state.report)


@app.get("/api/visualization/snapshot")
def view():
    state.active()
    plan, metrics, history = state.preview or (state.plan, state.report, [])
    return dict(
        snapshot(state.b, plan, state.now, metrics),
        busy=mutex.locked(),
        incumbents=history,
        assignments=list(plan.values()),
        faults=state.faults,
    )


@app.get("/api/logs")
def audit(since_id: int = 0):
    return dict(entries=logs[max(0, since_id) :])


app.mount("/", StaticFiles(directory=Path(__file__).parent / "web", html=True))
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", default=8000, type=int)
    uvicorn.run(app, **vars(parser.parse_args()))
