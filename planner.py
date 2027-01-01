"""Calendar search. Keep advertised durations separate from risk reserves."""

import math, random, time
from collections import defaultdict
from model import mask, runs, first, bits, penalty, spans

S = "planned_start_min"
E = "planned_end_min"


def churn(old, plan, now, profile):
    p = profile["point_penalties"]
    total = n = 0
    for i, x in old.items():
        if x[S] <= now:
            continue
        n += 1
        y = plan.get(i)
        change = (
            p["lambda_drop"]
            if not y
            else (
                p["lambda_shift"] * min(1, abs(x[S] - y[S]) / 120)
                + p["lambda_crew_reassign"] * (set(x["crew_ids"]) != set(y["crew_ids"]))
                + p["lambda_mode_flip"] * (x["mode_id"] != y["mode_id"])
            )
        )
        total += math.exp(-(x[S] - now) / p["churn_decay_tau_min"]) * change
    return min(1, total / max(n, 1))


class Search:
    def __init__(self, b, old, now, profile, seed, level, deadline, fatigue=False):
        self.b = b
        self.old = old
        self.now = now
        self.profile = profile
        self.rng = random.Random(seed)
        self.level = level
        self.deadline = deadline
        self.fatigue = fatigue
        self.plan = {}
        self.usage = defaultdict(float)
        self.busy = defaultdict(list)
        self.cap = {r: a.copy() for r, a in b.capacity.items()}
        self.stock = {r: a.copy() for r, a in b.stock.items()}
        self.buffers = {}
        self.tagged = []
        self.nodes = 0
        self.failed = None
        for i, x in old.items():
            if (
                x[S] <= now
                and i not in b.d.get("_resume", {})
                and i not in b.d.get("_restart", {})
            ):
                self.plan[i] = x
                self.book(x)
        for x in b.d.get("_prefixes", []):
            self.book(x)

    def book(self, x, sign=1):
        i = x["activity_id"]
        m = self.b.mode(x)
        for g in spans(x):
            s, e = g["start"], g["end"]
            for c in g["crew_ids"]:
                self.usage[c, s // 1440] += sign * (e - s)
                self.usage[c] += sign * (e - s)
            for r in g["crew_ids"] + m["unary_resources"]:
                if sign > 0:
                    self.busy[r].append((s, e, i))
                else:
                    self.busy[r].pop()
            for r, q in m["cumulative"].items():
                self.cap[r][s:e] -= sign * q
            if self.b.a[i]["tags"]:
                if sign > 0:
                    self.tagged.append((s, e, i))
                else:
                    self.tagged.pop()
        if not x.get("_suffix"):
            for r, q in m["consumables"].items():
                self.stock[r][x[S] :] -= sign * q

    def calendar(self, r, i):
        b = self.b
        free = b.free.get(r, b.all)
        for s, e, j in self.busy[r]:
            pad = self.buffers.get(j, 0)
            if any(
                edge["src"] == j and edge.get("max_lag") is not None
                for edge in b.pre[i]
            ):
                pad = 0
            free &= ~mask(s - b.gap(r, i, j), e + b.gap(r, j, i) + pad)
        return free

    def choices(self, i, level):
        b = self.b
        a = b.a[i]
        old = self.old.get(i)
        opts = []
        resume = b.d.get("_resume", {}).get(i)
        lo = max(
            self.now + 1 if self.old else 0, a["lo"], b.d.get("_restart", {}).get(i, 0)
        )
        if resume:
            lo = max(lo, resume["after"])
        avail = b.all
        for s, e, j in self.tagged:
            gap = b.flush(b.a[j], a)
            if gap >= 0:
                avail &= ~mask(s - b.flush(a, b.a[j]), e + gap)
        cal = {c: self.calendar(c, i) for c in b.crew}
        for m in a["modes"]:
            mid = m["mode_id"]
            if resume and mid != resume["mode_id"]:
                continue
            q = b.dur[i, mid]
            dur = resume["remaining"] if resume else max(1, math.ceil(q[0] - 1e-8))
            reserve = dur if resume or not level else max(dur, math.ceil(q[level]))
            low = lo
            high = a["hi"] - dur
            for edge in b.pre[i]:
                j = edge["src"]
                x = self.plan[j]
                base = x[E if edge["type"][0] == "F" else S] - (
                    dur if edge["type"][1] == "F" else 0
                )
                lag = b.lag[j, i]
                minimum = math.ceil(lag[0] - 1e-8)
                if not resume or edge["type"][1] == "F":
                    low = max(low, base + minimum)
                    if level and edge.get("max_lag") is None:
                        low = max(low, base + math.ceil(lag[min(level, 5)]))
                    if edge.get("max_lag") is not None:
                        high = min(high, base + edge["max_lag"])
                if edge.get("same_day"):
                    day = (x[E] - 1) // 1440
                    low = max(low, day * 1440 + 1 - dur)
                    high = min(high, (day + 1) * 1440 - dur)
            if low > high:
                continue
            shared = avail & b.static[i, mid]
            for r in m["unary_resources"]:
                shared &= self.calendar(r, i)
            for r, v in m["cumulative"].items():
                shared &= bits(self.cap[r] >= v - 1e-8)
            if not resume:
                for r, v in m["consumables"].items():
                    short = bits(self.stock[r] < v - 1e-8)
                    low = max(low, short.bit_length())
            starts = mask(low, high + 1)
            if a.get("window_id"):
                win = 0
                for l, h in b.windows[a["window_id"]]:
                    win |= mask(l, h - dur + 1)
                starts &= win
            if not starts:
                continue
            for team in b.teams[tuple(m["skills"])]:
                f = shared
                for c in team:
                    if self.usage[c] + dur > b.crew[c]["total_allowable_min"]:
                        f = 0
                        break
                    f &= cal[c]
                if not f:
                    continue
                allowed = starts & runs(f, dur)
                if not allowed:
                    continue
                safe = runs(f, reserve) & mask(low, a["hi"] - reserve + 1)
                for c in team:
                    limit = b.crew[c]["max_work_min_day"]
                    for day in b.days:
                        left = limit - self.usage[c, day]
                        if left < dur:
                            allowed &= ~mask(day * 1440, (day + 1) * 1440)
                        elif level and left < dur + (
                            0.65 * (reserve - dur) + 0.09 * self.usage[c, day]
                        ):
                            safe &= ~mask(day * 1440, (day + 1) * 1440)
                if not allowed:
                    continue
                candidates = {first(allowed)}
                if old and (allowed >> old[S]) & 1:
                    candidates.add(old[S])
                for domain in (allowed & safe, allowed):
                    for _ in range(5):
                        if not domain:
                            break
                        t = first(domain)
                        candidates.add(t)
                        domain &= domain + (1 << t)
                for s in candidates:
                    day = s // 1440
                    load = sum(self.usage[c, day] for c in team)
                    risk = 0 if (safe >> s) & 1 else (2600 if level else 0)
                    cost = (
                        s
                        + risk * 3
                        + load * (1.4 if self.fatigue else 1.1)
                        + dur * (0.45 + len(team) * 0.8)
                        + m["failure_prob"] * 4000
                        + self.rng.random() * 35
                    )
                    if level:
                        for edge in b.pre[i]:
                            if edge.get("max_lag") is not None:
                                cost += max(0, s - low) * 25
                    if old:
                        penalty_move = (
                            abs(s - old[S])
                            + 220 * (set(team) != set(old["crew_ids"]))
                            + 160 * (mid != old["mode_id"])
                        )
                        cost += penalty_move * (
                            1 + 6 * self.profile["objective_weights"]["churn_penalty"]
                        )
                        if penalty_move == 0:
                            cost -= 4200
                    opts.append((cost, s, dur, team, mid))
        opts.sort()
        return opts

    def insert(self, ids, depth, level):
        if depth == len(ids):
            return True
        if self.left <= 0 or time.monotonic() >= self.deadline:
            return False
        self.nodes += 1
        self.left -= 1
        i = ids[depth]
        for _, s, d, team, mid in self.choices(i, level)[:16]:
            x = dict(
                activity_id=i,
                mode_id=mid,
                crew_ids=list(team),
                planned_start_min=s,
                planned_end_min=s + d,
                earliest_dispatch_min=s,
                resource_locks=self.b.m[i, mid]["unary_resources"],
            )
            resume = self.b.d.get("_resume", {}).get(i)
            if resume:
                x["_suffix"] = True
            self.buffers[i] = (
                max(0, round((self.b.dur[i, mid][min(level, 5)] - d) * 0.72))
                if level
                else 0
            )
            self.book(x)
            self.plan[i] = x
            if self.insert(ids, depth + 1, level):
                if resume:
                    x.pop("_suffix")
                    suffix = spans(x)[0]
                    prefix = resume["segments"]
                    suffix.update(
                        saved_min=resume["saved_min"],
                        overhead_min=resume["overhead_min"],
                        lost_before_min=resume["lost_min"],
                        idle_before_min=s - prefix[-1]["end"] if prefix else 0,
                    )
                    x["segments"] = prefix + [suffix]
                    x[S] = x["earliest_dispatch_min"] = x["segments"][0]["start"]
                    x["crew_ids"] = x["segments"][0]["crew_ids"]
                return True
            self.book(x, -1)
            del self.plan[i]
            if self.left <= 0:
                break
        return False

    def run(self, iteration):
        b = self.b

        def priority(p):
            ids = b.orders[p["project_id"]]
            future = [
                self.old[i][S] for i in ids if i in self.old and i not in self.plan
            ]
            value = p["priority_weight"] + penalty(p, self.profile)
            tight = sum(
                e.get("same_day", False) for e in p["temporal_constraints"]
            ) + sum(bool(a.get("window_id")) for a in p["activities"])
            urgency = min(future) / 1440 if future else 10
            rank = (
                -tight
                - 0.3 * len(ids)
                - sum(len(a["modes"][0]["skills"]) == 2 for a in p["activities"])
                if p["mandatory"]
                else -value / len(ids) / 18
            )
            return (
                not p["mandatory"]
                and not any(i in b.d.get("_resume", {}) for i in ids),
                rank + urgency + self.rng.random() * (5 if iteration else 0.2),
            )

        for p in sorted(b.d["projects"], key=priority):
            ids = [i for i in b.orders[p["project_id"]] if i not in self.plan]
            if not ids:
                continue
            mandatory = p["mandatory"] or any(
                i in b.d.get("_resume", {}) or i in b.d.get("_restart", {}) for i in ids
            )
            self.left = max(len(ids) * 2, 45 if mandatory else 14)
            ok = self.insert(ids, 0, self.level)
            if not ok and mandatory and self.level:
                for j in self.buffers:
                    self.buffers[j] = 0
                self.left = max(len(ids) * 2, 40)
                ok = self.insert(ids, 0, 0)
            if not ok and mandatory:
                self.failed = p["project_id"]
                return None
        return dict(sorted(self.plan.items(), key=lambda item: item[1][S]))
