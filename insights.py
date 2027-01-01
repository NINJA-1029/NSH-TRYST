import math
import numpy as np
from model import spans, penalty
from planner import started, S, E
from distributions import cdf


def explain(b, plan, i, profile, report):
    a = b.a[i]
    p = b.p[i]
    pid = p["project_id"]
    ids = b.orders[pid]
    value = p["priority_weight"] + penalty(p, profile)
    if i not in plan:
        return dict(
            activity_id=i,
            placement_summary=p["name"]
            + " was omitted. Its activities earn points only as a complete project.",
            binding_constraints=["SC-01 • Optional project"],
            risk_note="No reservation",
            counterfactuals=[
                dict(
                    change=f"Completing all {len(ids)} tasks would recover {value:g} points."
                )
            ],
        )
    x = plan[i]
    m = b.mode(x)
    s = x[S]
    e = x[E]
    labels = []
    limits = []

    def limit(t, msg):
        if t >= e:
            limits.append((t - e, msg))

    limit(a["hi"], "project or task deadline")
    if s == a["lo"]:
        labels.append("HC-03 • earliest permitted start")
    if a.get("window_id"):
        for l, h in b.windows[a["window_id"]]:
            if l <= s < h:
                limit(h, "HC-11 • " + a["window_id"] + " closes")
    for r in x["crew_ids"] + x["resource_locks"]:
        if r in b.crew:
            q = b.free[r] >> s
            limit(
                s + ((q + 1) & ~q).bit_length() - 1, "HC-07 • " + r + " goes off duty"
            )
            c = b.crew[r]
            used = sum(
                g["end"] - g["start"]
                for y in plan.values()
                for g in spans(y)
                if r in g["crew_ids"] and g["start"] // 1440 == s // 1440
            )
            limit(e + c["max_work_min_day"] - used, "HC-07 • " + r + " daily limit")
        for j, y in plan.items():
            if j == i or r not in y["crew_ids"] + y["resource_locks"]:
                continue
            if y[S] >= e:
                limit(y[S] - b.gap(r, i, j), r + " needed by " + j)
            if 0 <= s - y[E] - b.gap(r, j, i) <= 15:
                labels.append(
                    ("HC-04" if r in b.crew else "HC-05")
                    + f" • {r} released by {j} with {b.gap(r, j, i)} min transition"
                )
    for edge in b.pre[i]:
        j = edge["src"]
        base = plan[j][E if edge["type"][0] == "F" else S]
        gap = (s if edge["type"][1] == "S" else e) - base
        labels.append(
            f"HC-01 • {j} {edge['type']} gap {gap} min (minimum {b.lag[j, i][0]:.1f})"
        )
        if edge.get("max_lag") is not None:
            labels.append(f"HC-02 • {edge['max_lag'] - gap} min before handoff expires")
    for edge in b.post[i]:
        j = edge["tgt"]
        if j in plan and edge["type"][0] == "F":
            limit(
                plan[j][S if edge["type"][1] == "S" else E] - math.ceil(b.lag[i, j][0]),
                "HC-01 • " + j,
            )
    limits.sort()
    for gap, msg in limits[:2]:
        labels.append(f"{msg} · {gap} min spare")
    slack = limits[0][0] if limits else 0
    chance = 1 - float(cdf(m["duration_dist"], np.array(e - s + slack)))
    chain = [i]
    while b.pre[chain[0]]:
        chain.insert(
            0, max((v["src"] for v in b.pre[chain[0]]), key=lambda j: plan[j][E])
        )
    alternatives = []
    for other in a["modes"]:
        if other != m:
            q = b.dur[i, other["mode_id"]]
            alternatives.append(
                dict(
                    change=f"Use {other['mode_id']} with {other['crew_count']} crew",
                    delta_mean_min=round(q[0] - b.dur[i, m["mode_id"]][0], 1),
                )
            )
    alternatives.append(
        dict(
            change=f"Deferring by {slack + 1} min would exhaust the nearest nominal margin."
            if limits
            else "Check the horizon before deferral."
        )
    )
    alternatives.append(
        dict(
            change=(
                "Mandatory • omission fails HC-03 and costs "
                if p["mandatory"]
                else "Omitting this project costs "
            )
            + f"{value:g} points versus completion."
        )
    )
    return dict(
        activity_id=i,
        placement_summary=f"{p['name']} · {x['mode_id']} at minute {s} with {', '.join(x['crew_ids']) or 'automated equipment'}.",
        binding_constraints=labels,
        critical_chain=chain,
        risk_note=f"{chance:.1%} chance the duration alone exceeds the {slack} min margin. Downstream work may move.",
        counterfactuals=alternatives,
        margin_min=slack,
    )


