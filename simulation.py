"""Seeded sample-average evaluation on a fixed resource order."""

import math
from collections import defaultdict
from zlib import crc32
import numpy as np
from scipy.special import ndtr
from distributions import quantile
from model import penalty, runs, mask, spans
from planner import S, E


class Samples:
    def __init__(self, b, n, seed, correlated=True):
        self.b = b
        self.n = n
        self.seed = seed
        self.cache = {}
        rng = np.random.default_rng(seed)
        z = rng.standard_normal((len(b.factors), n))
        if correlated and b.corr is not None:
            v, U = np.linalg.eigh(b.corr)
            z = ((U * np.sqrt(v.clip(min=0))) @ U.T) @ z
        self.factors = dict(zip(b.factors, z)) if correlated else {}

    def draw(self, key, a, d, failure=0):
        if key not in self.cache:
            rng = np.random.default_rng([self.seed, crc32(str(key).encode())])
            z = rng.standard_normal(self.n)
            if a.get("latent_factor") in self.factors:
                rho = a.get("rho", 0)
                z = (
                    rho * self.factors[a["latent_factor"]]
                    + math.sqrt(1 - rho * rho) * z
                )
            values = quantile(d, ndtr(z))
            # No rework distribution in the mode schema. Budget one immediate repeat.
            if failure:
                values = values * (1 + (rng.random(self.n) < failure).astype(int))
            self.cache[key] = values
        return self.cache[key]


