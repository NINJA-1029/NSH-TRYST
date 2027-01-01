import random, time
from model import read, sequences
from planner import S, E, Search, churn
from simulation import Samples, evaluate


class NoPlan(Exception):
    pass


from limits import Budget, expires, checkpoint


def score(report, ch, profile):
    w = profile["objective_weights"]
    return (
        w["robustness"] * report["robustness"]
        + w["utility"] * report["net_utility"]
        + w["wellness_bonus"] * report["wellness"]
        - w["cvar_penalty"]
        * min(1, report["cvar_95_loss"] / profile.get("H_ref_min", 240))
        - w["churn_penalty"] * ch
    )


def repair(b, xs, risks, old, now, profile, seed, deadline, fatigue):
    """Cut a failure-prone activity and regenerate its dependent suffix."""
    if not risks:
        return
    rng = random.Random(seed)
    target = rng.choice(risks[:2])["activity_id"]
    drop = {target}
    if seed % 2 and b.pre[target]:
        drop.add(b.pre[target][0]["src"])
    for i in b.orders[b.p[target]["project_id"]]:
        if any(e["src"] in drop for e in b.pre[i]):
            drop.add(i)
    neighbor = []
    if seed % 4 >= 2:
        pivot = xs[target]
        nearby = [
            i
            for i, y in xs.items()
            if i not in drop
            and b.p[i] != b.p[target]
            and y[S] // 1440 == pivot[S] // 1440
            and y[S] > now
            and y["crew_ids"]
        ]
        nearby.sort(key=lambda i: abs(xs[i][S] - pivot[S]))
        if nearby:
            chosen = rng.choice(nearby[:2])
            displaced = {chosen}
            for i in b.orders[b.p[chosen]["project_id"]]:
                if i in xs and any(e["src"] in displaced for e in b.pre[i]):
                    displaced.add(i)
            neighbor = [
                i for i in b.orders[b.p[chosen]["project_id"]] if i in displaced
            ]
            drop.update(neighbor)
    if any(xs[i][S] <= now for i in drop):
        return
    search = Search(b, old, now, profile, seed, 7, deadline, fatigue)
    if b.d.get("_resume"):
        return
    for i, x in xs.items():
        if i not in drop and i not in search.plan:
            search.plan[i] = x
            search.book(x)
            search.buffers[i] = max(0, int(b.dur[i, x["mode_id"]][5] - (x[E] - x[S])))
    search.left = 24
    if search.insert(
        [i for i in b.orders[b.p[target]["project_id"]] if i in drop] + neighbor, 0, 7
    ):
        return dict(sorted(search.plan.items(), key=lambda pair: pair[1][S]))


