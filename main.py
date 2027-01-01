import argparse, resource, threading, time
from limits import RequestBudget, checkpoint
from model import sequences
from planner import churn, Search
from copy import deepcopy
from itertools import count

revisions = count(1)
from contextlib import contextmanager
from pathlib import Path
import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from solver import Budget, NoPlan, solve
from planner import S, E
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
        self.mission_revision = next(revisions)
        self.solve_revision = 0
        self.plan_revision = 0
        self.exportable = False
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
        logs.append(
            dict(
                id=len(logs) + 1,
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
committed = state


@contextmanager
def writing():
    global committed
    if not mutex.acquire(False):
        raise Busy()
    try:
        yield
        # Publish one detached object. Readers retain their original revision
        # while a writer changes the live mission.
        state.preview = None
        if state.plan_revision == committed.plan_revision and (
            state.now != committed.now or state.plan != committed.plan
        ):
            state.exportable = False
        committed = deepcopy(state)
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
    state = committed
    return (
        dict(
            mission_revision=state.mission_revision,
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
            mission_revision=new.mission_revision,
            scenario_id=req["scenario_id"],
            crew_count=len(b.crew),
            project_count=len(b.orders),
            activity_count=len(b.a),
        )


def verified(b, plan, old, now, profile):
    # Replay each mutable assignment through the calendar with zero buffers.
    replay = Search(b, old, now, profile, 0, 0, float("inf"))
    if any(plan.get(i) != x for i, x in replay.plan.items()):
        return False
    replay.old = dict(plan)
    for project in b.d["projects"]:
        ids = b.orders[project["project_id"]]
        if not project["mandatory"] and not any(i in plan for i in ids):
            continue
        for i in ids:
            checkpoint()
            if i not in plan:
                return False
            if i in replay.plan:
                continue
            x = plan[i]
            if i in b.d.get("_resume", {}):
                suffix = x["segments"][-1]
                x = dict(x, planned_start_min=suffix["start"], crew_ids=suffix["crew_ids"],
                         segments=[suffix], _suffix=True)
                replay.old[i] = x
            if not any(s == x[S] and s + duration == x[E] and list(team) == x["crew_ids"]
                       and mode == x["mode_id"]
                       for _, s, duration, team, mode in replay.choices(i, 0)):
                return False
            replay.book(x)
            replay.plan[i] = plan[i]
    return True


def optimize(req, replan):
    timer = RequestBudget(req.get("time_budget_sec", 5 if replan else 30))
    with writing():
        state.active()
        if replan:
            state.planned()
        require(
            req.get("scenario_id", state.source["scenario_id"])
            == state.source["scenario_id"],
            "Unknown scenario",
        )
        state.solve_revision = next(revisions)
        old = state.plan if replan else {}
        now = req.get("current_time_min", state.now) if replan else -1
        require(not replan or now >= state.now, "Cannot rewind clock")
        require(replan or state.now < 0, "Use reoptimize after mission start")
        profile = req.get("penalty_profile") or state.profile
        override = req.get("distribution_override")
        if override is None:
            override = profile.get("distribution_override")
        b = timer.run(Model, state.source, override)
        opts = dict(req, penalty_profile=profile)
        opts.setdefault(
            "fatigue_bonus_enabled",
            state.fatigue if replan else profile.get("fatigue_bonus_enabled", False),
        )
        opts.setdefault("policy_preference", state.policy)
        saved = []
        owner = state

        def publish(plan, metrics, history):
            if not verified(b, plan, old, now, profile):
                return
            dropped = [k for k, ids in b.orders.items() if not all(i in plan for i in ids)]
            fallback = dict(
                status="REOPTIMIZED" if old else "OPTIMAL_OR_ANYTIME",
                policy_type=opts["policy_preference"], assignments=list(plan.values()),
                resource_sequences=sequences(plan), dropped_optional_projects=dropped,
                accepted_opportunistic=[k for k, ids in b.orders.items()
                                        if k not in dropped and b.p[ids[0]].get("_opp")],
                locked_activity_count=sum(
                    x.get("realized_start_min", x[S]) is not None and x[S] <= now
                    for x in plan.values()
                ),
                churn_score=churn(old, plan, now, profile),
                robustness_after=metrics["robustness"],
                self_reported_metrics=dict(metrics, robustness_est=metrics["robustness"]),
                fatigue_bonus_enabled=opts["fatigue_bonus_enabled"],
                metadata=dict(timed_out=True, incumbents=history.copy(),
                              seed=opts.get("seed", 42027)))
            JSONResponse(fallback)
            checkpoint()
            saved[:] = [fallback]
            owner.progress(plan, metrics, history)

        def search():
            result = solve(b, opts, old, now, publish)
            plan = {x["activity_id"]: x for x in result["assignments"]}
            if not verified(b, plan, old, now, profile):
                raise Budget()
            return result

        try:
            result = timer.run(search)
        except Budget:
            if not saved:
                raise
            result = saved[-1]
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
        revision = next(revisions)
        result.update(mission_revision=state.mission_revision,
                      solve_revision=state.solve_revision, plan_revision=revision,
                      current_time_min=max(0, now))
        result["solve_time_ms"] = round(1000 * (time.monotonic() - timer.start))
        response = JSONResponse(result)
        if time.monotonic() >= timer.end:
            raise Budget()
        state.plan_revision = revision
        state.exportable = True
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
        return response


@app.post("/api/schedule/optimize")
def baseline(req: dict):
    return optimize(req, False)


@app.post("/api/schedule/reoptimize")
def reopt(req: dict):
    return optimize(req, True)


@app.post("/api/schedule/evaluate")
def assess(req: dict):
    timer = RequestBudget(req.get("time_budget_sec", 30))
    with writing():
        state.planned()
        n = req.get("num_samples", 2000)
        require(isinstance(n, int) and 1 <= n <= 20000, "Invalid sample count")
        sm = timer.run(Samples,
            state.b,
            n,
            req.get("seed", 99101),
            req.get("include_correlated_shocks", True),
        )
        result = timer.run(evaluate,
            state.b,
            state.plan,
            sm,
            state.profile,
            state.now,
            state.fatigue,
            None, state.policy,
        )
        response = JSONResponse(result)
        if time.monotonic() >= timer.end:
            raise Budget()
        state.report = dict(result, robustness_est=result["robustness"])
        state.plan_revision = next(revisions)
        state.result.update(plan_revision=state.plan_revision,
                            self_reported_metrics=state.report,
                            robustness_after=result["robustness"],
                            assignments=list(state.plan.values()),
                            resource_sequences=sequences(state.plan),
                            current_time_min=max(0, state.now))
        state.exportable = True
        state.log("EVALUATE", f"{n} seeded rollouts", robustness=result["robustness"])
        return response


def inject_events(req):
    state.active()
    now = req["current_time_min"]
    require(
        isinstance(now, int) and max(0, state.now) <= now <= state.b.H, "Invalid clock"
    )
    d = deepcopy(state.source)
    plan = deepcopy(state.plan)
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
    state.exportable = False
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
        locked_activity_count=sum(
                    x.get("realized_start_min", x[S]) is not None and x[S] <= now
                    for x in plan.values()
                ),
        affected_active_ids=affected,
        events_accepted=accepted,
        events_rejected=rejected,
        violations=faults,
    )


@app.post("/api/events/inject")
def inject(req: dict):
    with writing():
        return inject_events(req)


@app.post("/api/simulate/step")
def step(req: dict):
    with writing():
        state.planned()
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
        metrics, clock = evaluate(
            state.b,
            state.plan,
            Samples(state.b, 1, 0),
            state.profile,
            state.now,
            state.fatigue,
            actual,
            state.policy,
        )
        for i, (s, h) in clock.items():
            x = state.plan[i]
            if x[E] <= state.now or s > now:
                continue
            x[S] = x["earliest_dispatch_min"] = s
            x[E] = h
        state.now = now
        if stream:
            inject_events(
                dict(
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
                inject_events(
                    dict(
                        current_time_min=now,
                        events=[
                            dict(
                                event_id="failure-" + str(len(logs)),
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
                i for i, x in state.plan.items() if x[E] <= now and not x.get("failed")
            ],
            active_ids=[i for i, x in state.plan.items() if x[S] <= now < x[E]],
            failed_ids=[i for i, x in state.plan.items() if x.get("failed")],
            violations=list(metrics["hard_violation_breakdown"]) + state.faults,
        )


@app.get("/api/schedule/explain")
def why(activity_id: str):
    state.planned()
    return explain(state.b, state.plan, activity_id, state.profile, state.report)


@app.get("/api/schedule/export")
def export(mission_revision: int, plan_revision: int):
    current = committed
    require(current.exportable and current.mission_revision == mission_revision
            and current.plan_revision == plan_revision, "Refresh the committed plan")
    return current.result


@app.get("/api/visualization/snapshot")
def view(previews: bool = True):
    current = committed
    current.active()
    live = state
    preview = live.preview if previews and live.mission_revision == current.mission_revision else None
    plan, metrics, history = preview or (current.plan, current.report, [])
    return dict(
        snapshot(current.b, plan, current.now, metrics),
        mission_revision=current.mission_revision,
        solve_revision=live.solve_revision if preview else current.result.get("solve_revision", 0),
        plan_revision=None if preview or not current.exportable else current.plan_revision,
        preview=bool(preview),
        busy=mutex.locked(),
        incumbents=history,
        assignments=list(plan.values()),
        faults=current.faults,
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
