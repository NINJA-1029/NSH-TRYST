import random, time
from itertools import combinations
import numpy as np
from scipy.stats import t as student_t
from model import read, sequences
from planner import S, E, Search, churn
from simulation import Samples, evaluate


class NoPlan(Exception):
    pass


class Budget(Exception):
    pass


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
    deadline = begin + budget * 0.95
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
    frontier = {}

    def retain(row):
        value, plan, report, change = row
        projects = frozenset(k for k, ids in b.orders.items() if all(i in plan for i in ids))
        point = (report["robustness"], report["net_utility"], report["wellness"],
                 -change, -report["cvar_95_loss"])

        def dominates(a, b):
            return a != b and all(x >= y for x, y in zip(a, b))

        if projects in frontier and frontier[projects][1][0] >= value:
            return
        if any(dominates(q, point) for q, _ in frontier.values()):
            return
        for key, (q, _) in list(frontier.items()):
            if dominates(point, q):
                del frontier[key]
        frontier[projects] = point, row
        if len(frontier) > 8:
            del frontier[min(frontier, key=lambda k: frontier[k][1][0])]

    guard = min(budget * 0.24, max(0.20, size * 0.003))

    def consider(plan):
        nonlocal high, best, iters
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
        retain(leaders[-1])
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
        # Rebuild the calendar from the retained projects. Inserting a
        # concatenated pair backtracks both projects if the second fails.
        core = best[0]
        optional = [p["project_id"] for p in b.d["projects"]
                    if not p["mandatory"] and not p.get("_opp")]
        missing = [k for k in optional if all(i not in core for i in b.orders[k])]
        selected = [k for k in optional if all(i in core for i in b.orders[k])]

        def extend(base, projects):
            extra = Search(b, {}, now, profile, seed, 6, deadline - guard, fatigue)
            for i, x in base.items():
                extra.plan[i] = x
                extra.book(x)
                extra.buffers[i] = max(0, int(b.dur[i, x["mode_id"]][5] - (x[E] - x[S])))
            ids = [i for k in projects for i in b.orders[k]]
            extra.left = max(22, 2 * len(ids))
            if extra.insert(ids, 0, 6):
                result = dict(sorted(extra.plan.items(), key=lambda pair: pair[1][S]))
                consider(result)
                return result

        growing = core
        for k in missing:
            if time.monotonic() >= deadline - guard:
                break
            single = extend(core, [k])
            if growing is core:
                growing = single or growing
            else:
                growing = extend(growing, [k]) or growing
        for drop in selected:
            base = {i: x for i, x in core.items() if i not in b.orders[drop]}
            for pair in combinations(missing, 2):
                if time.monotonic() >= deadline - guard:
                    break
                extend(base, pair)
    # Keep alternative portfolios in the paired race alongside strong
    # timing variants of the same portfolio.
    for _, row in frontier.values():
        if not any(row[1] is other[1] for other in leaders):
            leaders.append(row)
    leaders.sort(key=lambda row: -row[0])
    if not best:
        if time.monotonic() >= deadline:
            raise Budget()
        raise NoPlan("Search could not place required work in " + str(failed))
    race = dict(screen_seed=seed, screen_trials=samples.n,
                batch_seeds=[], trials=[0] * len(leaders), eliminated=[],
                stopping_reason="single candidate", reporting_seed=seed + 991,
                reporting_trials=0, selection_bias_possible=True)
    if variant != "mean" and len(leaders) > 1:
        active = list(range(len(leaders)))
        scores = [[] for _ in leaders]
        race["stopping_reason"] = "batch limit"
        # Independent batches keep the paired differences aligned even when
        # a candidate drops out. Each score includes its own empirical CVaR.
        for batch in range(6):
            shared = Samples(b, samples.n, seed + 772 + batch, variant != "independent")
            checks = {}
            for i in active:
                if time.monotonic() >= deadline - guard * 0.55:
                    break
                _, candidate, _, change = leaders[i]
                checks[i] = evaluate(b, candidate, shared, profile, now, fatigue, policy=policy)
                race["trials"][i] += shared.n
            race["batch_seeds"].append(shared.seed)
            if len(checks) != len(active):
                race["stopping_reason"] = "reporting reserve"
                break
            for i in active:
                scores[i].append(score(checks[i], leaders[i][3], profile))
            winner = max(active, key=lambda i: np.mean(scores[i]))
            best = leaders[winner][1], checks[winner], leaders[winner][3]
            race["winner"] = winner
            if batch >= 2:
                for i in active.copy():
                    if i == winner:
                        continue
                    diff = np.subtract(scores[winner], scores[i])
                    # Bonferroni adjustment for four looks and all pairs.
                    pairs = len(leaders) * (len(leaders) - 1) // 2
                    margin = student_t.ppf(1 - .025 / (4 * pairs), batch) * (
                        diff.std(ddof=1) / np.sqrt(len(diff)))
                    if diff.mean() > margin:
                        active.remove(i)
                        race["eliminated"].append(i)
                if len(active) == 1:
                    race["stopping_reason"] = "separated"
                    break
    plan, report, ch = best
    if reported > 0 and time.monotonic() < deadline - guard * 0.25:
        report = evaluate(
            b, plan, Samples(b, reported, race["reporting_seed"]),
            profile, now, fatigue, policy=policy,
        )
        race.update(reporting_trials=reported, selection_bias_possible=False)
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
            portfolios=[sorted(k) for k in frontier],
            selection=race,
            iterations=iters,
            nodes=nodes,
            incumbents=history,
            seed=seed,
        ),
    )
    return result