def solve(b, req, old=None, now=-1, progress=None, variant="full"):
    begin = time.monotonic()
    old = old or {}
    budget = float(req.get("time_budget_sec", 5 if old else 30))
    if budget <= 0:
        raise Budget()
    deadline = min(expires.get(), begin + budget * 0.95)
    seed = int(req.get("seed", 42027))
    fatigue = req.get("fatigue_bonus_enabled", False)
    profile = (
        req.get("penalty_profile")
        or b.d.get("penalty_profile")
        or read("penalty_profile_example")
    )
    policy = req.get("policy_preference", "REACTIVE_ORDER")
    if policy not in ("REACTIVE_ORDER", "EARLIEST_SAFE_ASAP", "FIXED_BUFFER"):
        raise ValueError("Invalid policy")
    size = len(b.a)
    samples = Samples(b, 64 if size < 180 else 32, seed, variant != "independent")
    best = None
    high = -1e30
    iters = nodes = 0
    attempts = req.get("iterations", 10 if old else (32 if size < 100 else 12))
    reported = req.get("report_samples", 512 if size < 180 else 128)
    history = []
    seen = set()
    failed = None
    leaders = []
    guard = min(budget * 0.24, max(0.20, size * 0.003))

    def consider(plan):
        nonlocal high, best, iters
        checkpoint()
        key = tuple(
            (i, x[S], tuple(x["crew_ids"]), x["mode_id"]) for i, x in plan.items()
        )
        if key in seen or (best and time.monotonic() >= deadline - guard):
            return
        seen.add(key)
        iters += 1
        ch = churn(old, plan, now, profile)
        report = evaluate(b, plan, samples, profile, now, fatigue, policy=policy)
        value = score(report, ch, profile)
        if variant == "mean":
            value = (
                sum(b.p[i]["priority_weight"] / len(b.p[i]["activities"]) for i in plan)
                - ch * 100
            )
        leaders.append((value, plan, report, ch))
        leaders.sort(key=lambda row: -row[0])
        del leaders[5:]
        if value > high:
            best = (plan, report, ch)
            high = value
            history.append(
                dict(
                    ms=round((time.monotonic() - begin) * 1000),
                    objective=value,
                    activities=len(plan),
                    robustness=report["robustness"],
                )
            )
            if progress:
                progress(plan, report, history)

    for j in range(attempts):
        if time.monotonic() >= deadline - (guard if best else 0):
            break
        level = 0 if variant == "mean" else [6, 7, 5, 6, 7, 4, 6, 0][j % 8]
        search = Search(b, old, now, profile, seed + j, level, deadline, fatigue)
        plan = search.run(j)
        nodes += search.nodes
        if plan is None:
            failed = search.failed
            continue
        if old and not b.d.get("_resume"):
            # The incumbent manifest, with and without newly offered science,
            # competes against repacking all optional work.
            keep = {b.p[i]["project_id"] for i in old}
            for offers in (False, True):
                retained = {
                    i: x
                    for i, x in plan.items()
                    if b.p[i]["mandatory"]
                    or b.p[i]["project_id"] in keep
                    or (offers and b.p[i].get("_opp"))
                }
                if retained:
                    consider(retained)
        consider(plan)
        if variant != "mean" and time.monotonic() < deadline - guard:
            reduced = {
                i: x
                for i, x in plan.items()
                if b.p[i]["mandatory"] or x[S] <= now or b.p[i].get("_opp")
            }
            if (
                reduced
                and len(reduced) < len(plan)
                and not b.d.get("_resume")
                and not old
            ):
                consider(reduced)
            if best and time.monotonic() < deadline - guard:
                patch = repair(
                    b,
                    best[0],
                    best[1]["top_risk_activities"],
                    old,
                    now,
                    profile,
                    seed + j,
                    deadline,
                    fatigue,
                )
                if patch and time.monotonic() < deadline - guard:
                    consider(patch)
    # Revisit the current incumbent even when subsequent restarts fail.
    if best and variant != "mean" and not old:
        for j in range(min(attempts, 16)):
            if time.monotonic() >= deadline - guard:
                break
            patch = repair(
                b,
                best[0],
                best[1]["top_risk_activities"],
                old,
                now,
                profile,
                seed + 400 + j,
                deadline,
                fatigue,
            )
            if patch and time.monotonic() < deadline - guard:
                consider(patch)
        # Price one optional project at a time against the protected core.
        core = best[0]
        for p in b.d["projects"]:
            if time.monotonic() >= deadline - guard:
                break
            ids = b.orders[p["project_id"]]
            if p["mandatory"] or any(i in core for i in ids):
                continue
            extra = Search(b, {}, now, profile, seed, 6, deadline, fatigue)
            for i, x in core.items():
                extra.plan[i] = x
                extra.book(x)
                extra.buffers[i] = max(
                    0, int(b.dur[i, x["mode_id"]][5] - (x[E] - x[S]))
                )
            extra.left = 22
            if extra.insert(ids, 0, 6):
                consider(dict(sorted(extra.plan.items(), key=lambda pair: pair[1][S])))
    if not best:
        if time.monotonic() >= deadline:
            raise Budget()
        raise NoPlan("Search could not place required work in " + str(failed))
    # Independent confirmation race protects against selection on lucky tail samples.
    if (
        variant != "mean"
        and size < 180
        and len(leaders) > 1
        and time.monotonic() < deadline - 0.45
    ):
        confirm = Samples(b, 192, seed + 772, variant != "independent")
        top = -1e30
        for _, candidate, _, change in leaders:
            if time.monotonic() >= deadline - 0.25:
                break
            check = evaluate(
                b, candidate, confirm, profile, now, fatigue, policy=policy
            )
            value = score(check, change, profile)
            if value > top:
                best = (candidate, check, change)
                top = value
    plan, report, ch = best
    if time.monotonic() < deadline - guard * 0.55 and reported > samples.n:
        report = evaluate(
            b,
            plan,
            Samples(b, reported, seed + 991),
            profile,
            now,
            fatigue,
            policy=policy,
        )
    dropped = [
        k
        for k, ids in b.orders.items()
        if not b.p[ids[0]]["mandatory"] and not all(i in plan for i in ids)
    ]
    accepted = [
        k for k, ids in b.orders.items() if b.p[ids[0]].get("_opp") and k not in dropped
    ]
    result = dict(
        status="REOPTIMIZED" if old else "OPTIMAL_OR_ANYTIME",
        solve_time_ms=round(1000 * (time.monotonic() - begin)),
        policy_type=policy,
        assignments=list(plan.values()),
        resource_sequences=sequences(plan),
        dropped_optional_projects=dropped,
        accepted_opportunistic=accepted,
        locked_activity_count=sum(x[S] <= now for x in plan.values()),
        churn_score=ch,
        robustness_after=report["robustness"],
        self_reported_metrics=dict(report, robustness_est=report["robustness"]),
        fatigue_bonus_enabled=fatigue,
        metadata=dict(
            solver_engine="CHRONOS • calendar search + paired scenario repair",
            iterations=iters,
            nodes=nodes,
            incumbents=history,
            seed=seed,
        ),
    )
    return result