def curve(a):
    return [
        [int(t), round(float(a[t]), 4)]
        for t in np.r_[0, np.flatnonzero(np.diff(a) != 0) + 1]
    ]


def snapshot(b, plan, now, report):
    lanes = {
        i: dict(
            id=i,
            type="CREW",
            items=[],
            name=c.get("name", i),
            work=[0] * len(b.days),
            cap=c["max_work_min_day"],
            fatigue=[],
        )
        for i, c in b.crew.items()
    }
    for r, v in b.resources.items():
        if v["class"] == "UNARY":
            lanes[r] = dict(id=r, type="UNARY", items=[])
    load = {r: np.zeros(b.H) for r in b.capacity}
    stock = {r: a.copy() for r, a in b.stock.items()}
    setups = []
    last = {}
    tagged = []
    for x in sorted(plan.values(), key=lambda x: x[S]):
        i = x["activity_id"]
        m = b.mode(x)
        p = b.p[i]
        q = b.dur[i, x["mode_id"]]
        perish = any(e.get("max_lag") is not None for e in b.pre[i] + b.post[i])
        for g in spans(x):
            s, h = g["start"], g["end"]
            item = dict(
                activity_id=i,
                start=s,
                end=h,
                p05=s + round(q[1]),
                p95=s + round(q[5]),
                locked=started(x, now) and s <= now,
                mode_id=x["mode_id"],
                perishable=perish,
                mandatory=p["mandatory"],
                project_id=p["project_id"],
                zone=b.a[i]["zone"],
                crew=g["crew_ids"],
            )
            for r in g["crew_ids"] + x["resource_locks"]:
                lane = lanes[r]
                lane["items"].append(item)
                if r in b.crew:
                    lane["work"][s // 1440] += h - s
                if r in last:
                    j, end = last[r]
                    gap = b.gap(r, j, i)
                    if gap:
                        setups.append(
                            dict(
                                resource_id=r,
                                start=s - gap,
                                end=s,
                                kind="setup",
                                activity_id=i,
                            )
                        )
                last[r] = i, h
            for r, v in m["cumulative"].items():
                load[r][s:h] += v
            if b.a[i]["tags"]:
                for j, end in reversed(tagged):
                    gap = b.flush(b.a[j], b.a[i])
                    if gap > 0 and 0 <= s - end - gap <= 60:
                        for r in g["crew_ids"] + x["resource_locks"]:
                            setups.append(
                                dict(
                                    resource_id=r,
                                    start=end,
                                    end=end + gap,
                                    kind="flush",
                                    activity_id=i,
                                )
                            )
                        break
                tagged.append((i, h))
        for r, v in m["consumables"].items():
            stock[r][x[S] :] -= v
    for r, c in b.crew.items():
        fc = end = 0
        for x in sorted(lanes[r]["items"], key=lambda x: x["start"]):
            fc *= math.exp(-c["eta_down"] * (x["start"] - end))
            fc = min(
                1,
                fc
                + c["eta_up"]
                * b.a[x["activity_id"]]["load_kappa"]
                * (x["end"] - x["start"]),
            )
            end = x["end"]
            lanes[r]["fatigue"].append([end, round(fc, 3)])
    curves = {
        r: dict(load=curve(v), capacity=curve(b.capacity[r])) for r, v in load.items()
    }
    curves.update({r: dict(inventory=curve(v)) for r, v in stock.items()})
    return dict(
        current_time_min=max(0, now),
        horizon_min=b.H,
        lanes=list(lanes.values()),
        setups=setups,
        windows=b.d["windows"]["windows"],
        resource_curves=curves,
        metrics=report,
    )
