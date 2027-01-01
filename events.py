"""Apply an event to a private scenario copy before committing it to mission state."""

from model import require, spans
from planner import S, E


def interrupt(d, b, plan, i, now, start, after, fault, faults):
    x = plan[i]
    a = b.a[i]
    pause = max(start, now)
    if not (x[S] <= now and pause < x[E]):
        return
    prefix = []
    for g in spans(x):
        if g["start"] >= pause:
            break
        prefix.append(dict(g, end=min(pause, g["end"])))
    if not a["preemptible"]:
        faults.append(dict(activity_id=i, code=fault, time_min=pause))
        if fault in ("HC-06", "HC-11"):
            return
        d.setdefault("_restart", {})[i] = after
    else:
        cp = a.get("checkpoints", [])
        # Only the last reservation can add new progress. Earlier segments
        # may include discarded work and setup time after a handover.
        segment = spans(x)[-1]
        base = segment.get("saved_min", 0)
        overhead = segment.get("overhead_min", 0)
        elapsed = max(0, pause - segment["start"])
        productive = base + max(0, elapsed - overhead)
        saved = max([base] + [v for v in cp if v <= productive]) if cp else productive
        checkpoint = segment["start"] + overhead + saved - base
        # With no reachable future checkpoint, work until the outage and
        # discard the unsaved portion. Never truncate an executed prefix.
        if start > now and saved > base and now <= checkpoint <= pause:
            pause = checkpoint
            prefix[-1]["end"] = pause
            productive = saved
        total = base + x[E] - segment["start"] - overhead
        resume_cost = a.get("resume_overhead_min", 10)
        d.setdefault("_resume", {})[i] = dict(
            mode_id=x["mode_id"],
            segments=prefix,
            productive_min=productive,
            saved_min=saved,
            lost_min=productive - saved,
            overhead_min=resume_cost,
            remaining=total - saved + resume_cost,
            after=max(pause, after),
        )
    if prefix and prefix[-1]["end"] > prefix[-1]["start"]:
        d.setdefault("_prefixes", []).append(
            dict(x, segments=prefix, planned_end_min=pause)
        )


def apply(d, b, plan, event, now, faults):
    p = event["payload"]
    kind = event["event_type"]
    w = d["windows"]
    affected = []
    active = [i for i, x in plan.items() if x[S] <= now < x[E]]
    if kind == "ACTIVITY_OVERRUN":
        i = p["activity_id"]
        require(i in b.a, "Unknown activity")
        if i in active:
            x = plan[i]
            extra = p.get("overrun_min", 0)
            match = (
                x[S] == p["ref_start_min"]
                if "ref_start_min" in p
                else x[E] == p.get("ref_end_min", p["actual_end"] - extra)
            )
            x[E] = p["actual_end"] if match or "overrun_min" not in p else x[E] + extra
            require(x[E] >= now, "Overrun ends in the past")
            affected.append(i)
    elif kind in ("RESOURCE_OUTAGE", "CREW_UNAVAILABLE"):
        crew = kind == "CREW_UNAVAILABLE"
        r = p["crew_id" if crew else "resource_id"]
        s, h = p["start"], p["end"]
        require(0 <= s < h and r in (b.crew if crew else b.resources), "Invalid outage")
        d.setdefault("_out", []).append((r, s, h))
        if r in b.capacity:
            w["capacity_profiles"].append(
                dict(resource_id=r, capacity=0, intervals=[[s, h]])
            )
        for i in active:
            x = plan[i]
            if (
                h > now
                and s < x[E]
                and r
                in (
                    [c for g in spans(x) if g["end"] > max(s, now)
                     and g["start"] < h for c in g["crew_ids"]]
                    if crew
                    else x["resource_locks"] + list(b.mode(x)["cumulative"])
                )
            ):
                affected.append(i)
                interrupt(
                    d,
                    b,
                    plan,
                    i,
                    now,
                    s,
                    max(s, now) if crew else h,
                    "HC-04/HC-12" if crew else "HC-05",
                    faults,
                )
    elif kind == "POWER_DERATING":
        r = p["resource_id"]
        require(r in b.capacity, "Unknown power bus")
        for zone in p["profile"]:
            s, h, cap = zone["start"], zone["end"], zone["capacity"]
            require(0 <= s < h and cap >= 0, "Invalid derating")
            w["capacity_profiles"].append(
                dict(resource_id=r, intervals=[[s, h]], capacity=cap)
            )
            if h <= now:
                continue
            users = [
                i
                for i in active
                if plan[i][E] > s
                and r in b.mode(plan[i])["cumulative"]
                and i not in affected
            ]
            users.sort(
                key=lambda i: (not b.a[i]["preemptible"], b.p[i]["priority_weight"])
            )
            while users and sum(b.mode(plan[i])["cumulative"][r] for i in users) > cap:
                i = users.pop(0)
                affected.append(i)
                interrupt(d, b, plan, i, now, s, h, "HC-06", faults)
    elif kind == "WINDOW_SHIFT":
        win = next((v for v in w["windows"] if v["window_id"] == p["window_id"]), None)
        require(win, "Unknown window")
        new = p["new_intervals"]
        require(
            all(
                0 <= s < h and (not k or s >= new[k - 1][1])
                for k, (s, h) in enumerate(new)
            ),
            "Invalid windows",
        )
        intervals = [[s, min(h, now)] for s, h in win["intervals"] if s < now]
        for s, h in new:
            if h <= now:
                continue
            if intervals and intervals[-1][1] == max(s, now):
                intervals[-1][1] = h
            else:
                intervals.append([max(s, now), h])
        win["intervals"] = intervals
        for i in active:
            if b.a[i].get("window_id") != p["window_id"]:
                continue
            close = next((h for s, h in intervals if s <= now < h), now)
            if close < plan[i][E]:
                affected.append(i)
                interrupt(d, b, plan, i, now, close, close, "HC-11", faults)
    elif kind == "OPPORTUNISTIC_SCI":
        a = dict(p["project_def"], _opp=True, mandatory=False, omission_penalty=0)
        a["due_min"] = min(p["expiry"], a["due_min"])
        a["release_min"] = max(now, a["release_min"])
        d["projects"].append(a)
    elif kind == "TASK_FAILURE":
        i = p["activity_id"]
        require(
            i in active or (i in plan and plan[i][E] == now),
            "Failure requires running work",
        )
        affected.append(i)
        plan[i][E] = now
        plan[i]["failed"] = True
        a = p["rework_task"]
        j = a["activity_id"]
        project = next(
            v for v in d["projects"] if v["project_id"] == b.p[i]["project_id"]
        )
        project["mandatory"] = True
        project["activities"].append(a)
        zero = dict(type="mpert", params=dict(a=0, m=0, b=0))
        for edge in project["temporal_constraints"]:
            if edge["src"] == i and edge["type"].startswith("F"):
                edge.update(src=j, min_lag_dist=zero)
        project["temporal_constraints"].append(
            dict(
                src=i,
                tgt=j,
                type="FS",
                min_lag_dist=zero,
                max_lag=None,
                perishable=False,
                same_day=False,
            )
        )
    else:
        raise ValueError("Unknown event type")
    return affected