def wellness(b, plan):
    usage = defaultdict(int)
    for x in list(plan.values()) + [
        v for v in b.d.get("_prefixes", []) if not b.a[v["activity_id"]]["preemptible"]
    ]:
        for g in spans(x):
            for c in g["crew_ids"]:
                usage[c, g["start"] // 1440] += g["end"] - g["start"]
    loads = [
        usage[c, d]
        for c in b.crew
        for d in b.days
        if b.free[c] & mask(1440 * d, 1440 * (d + 1))
    ]
    return (
        max(
            0,
            1
            - float(np.std(loads))
            / (0.5 * max(c["max_work_min_day"] for c in b.crew.values())),
        )
        if len(loads) > 1
        else 1.0
    )


def next_open(f, d, H):
    starts = runs(f, d)
    buf = np.frombuffer(starts.to_bytes((H + 7) // 8, "little"), np.uint8)
    allowed = np.unpackbits(buf, bitorder="little")[:H]
    return np.r_[
        np.minimum.accumulate(np.where(allowed, np.arange(H), H)[::-1])[::-1], H
    ]


def overload_hits(over, rows, sl):
    """Count overloaded minutes in each half-open reservation."""
    n, horizon = over.shape
    counts = np.zeros((n, horizon + 1), dtype=np.int32)
    np.cumsum(over, axis=1, out=counts[:, 1:])
    idx = np.arange(n)
    for left, right, demand, task in rows:
        if demand > 0:
            lo = left[sl].clip(0, horizon)
            hi = right[sl].clip(0, horizon)
            yield task, counts[idx, hi] > counts[idx, lo]


def evaluate(
    b,
    plan,
    samples,
    profile,
    now=-1,
    fatigue=False,
    actual=None,
    policy="REACTIVE_ORDER",
):
    n = samples.n
    H = b.H
    start = {}
    end = {}
    last = {}
    fail = {}
    risk = []
    load = defaultdict(lambda: np.zeros(n))
    fc = defaultdict(lambda: np.zeros(n))
    peak = np.zeros(n)
    breakdown = defaultdict(lambda: np.zeros(n, bool))
    loss = np.zeros(n)
    all_loads = defaultdict(list)
    tagged = []
    # Precedence order, breaking ties with the planned reservation order.
    pending = list(sorted(plan, key=lambda i: (plan[i][S], i)))
    order = []
    while pending:
        for i in pending:
            if all(e["src"] in order for e in b.pre[i]):
                break
        else:
            raise ValueError("Incomplete project dependencies")
        pending.remove(i)
        order.append(i)
    for i in order:
        x = plan[i]
        a = b.a[i]
        m = b.mode(x)
        k = i, x["mode_id"]
        crew = x["crew_ids"]
        dur = x[E] - x[S]
        f = b.static[k]
        for c in crew:
            f &= b.free[c]

        def flag(code, cond):
            breakdown[code] |= cond
            fail[i] |= cond

        fail[i] = np.zeros(n, bool)
        locked = x[S] <= now
        t = np.full(
            n,
            x["earliest_dispatch_min"] if policy != "FIXED_BUFFER" else x[S],
            dtype=np.int64,
        )
        edges = []
        for e in b.pre[i]:
            j = e["src"]
            base = (start if e["type"][0] == "S" else end)[j]
            lag = samples.draw(("edge", j, i), e, e["min_lag_dist"])
            if locked or actual is not None:
                lag = np.full(n, b.lag[j, i][0])
            edges.append((e, base, lag))
            if not locked:
                t = np.maximum(
                    t,
                    base
                    + np.ceil(lag - 1e-8).astype(int)
                    - (dur if e["type"][1] == "F" else 0),
                )
        for r in crew + m["unary_resources"]:
            if r in last:
                j = last[r]
                bound = end[j] + b.gap(r, j, i)
                if locked:
                    flag("HC-04" if r in b.crew else "HC-05", bound > t)
                else:
                    t = np.maximum(t, bound)
        if a["tags"]:
            for j in tagged:
                gap = b.flush(b.a[j], a)
                if gap >= 0:
                    if locked:
                        flag("HC-08", end[j] + gap > t)
                    else:
                        t = np.maximum(t, end[j] + gap)
            tagged.append(i)
        if not locked:
            gate = next_open(f, dur, H)
            t = gate[t.clip(0, H)]
            # Existing daily workload may force a slip to another shift.
            for _ in b.days:
                full = np.zeros(n, bool)
                for c in crew:
                    for day in np.unique(t // 1440):
                        if (c, day) in load:
                            full |= (t // 1440 == day) & (
                                load[c, day] + dur > b.crew[c]["max_work_min_day"]
                            )
                full &= t < H
                if not full.any():
                    break
                t[full] = gate[np.minimum(H, (t[full] // 1440 + 1) * 1440)]
        if locked or actual is not None:
            length = np.full(
                n, dur if x[E] <= now else (actual or {}).get(i, dur), dtype=float
            )
        else:
            length = samples.draw(k, a, m["duration_dist"], m["failure_prob"])
        if fatigue:
            for c in crew:
                if c in last:
                    fc[c] *= np.exp(
                        -b.crew[c]["eta_down"] * np.maximum(0, t - end[last[c]])
                    )
            if crew and not locked and actual is None:
                length = length * (
                    1
                    + a.get("gamma", 0.2)
                    * np.maximum.reduce([fc[c] for c in crew]) ** 2
                )
        finish = t + np.ceil(length - 1e-8).astype(int)
        start[i] = t
        end[i] = finish
        for e, base, lag in edges:
            gap = (t if e["type"][1] == "S" else finish) - base
            flag("HC-01", gap < lag - 1e-8)
            if e.get("max_lag") is not None:
                late = np.maximum(0, gap - e["max_lag"])
                loss += late
                flag("HC-02", late > 0)
            if e.get("same_day"):
                flag("HC-02", (finish - 1) // 1440 != (end[e["src"]] - 1) // 1440)
        flag("HC-03", finish > a["hi"])
        if not x.get("segments"):
            if a.get("window_id"):
                close = np.zeros(n)
                for l, h in b.windows[a["window_id"]]:
                    close = np.where((t >= l) & (t < h), h, close)
                late = np.maximum(0, finish - np.where(close, close, t))
                loss += late
                flag("HC-11", late > 0)
            # Query consecutive available minutes from each realized start.
            raw = np.unpackbits(
                np.frombuffer(f.to_bytes((H + 7) // 8, "little"), np.uint8),
                bitorder="little",
            )[:H]
            closed = np.r_[np.flatnonzero(raw == 0), H]
            limit = closed[np.searchsorted(closed, t.clip(0, H))]
            flag("HC-07" if crew else "HC-06", finish > limit)
        segments = (
            [(t, finish, crew)]
            if not x.get("segments")
            else [
                (np.full(n, g["start"]), np.full(n, g["end"]), g["crew_ids"])
                for g in spans(x)
            ]
        )
        for left, right, team in segments:
            for c in team:
                info = b.crew[c]
                for day in np.unique(left // 1440):
                    load[c, day] += np.where(left // 1440 == day, right - left, 0)
                    flag("HC-07", load[c, day] > info["max_work_min_day"])
                load[c] += right - left
                flag("HC-07", load[c] > info["total_allowable_min"])
                if fatigue:
                    fc[c] = np.minimum(
                        1.0, fc[c] + info["eta_up"] * a["load_kappa"] * (right - left)
                    )
                    peak = np.maximum(peak, fc[c])
                    flag("HC-07_fatigue", fc[c] > info["fatigue_max"])
                last[c] = i
            for r, v in m["cumulative"].items():
                all_loads[r].append((left, right, v, i))
        for r in m["unary_resources"]:
            last[r] = i
    # Difference arrays in small batches bound memory even on a 14-day mission.
    for r, rows in all_loads.items():
        if sum(q for _, _, q, _ in rows) <= b.capacity[r].min():
            continue
        for offset in range(0, n, 128):
            sl = slice(offset, min(n, offset + 128))
            idx = np.arange(sl.stop - offset)
            diff = np.zeros((len(idx), H + 1))
            for l, h, q, i in rows:
                diff[idx, l[sl].clip(0, H)] += q
                diff[idx, h[sl].clip(0, H)] -= q
            over = diff[:, :H].cumsum(axis=1) > b.capacity[r] + 1e-7
            bad = over.any(axis=1)
            if bad.any():
                breakdown["HC-06"][sl] |= bad
                for task, hits in overload_hits(over, rows, sl):
                    fail[task][sl] |= hits
    utility = np.zeros(n)
    for p in b.d["projects"]:
        ids = b.orders[p["project_id"]]
        done = np.zeros(n, bool)
        if all(i in plan for i in ids):
            done = ~np.logical_or.reduce([fail[i] for i in ids])
            if p["mandatory"]:
                loss += np.maximum(
                    0, np.maximum.reduce([end[i] for i in ids]) - p["due_min"]
                )
        if p["mandatory"]:
            breakdown["HC-03_mandatory"] |= ~done
        utility += np.where(done, p["priority_weight"], -penalty(p, profile))
    bad = (
        np.logical_or.reduce(list(breakdown.values()))
        if breakdown
        else np.zeros(n, bool)
    )
    prob = 1 - float(bad.mean())
    z = 1.96
    den = 1 + z * z / n
    center = (prob + z * z / (2 * n)) / den
    half = z * math.sqrt(prob * (1 - prob) / n + z * z / (4 * n * n)) / den
    for i in fail:
        if fail[i].any():
            a = b.a[i]
            risk.append(
                dict(
                    activity_id=i,
                    failure_contrib=float(fail[i].sum() / max(1, bad.sum())),
                    reason="Check "
                    + (
                        a.get("window_id")
                        or (
                            "perishable handoff"
                            if any(e.get("max_lag") is not None for e in b.pre[i])
                            else "shift margin and daily workload"
                        )
                    ),
                )
            )
    risk.sort(key=lambda r: -r["failure_contrib"])
    result = dict(
        robustness=prob,
        ci_95=[max(0.0, center - half), min(1.0, center + half)],
        cvar_95_loss=float(loss[loss >= np.quantile(loss, 0.95)].mean()),
        expected_utility=float(utility.mean()),
        net_utility=float(np.clip(utility.mean() / b.base, -1, 1)),
        wellness=wellness(b, plan),
        max_fatigue=float(peak.max()) if fatigue else None,
        mc_samples=n,
        hard_violation_breakdown={
            k: float(v.mean()) for k, v in breakdown.items() if v.any()
        },
        top_risk_activities=risk[:10],
    )
    if actual is not None:
        return result, {i: (int(start[i][0]), int(end[i][0])) for i in order}
    return result
