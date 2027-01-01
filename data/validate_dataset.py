#!/usr/bin/env python3
"""Check the starter dataset, and optionally a schedule you produced for it.

  python3 validate_dataset.py                          check the dataset in this folder
  python3 validate_dataset.py --schedule plan.json     also check a schedule (HC-01 to HC-12)
  python3 validate_dataset.py --schedule new.json --previous old.json --now 2880
                                                       also check locked past work (HC-10)

plan.json is the /api/schedule/optimize response, or any JSON object with an "assignments"
list. The schedule check uses your planned times as they are, with average lags. It is not
the grader: it runs no Monte Carlo rollouts and gives no score. Standard library only.
"""
import argparse
import csv
import filecmp
import importlib.util
import json
import math
import os
import sys
import tempfile
from itertools import combinations, permutations

DAY = 1440
DATA_FILES = ["crew.csv", "resources.csv", "compatibility.csv", "setup_matrix.csv",
              "windows.json", "projects.json", "events_stream.json",
              "penalty_profile_example.json"]
SUPPORTED_DISTRIBUTIONS = {
    "mpert", "triangular", "lognormal", "weibull",
    "gamma", "trunc_normal", "empirical", "mixture",
}
CORE_SKILLS = {"ENG", "ROBOTICS", "MED", "BIO"}
EVENT_FIELDS = {
    "ACTIVITY_OVERRUN": {"activity_id", "actual_end"},
    "RESOURCE_OUTAGE": {"resource_id", "start", "end"},
    "CREW_UNAVAILABLE": {"crew_id", "start", "end", "reason"},
    "OPPORTUNISTIC_SCI": {"project_def", "expiry"},
    "POWER_DERATING": {"resource_id", "profile"},
    "WINDOW_SHIFT": {"window_id", "new_intervals"},
    "TASK_FAILURE": {"activity_id", "rework_task"},
}


def _phi(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _std_norm_pdf(x):
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def _bounds_ok(d):
    b = d.get("bounds")
    if b is None:
        return True
    return (isinstance(b, list) and len(b) == 2
            and all(isinstance(v, (int, float)) for v in b) and 0 <= b[0] <= b[1])


def validate_dist(d, where, allow_zero=False):
    errors = []
    if not isinstance(d, dict):
        return [where + ": distribution must be an object"]
    t = d.get("type")
    p = d.get("params")
    if t not in SUPPORTED_DISTRIBUTIONS:
        return [where + ": unsupported distribution type " + repr(t)]
    if not isinstance(p, dict):
        return [where + ": distribution params must be an object"]
    if not _bounds_ok(d):
        errors.append(where + ": invalid bounds (expected [low, high] with 0 <= low <= high)")
    lo_req = (lambda v: v >= 0) if allow_zero else (lambda v: v > 0)
    if t == "mpert":
        a, m, b, lam = p.get("a"), p.get("m"), p.get("b"), p.get("lambda", 4.0)
        if not all(isinstance(v, (int, float)) for v in (a, m, b, lam)):
            errors.append(where + ": mpert requires numeric a, m, b, lambda")
        elif not (lo_req(a) and a <= m <= b and lam > 0):
            errors.append(where + ": mpert requires a <= m <= b (positive unless lag) and lambda > 0")
    elif t == "triangular":
        a, m, b = p.get("a"), p.get("m"), p.get("b")
        if not all(isinstance(v, (int, float)) for v in (a, m, b)):
            errors.append(where + ": triangular requires numeric a, m, b")
        elif not (lo_req(a) and a <= m <= b):
            errors.append(where + ": triangular requires a <= m <= b (positive unless lag)")
    elif t == "lognormal":
        mu, sigma, shift = p.get("mu"), p.get("sigma"), p.get("shift", 0.0)
        if not all(isinstance(v, (int, float)) for v in (mu, sigma, shift)):
            errors.append(where + ": lognormal requires numeric mu, sigma, shift")
        elif not (sigma > 0 and shift >= 0):
            errors.append(where + ": lognormal requires sigma > 0 and shift >= 0")
    elif t == "weibull":
        k, scale, shift = p.get("k"), p.get("scale"), p.get("shift", 0.0)
        if not all(isinstance(v, (int, float)) for v in (k, scale, shift)):
            errors.append(where + ": weibull requires numeric k, scale, shift")
        elif not (k > 0 and scale > 0 and shift >= 0):
            errors.append(where + ": weibull requires k > 0, scale > 0, shift >= 0")
    elif t == "gamma":
        shape, scale, shift = p.get("shape"), p.get("scale"), p.get("shift", 0.0)
        if not all(isinstance(v, (int, float)) for v in (shape, scale, shift)):
            errors.append(where + ": gamma requires numeric shape, scale, shift")
        elif not (shape > 0 and scale > 0 and shift >= 0):
            errors.append(where + ": gamma requires shape > 0, scale > 0, shift >= 0")
    elif t == "trunc_normal":
        mu, std, low, high = p.get("mean"), p.get("std"), p.get("low"), p.get("high")
        if not all(isinstance(v, (int, float)) for v in (mu, std, low, high)):
            errors.append(where + ": trunc_normal requires numeric mean, std, low, high")
        elif not (std > 0 and lo_req(low) and low <= high):
            errors.append(where + ": trunc_normal requires std > 0 and low <= high")
    elif t == "empirical":
        vals, wts, bw = p.get("values"), p.get("weights"), p.get("bandwidth", 0.0)
        if not (isinstance(vals, list) and vals and all(isinstance(v, (int, float)) for v in vals)):
            errors.append(where + ": empirical requires non-empty numeric values list")
        elif wts is not None and (not isinstance(wts, list) or len(wts) != len(vals)
                                  or any(not isinstance(w, (int, float)) or w < 0 for w in wts)
                                  or sum(wts) <= 0):
            errors.append(where + ": empirical weights must match values length and sum > 0")
        elif not (isinstance(bw, (int, float)) and bw >= 0):
            errors.append(where + ": empirical bandwidth must be >= 0")
    elif t == "mixture":
        comps = p.get("components")
        if not (isinstance(comps, list) and len(comps) >= 1):
            errors.append(where + ": mixture requires non-empty components list")
        else:
            wsum = 0.0
            for idx, c in enumerate(comps):
                if not isinstance(c, dict) or not isinstance(c.get("weight"), (int, float)) or c["weight"] <= 0:
                    errors.append(where + ": mixture component %d needs weight > 0" % idx)
                else:
                    wsum += c["weight"]
                errors.extend(validate_dist(c.get("dist") if isinstance(c, dict) else None,
                                            "%s/comp[%d]" % (where, idx), allow_zero=allow_zero))
            if abs(wsum - 1.0) > 1e-6:
                errors.append(where + ": mixture weights sum to %g, expected 1.0" % wsum)
    return errors


def dist_mean(d):
    """Fast stdlib analytic mean (clamped to bounds when present) for sanity checks.
    Note: for winsorized families (lognormal/weibull/gamma/empirical KDE) with bounds,
    this clamps the analytic mean rather than computing the exact truncated/clamped
    expectation; the grader uses exact clamped/MC expectations.
    """
    t, p = d["type"], d["params"]
    if t == "mpert":
        lam = p.get("lambda", 4.0)
        m = (p["a"] + lam * p["m"] + p["b"]) / (lam + 2.0)
    elif t == "triangular":
        m = (p["a"] + p["m"] + p["b"]) / 3.0
    elif t == "lognormal":
        m = p.get("shift", 0.0) + math.exp(p["mu"] + 0.5 * p["sigma"] ** 2)
    elif t == "weibull":
        m = p.get("shift", 0.0) + p["scale"] * math.gamma(1.0 + 1.0 / p["k"])
    elif t == "gamma":
        m = p.get("shift", 0.0) + p["shape"] * p["scale"]
    elif t == "trunc_normal":
        a = (p["low"] - p["mean"]) / p["std"]
        b = (p["high"] - p["mean"]) / p["std"]
        z = _phi(b) - _phi(a)
        m = p["mean"] + (0.0 if z <= 1e-12 else p["std"] * (_std_norm_pdf(a) - _std_norm_pdf(b)) / z)
    elif t == "empirical":
        vals = p["values"]
        wts = p.get("weights") or [1.0] * len(vals)
        m = sum(v * w for v, w in zip(vals, wts)) / sum(wts)
    elif t == "mixture":
        m = sum(c["weight"] * dist_mean(c["dist"]) for c in p["components"])
    else:
        raise ValueError("Unsupported distribution type: " + repr(t))
    b = d.get("bounds")
    if b is not None:
        m = max(b[0], min(b[1], m))
    return m


def dist_min(d):
    b = d.get("bounds")
    t, p = d["type"], d["params"]
    if t in ("mpert", "triangular"):
        lo = p["a"]
    elif t in ("lognormal", "weibull", "gamma"):
        lo = p.get("shift", 0.0)
    elif t == "trunc_normal":
        lo = p["low"]
    elif t == "empirical":
        lo = min(p["values"])
    elif t == "mixture":
        lo = min(dist_min(c["dist"]) for c in p["components"])
    else:
        lo = 0.0
    return max(lo, b[0]) if b is not None else lo


def dist_max(d):
    b = d.get("bounds")
    if b is not None:
        return b[1]
    t, p = d["type"], d["params"]
    if t in ("mpert", "triangular"):
        return p["b"]
    if t == "trunc_normal":
        return p["high"]
    if t == "empirical":
        return max(p["values"])
    if t == "mixture":
        hi_vals = [dist_max(c["dist"]) for c in p["components"]]
        return None if any(v is None for v in hi_vals) else max(hi_vals)
    return None


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


class Data:
    def __init__(self, root):
        at = lambda n: os.path.join(root, n)
        self.crew = {}
        for r in read_csv(at("crew.csv")):
            self.crew[r["crew_id"]] = {
                "skills": set(r["skills"].split("|")),
                "shift": (int(r["shift_start_min"]), int(r["shift_end_min"])),
                "day_cap": int(r["max_work_min_day"]), "total_cap": int(r["total_allowable_min"]),
                "sleep": (int(r["sleep_start_min"]), int(r["sleep_dur_min"]))}
        self.resources = {r["resource_id"]: {"class": r["class"], "capacity": float(r["capacity"])}
                          for r in read_csv(at("resources.csv"))}
        self.compat = [dict(r, flush_min=int(r["flush_min"])) for r in read_csv(at("compatibility.csv"))]
        self.setup = [dict(r, setup_min=int(r["setup_min"])) for r in read_csv(at("setup_matrix.csv"))]
        w = read_json(at("windows.json"))
        self.windows = {x["window_id"]: x["intervals"] for x in w["windows"]}
        self.profiles = w["capacity_profiles"]
        self.blocks = w["protected_blocks"]
        doc = read_json(at("projects.json"))
        self.scenario_id, self.horizon = doc["scenario_id"], doc["horizon_min"]
        self.projects = doc["projects"]
        self.events = read_json(at("events_stream.json"))["events"]
        self.penalty = read_json(at("penalty_profile_example.json"))
        self.acts, self.project_of = {}, {}
        for p in self.projects:
            for a in p["activities"]:
                self.acts[a["activity_id"]] = a
                self.project_of[a["activity_id"]] = p
        self.days = self.horizon // DAY

    def setup_min(self, resource, tags_from, tags_to):
        """Most specific matching row wins; if several are equally specific, the longest."""
        best = (-1, 0)
        for r in self.setup:
            if r["resource_id"] != resource:
                continue
            if r["from_tag"] not in set(tags_from) | {"*"} or r["to_tag"] not in set(tags_to) | {"*"}:
                continue
            score = (r["from_tag"] != "*") + (r["to_tag"] != "*")
            best = max(best, (score, r["setup_min"]))
        return best[1]

    def capacity_at(self, resource, t):
        """Pointwise min of nominal capacity and all overlapping baseline/event profiles (eclipse dips stack)."""
        cap = self.resources[resource]["capacity"]
        for p in self.profiles:
            if p["resource_id"] == resource and any(s <= t < e for s, e in p["intervals"]):
                cap = min(cap, p["capacity"])
        return cap


def staffable(skills, crew_ids, crew):
    """True if distinct crew members can cover the listed skills, one skill each."""
    return any(all(s in crew[c]["skills"] for s, c in zip(skills, pick))
               for pick in permutations(crew_ids, len(skills)))


# ------------------------------------------------------------------ dataset checks
def check_dataset(root):
    missing = [f for f in DATA_FILES if not os.path.exists(os.path.join(root, f))]
    if missing:
        return None, ["missing file(s): " + ", ".join(missing)], []
    d, errors, notes = Data(root), [], []

    def need(ok, msg):
        if not ok:
            errors.append(msg)

    need(len(d.crew) == 4 and d.days == 4, "expected 4 crew over 4 days")
    n_act = sum(len(p["activities"]) for p in d.projects)
    need(len(d.projects) == 14, "expected 14 projects, found %d" % len(d.projects))
    need(n_act == 60 and len(d.acts) == 60, "expected 60 activities with unique ids, found %d" % n_act)

    for out in d.crew:
        left = [c for c in d.crew if c != out]
        held = set().union(*(d.crew[c]["skills"] for c in left))
        need(CORE_SKILLS <= held, "losing %s leaves no one with %s" % (out, CORE_SKILLS - held))
        for aid, a in d.acts.items():
            need(any(staffable(m["skills"], left, d.crew) for m in a["modes"]),
                 "%s cannot be staffed if %s drops out" % (aid, out))

    extra = [(None, p) for p in d.projects]
    extra += [(e, e["payload"]["project_def"]) for e in d.events if e["event_type"] == "OPPORTUNISTIC_SCI"]
    use = {r: 0 for r, v in d.resources.items() if v["class"] == "CONSUMABLE"}
    for event, p in extra:
        ids = {a["activity_id"] for a in p["activities"]}
        need(0 <= p["release_min"] < p["due_min"] <= d.horizon, p["project_id"] + ": bad release/due")
        for a in p["activities"]:
            aid = a["activity_id"]
            need(a["latent_factor"] is not None or a["rho"] == 0, aid + ": rho without a latent factor")
            need(0 <= a["rho"] < 1, aid + ": rho must be in [0, 1)")
            need("window_id" not in a or a["window_id"] in d.windows, aid + ": unknown window")
            if "checkpoints" in a and a["checkpoints"] is not None:
                cps = a["checkpoints"]
                need(isinstance(cps, list) and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in cps)
                     and cps == sorted(set(cps)),
                     aid + ": checkpoints must be a sorted list of unique positive integers")
            if "resume_overhead_min" in a and a["resume_overhead_min"] is not None:
                ro = a["resume_overhead_min"]
                need(isinstance(ro, (int, float)) and not isinstance(ro, bool) and ro >= 0,
                     aid + ": resume_overhead_min must be >= 0")
            need(len({m["mode_id"] for m in a["modes"]}) == len(a["modes"]), aid + ": duplicate mode id")
            for m in a["modes"]:
                where, q = "%s/%s" % (aid, m["mode_id"]), m.get("duration_dist")
                for err in validate_dist(q, where, allow_zero=False):
                    errors.append(err)
                q_hi = dist_max(q) if isinstance(q, dict) and q.get("type") in SUPPORTED_DISTRIBUTIONS else None
                need(m["crew_count"] == len(m["skills"]), where + ": crew_count differs from skills")
                need(set(m["skills"]) <= CORE_SKILLS, where + ": unknown skill")
                need(0 <= m["failure_prob"] < 0.25, where + ": failure_prob must be in [0, 0.25)")
                for r in m["unary_resources"]:
                    need(d.resources.get(r, {}).get("class") == "UNARY", where + ": " + r + " is not unary")
                for r, v in m["cumulative"].items():
                    need(d.resources.get(r, {}).get("class") == "CUMULATIVE" and
                         0 < v <= d.resources[r]["capacity"], where + ": bad demand on " + r)
                for r in m["consumables"]:
                    need(r in use, where + ": unknown consumable " + r)
                if "window_id" in a and a["window_id"] in d.windows and q_hi is not None:
                    need(any(e - s >= q_hi for s, e in d.windows[a["window_id"]]),
                         where + ": longest duration never fits its window")
            if event is None:
                for r, v in a["modes"][0]["consumables"].items():
                    use[r] += v
        edges = {i: [] for i in ids}
        for l in p["temporal_constraints"]:
            tag = "%s -> %s" % (l["src"], l["tgt"])
            need(l["src"] in ids and l["tgt"] in ids, p["project_id"] + ": unknown activity in " + tag)
            need(l["type"] in ("FS", "SS", "FF", "SF"), tag + ": unknown link type")
            lag_d = l.get("min_lag_dist")
            for err in validate_dist(lag_d, tag, allow_zero=True):
                errors.append(err)
            lag_hi = dist_max(lag_d) if isinstance(lag_d, dict) and lag_d.get("type") in SUPPORTED_DISTRIBUTIONS else None
            need(l["max_lag"] is None or lag_hi is None or l["max_lag"] >= lag_hi,
                 tag + ": max_lag below min_lag upper bound")
            need(not l["perishable"] or l["max_lag"] is not None, tag + ": perishable needs max_lag")
            l_factor = l.get("latent_factor")
            l_rho = l.get("rho", 0.0)
            need(isinstance(l_rho, (int, float)) and not isinstance(l_rho, bool) and 0 <= l_rho < 1,
                 tag + ": edge rho must be in [0, 1)")
            need(l_factor is not None or l_rho == 0, tag + ": edge rho > 0 without a latent_factor")
            edges.setdefault(l["src"], []).append(l["tgt"])
        state = {}

        def cyclic(n):
            state[n] = 1
            hit = any(state.get(k) == 1 or (k not in state and cyclic(k)) for k in edges.get(n, []))
            state[n] = 2
            return hit
        need(not any(n not in state and cyclic(n) for n in list(edges)), p["project_id"] + ": cycle")
    for r, v in use.items():
        need(v <= d.resources[r]["capacity"], "%s: %g needed, %g available" % (r, v, d.resources[r]["capacity"]))

    for r in d.compat:
        need(r["zone_scope"] in ("SAME_MODULE", "STATION_WIDE"),
             "compatibility.csv: invalid zone_scope %r for %s/%s" % (r["zone_scope"], r["tag_a"], r["tag_b"]))
        need(r["rule"] in ("FORBIDDEN", "PENALTY_SOFT"),
             "compatibility.csv: invalid rule %r for %s/%s" % (r["rule"], r["tag_a"], r["tag_b"]))
        need(r["flush_min"] >= 0,
             "compatibility.csv: negative flush_min for %s/%s" % (r["tag_a"], r["tag_b"]))

    ex_path = os.path.join(root, "distribution_schema_examples.json")
    if os.path.exists(ex_path):
        ex = read_json(ex_path).get("examples", {})
        need(set(ex) == SUPPORTED_DISTRIBUTIONS,
             "distribution_schema_examples.json missing/extra families: " + str(sorted(set(ex) ^ SUPPORTED_DISTRIBUTIONS)))
        for name, spec in ex.items():
            for err in validate_dist(spec, "examples/" + name, allow_zero=False):
                errors.append(err)
        notes.append("schema: generalized_icdf_v1 | reference families validated: %d/%d" % (len(ex), len(SUPPORTED_DISTRIBUTIONS)))

    need(len(d.events) == 5, "expected 5 events, found %d" % len(d.events))
    need([e["time_min"] for e in d.events] == sorted(e["time_min"] for e in d.events), "events out of order")
    for e in d.events:
        et, pl = e["event_type"], e["payload"]
        need(EVENT_FIELDS.get(et, {"?"}) <= set(pl), e["event_id"] + ": missing payload fields")
        if et in ("RESOURCE_OUTAGE", "CREW_UNAVAILABLE"):
            need(isinstance(pl.get("start"), (int, float)) and isinstance(pl.get("end"), (int, float))
                 and pl["start"] < pl["end"], e["event_id"] + ": start must be < end")
        elif et == "POWER_DERATING":
            prof = pl.get("profile")
            need(isinstance(prof, list) and len(prof) > 0
                 and all(isinstance(seg, dict) and seg.get("start", 1) < seg.get("end", 0)
                         and isinstance(seg.get("capacity"), (int, float)) and seg["capacity"] >= 0
                         for seg in prof),
                 e["event_id"] + ": invalid POWER_DERATING profile")
        elif et == "WINDOW_SHIFT":
            ivs = pl.get("new_intervals")
            need(isinstance(ivs, list) and all(isinstance(iv, list) and len(iv) == 2 and iv[0] < iv[1] for iv in ivs),
                 e["event_id"] + ": invalid WINDOW_SHIFT new_intervals")
    need(any(e["event_type"] == "CREW_UNAVAILABLE" and e["payload"]["start"] == 2 * DAY for e in d.events),
         "no Day-3 crew dropout")
    need(abs(sum(d.penalty["objective_weights"].values()) - 1) < 1e-9, "objective weights do not sum to 1")

    asked = sum(a["modes"][0]["crew_count"] * dist_mean(a["modes"][0]["duration_dist"]) for a in d.acts.values())
    must = sum(a["modes"][0]["crew_count"] * dist_mean(a["modes"][0]["duration_dist"])
               for a in d.acts.values() if d.project_of[a["activity_id"]]["mandatory"])
    allowed = sum(c["total_cap"] for c in d.crew.values())
    gross = sum((c["shift"][1] - c["shift"][0]) * d.days for c in d.crew.values())
    need(round(asked / 60, 2) == 119.93, "requested work is %.2f h, expected 119.93 h" % (asked / 60))
    need(allowed == 6000 and gross == 11520, "expected 100.0 h allowed inside 192.0 h of shifts")
    notes.append("%d crew, %d days, %d projects (%d mandatory), %d activities, %d events" % (
        len(d.crew), d.days, len(d.projects), sum(p["mandatory"] for p in d.projects), n_act, len(d.events)))
    notes.append("requested %.2f h (mandatory %.2f h), allowed %.1f h, shifts %.1f h" % (
        asked / 60, must / 60, allowed / 60, gross / 60))

    gen = os.path.join(root, "generate_dataset.py")
    if os.path.exists(gen):
        spec = importlib.util.spec_from_file_location("generate_dataset", gen)
        module = importlib.util.module_from_spec(spec)
        sys.dont_write_bytecode = True
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as tmp:
            module.generate(tmp)
            changed = [f for f in DATA_FILES
                       if not filecmp.cmp(os.path.join(tmp, f), os.path.join(root, f), shallow=False)]
        need(not changed, "differs from generate_dataset.py output: " + ", ".join(changed))
        if not changed:
            notes.append("all %d data files match generate_dataset.py exactly" % len(DATA_FILES))
    return d, errors, notes


# ----------------------------------------------------------------- schedule checks
def _active_disruption_reason(d, aid, prev_x, events, now):
    """Return an exemption tag if an event with time_min <= now hits this active task, else None."""
    ps, pe = prev_x["planned_start_min"], prev_x["planned_end_min"]
    if not (ps <= now < pe):
        return None
    act = d.acts[aid]
    modes = {m["mode_id"]: m for m in act["modes"]}
    mode = modes.get(prev_x["mode_id"])
    if mode is None:
        return None
    preempt = bool(act.get("preemptible", False))
    for e in events:
        if e.get("time_min", float("inf")) > now:
            continue
        et, pl = e.get("event_type"), e.get("payload", {})
        if et == "CREW_UNAVAILABLE":
            if (pl.get("crew_id") in prev_x["crew_ids"]
                    and pl.get("start", 0) <= now < pl.get("end", 0)
                    and ps < pl["end"] and pe > pl["start"]):
                return "PREEMPT_CREW" if preempt else "FAULT_CREW"
        elif et == "RESOURCE_OUTAGE":
            if (pl.get("resource_id") in mode["unary_resources"]
                    and pl.get("start", 0) <= now < pl.get("end", 0)
                    and ps < pl["end"] and pe > pl["start"]):
                return "PREEMPT_RES" if preempt else "FAULT_RES"
        elif et == "POWER_DERATING":
            res_id = pl.get("resource_id")
            if res_id in mode["cumulative"]:
                for seg in pl.get("profile", []):
                    if seg.get("start", 0) <= now < seg.get("end", 0) and ps < seg["end"] and pe > seg["start"]:
                        return "PREEMPT_POWER" if preempt else None
        elif et == "WINDOW_SHIFT":
            if act.get("window_id") == pl.get("window_id"):
                ivs = pl.get("new_intervals", [])
                if not any(lo <= ps and pe <= hi for lo, hi in ivs):
                    return "PREEMPT_WIN" if preempt else None
    return None


def check_schedule(d, schedule, previous=None, now=None, events=None):
    bad, notes = [], []
    fail = lambda code, msg: bad.append("%s  %s" % (code, msg))
    valid_policies = {"EARLIEST_SAFE_ASAP", "FIXED_BUFFER", "REACTIVE_ORDER"}
    pol = schedule.get("policy_type")
    if pol is not None and pol not in valid_policies:
        fail("INPUT", "unknown policy_type %r (expected one of %s)" % (pol, sorted(valid_policies)))
    plan = {}
    for x in schedule["assignments"]:
        aid = x["activity_id"]
        if aid not in d.acts:
            fail("INPUT", "unknown activity " + aid)
            continue
        if aid in plan:
            fail("HC-12", aid + " appears more than once")
            continue
        modes = {m["mode_id"]: m for m in d.acts[aid]["modes"]}
        if x["mode_id"] not in modes:
            fail("INPUT", "%s has no mode %s" % (aid, x["mode_id"]))
            continue
        s, e = x["planned_start_min"], x["planned_end_min"]
        if not (isinstance(s, (int, float)) and isinstance(e, (int, float)) and 0 <= s <= e):
            fail("INPUT", "%s has invalid planned interval [%r, %r]" % (aid, s, e))
            continue
        segs = x.get("segments")
        if segs is not None:
            if (not isinstance(segs, list) or not segs
                    or any(not isinstance(g, dict) or not isinstance(g.get("start"), (int, float))
                           or not isinstance(g.get("end"), (int, float)) or g["start"] >= g["end"]
                           or not isinstance(g.get("crew_ids"), list) for g in segs)):
                fail("INPUT", "%s has malformed segments" % aid)
                continue
            if segs[0]["start"] != s or segs[-1]["end"] != e:
                fail("INPUT", "%s segments must span [planned_start_min, planned_end_min]" % aid)
            for g1, g2 in zip(segs, segs[1:]):
                if g1["end"] > g2["start"]:
                    fail("HC-12", "%s segments overlap or are unsorted" % aid)
            if len(segs) > 1 and not d.acts[aid].get("preemptible", False):
                fail("HC-12", "%s is NON_PREEMPTIVE and cannot have multiple segments" % aid)
            for g in segs:
                if len(g["crew_ids"]) != modes[x["mode_id"]]["crew_count"] or any(c not in d.crew for c in g["crew_ids"]) or not staffable(modes[x["mode_id"]]["skills"], g["crew_ids"], d.crew):
                    fail("HC-04", "%s segment [%g,%g] has invalid/unqualified crew %s" % (aid, g["start"], g["end"], g["crew_ids"]))
        plan[aid] = {"s": s, "e": e, "crew": list(x["crew_ids"]),
                     "m": modes[x["mode_id"]], "a": d.acts[aid], "mode_id": x["mode_id"],
                     "segments": segs}
    overlap = lambda s1, e1, s2, e2: s1 < e2 and s2 < e1

    for p in d.projects:
        ids = [a["activity_id"] for a in p["activities"]]
        done = [i for i in ids if i in plan]
        if p["mandatory"] and len(done) < len(ids):
            fail("HC-03", "%s is mandatory but is missing %s" % (p["project_id"], ", ".join(i for i in ids if i not in plan)))
        elif done and len(done) < len(ids):
            notes.append("%s is only partly scheduled, so it earns no value" % p["project_id"])
        for l in p["temporal_constraints"]:
            if l["tgt"] not in plan:
                continue
            tag = "%s -> %s" % (l["src"], l["tgt"])
            if l["src"] not in plan:
                fail("HC-01", tag + ": the first task is not scheduled")
                continue
            i, j = plan[l["src"]], plan[l["tgt"]]
            gap = (j["s"] if l["type"][1] == "S" else j["e"]) - (i["e"] if l["type"][0] == "F" else i["s"])
            if gap < dist_mean(l["min_lag_dist"]) - 1e-9:
                fail("HC-01", "%s: gap %g min, needs %g" % (tag, gap, dist_mean(l["min_lag_dist"])))
            if l["max_lag"] is not None and gap > l["max_lag"]:
                fail("HC-02", "%s: gap %g min, allowed %g" % (tag, gap, l["max_lag"]))
            if l["same_day"] and (i["e"] - 1) // DAY != (j["e"] - 1) // DAY:
                fail("HC-02", tag + ": must finish on the same day")

    used = {}
    for aid, x in plan.items():
        a, m, p, s, e = x["a"], x["m"], d.project_of[aid], x["s"], x["e"]
        if s < max(p["release_min"], a.get("earliest_start_min", 0)):
            fail("HC-03", "%s starts at %g, before its release" % (aid, s))
        if e > min(p["due_min"], a.get("latest_end_min", d.horizon)):
            fail("HC-03", "%s ends at %g, after its deadline" % (aid, e))
        if e - s < dist_min(m["duration_dist"]):
            fail("HC-12", "%s is planned for %g min, below its minimum %g" % (aid, e - s, dist_min(m["duration_dist"])))
        elif e - s < dist_mean(m["duration_dist"]) - 1:
            notes.append("%s is planned for %g min, below its average %.0f" % (aid, e - s, dist_mean(m["duration_dist"])))
        if any(c not in d.crew for c in x["crew"]) or len(set(x["crew"])) != len(x["crew"]):
            fail("HC-04", "%s has unknown or repeated crew %s" % (aid, x["crew"]))
            x["crew"] = []
            continue
        if len(x["crew"]) != m["crew_count"] or not staffable(m["skills"], x["crew"], d.crew):
            fail("HC-04", "%s needs %s, got %s" % (aid, "+".join(m["skills"]) or "no crew", x["crew"]))
        for c in x["crew"]:
            lo, hi = d.crew[c]["shift"]
            base = (s // DAY) * DAY
            if s < base + lo or e > base + hi:
                fail("HC-12" if a["same_shift"] and base + lo <= s < base + hi else "HC-07",
                     "%s runs outside %s's shift" % (aid, c))
            for b in d.blocks:
                if b["crew_id"] == c:
                    bs = base + b["start_min_of_day"]
                    if overlap(s, e, bs, bs + b["dur_min"]):
                        fail("HC-07", "%s overlaps %s's %s" % (aid, c, b["block"].lower()))
            sl_start, sl_dur = d.crew[c]["sleep"]
            for day_off in (-1, 0):
                ss = base + day_off * DAY + sl_start
                if overlap(s, e, ss, ss + sl_dur):
                    fail("HC-07", "%s overlaps %s's sleep" % (aid, c))
            used[(c, s // DAY)] = used.get((c, s // DAY), 0) + e - s
        if "window_id" in a and not any(lo <= s and e <= hi for lo, hi in d.windows[a["window_id"]]):
            fail("HC-11", "%s is not inside a %s window" % (aid, a["window_id"]))

    for c, info in d.crew.items():
        for day in range(d.days):
            if used.get((c, day), 0) > info["day_cap"]:
                fail("HC-07", "%s works %g min on day %d, cap %d" % (c, used[(c, day)], day + 1, info["day_cap"]))
        if sum(v for (k, _), v in used.items() if k == c) > info["total_cap"]:
            fail("HC-07", "%s is over the total cap" % c)

    # HC-04 crew overlap (all pairs) and HC-05 unary overlap (all pairs) + consecutive setup
    ordered = sorted(plan, key=lambda k: (plan[k]["s"], k))
    for i, j in combinations(ordered, 2):
        x, y = plan[i], plan[j]
        for c in set(x["crew"]) & set(y["crew"]):
            if overlap(x["s"], x["e"], y["s"], y["e"]):
                fail("HC-04", "%s does %s and %s at the same time" % (c, i, j))
        for r in set(x["m"]["unary_resources"]) & set(y["m"]["unary_resources"]):
            if overlap(x["s"], x["e"], y["s"], y["e"]):
                fail("HC-05", "%s and %s overlap on %s" % (i, j, r))
    by_unary = {}
    for aid in ordered:
        for r in plan[aid]["m"]["unary_resources"]:
            by_unary.setdefault(r, []).append(aid)
    for r, seq in by_unary.items():
        for i, j in zip(seq, seq[1:]):
            x, y = plan[i], plan[j]
            if not overlap(x["s"], x["e"], y["s"], y["e"]):
                gap = d.setup_min(r, x["a"]["tags"], y["a"]["tags"])
                if y["s"] < x["e"] + gap:
                    fail("HC-05", "%s on %s starts %g min after %s, needs %d setup" % (j, r, y["s"] - x["e"], i, gap))

    # HC-08 compatibility matrix: FORBIDDEN rules prohibit overlap symmetrically
    # (within SAME_MODULE or STATION_WIDE) and enforce directional flush_min (tag_a -> tag_b).
    # Tagged protected blocks (e.g., EXERCISE carrying HIGH_VIBRATION) participate against activities.
    spans = [(k, x["s"], x["e"], x["a"]["zone"], set(x["a"]["tags"]), False) for k, x in plan.items()]
    spans += [("%s %s day %d" % (b["crew_id"], b["block"].lower(), day + 1),
               day * DAY + b["start_min_of_day"],
               day * DAY + b["start_min_of_day"] + b["dur_min"],
               b["zone"], set(b["tags"]), True)
              for b in d.blocks if b["tags"] for day in range(d.days)]
    for r in d.compat:
        if r["rule"] != "FORBIDDEN":
            continue
        scope = r["zone_scope"]
        for x in spans:
            if r["tag_a"] not in x[4]:
                continue
            for y in spans:
                if x[0] == y[0] or (x[5] and y[5]) or r["tag_b"] not in y[4]:
                    continue
                if scope == "SAME_MODULE" and x[3] != y[3]:
                    continue
                if overlap(x[1], x[2], y[1], y[2]):
                    fail("HC-08", "[%s overlap] %s (%s, %s) overlaps %s (%s, %s)" % (
                        scope, x[0], r["tag_a"], x[3], y[0], r["tag_b"], y[3]))
                elif 0 <= y[1] - x[2] < r["flush_min"]:
                    fail("HC-08", "[%s flush] %s (%s) -> %s (%s) gap %g min < %d" % (
                        scope, x[0], r["tag_a"], y[0], r["tag_b"], y[1] - x[2], r["flush_min"]))

    for res, info in d.resources.items():
        if info["class"] == "CUMULATIVE":
            loads = [(x["s"], x["e"], x["m"]["cumulative"][res]) for x in plan.values() if res in x["m"]["cumulative"]]
            times = {s for s, _, _ in loads} | {s for p in d.profiles if p["resource_id"] == res for s, _ in p["intervals"]}
            for t in sorted(times):
                q = sum(v for s, e, v in loads if s <= t < e)
                if q > d.capacity_at(res, t) + 1e-9:
                    fail("HC-06", "%s at t=%g: %g used, %g available" % (res, t, q, d.capacity_at(res, t)))
        elif info["class"] == "CONSUMABLE":
            q = sum(x["m"]["consumables"].get(res, 0) for x in plan.values())
            if q > info["capacity"]:
                fail("HC-09", "%s: %g used, %g available" % (res, q, info["capacity"]))

    if previous is not None:
        ev_list = d.events if events is None else events
        for x in previous["assignments"]:
            if x["planned_start_min"] > now:
                continue
            aid = x["activity_id"]
            y = plan.get(aid)
            if x["planned_end_min"] <= now:
                # Completed tasks are unconditionally frozen
                if y is None or (y["s"], sorted(y["crew"]), y["mode_id"]) != (
                        x["planned_start_min"], sorted(x["crew_ids"]), x["mode_id"]):
                    fail("HC-10", "%s had already completed by t=%g and was changed" % (aid, now))
                continue
            # Active task (planned_start_min <= now < planned_end_min)
            reason = _active_disruption_reason(d, aid, x, ev_list, now)
            if reason is None:
                if y is None or (y["s"], sorted(y["crew"]), y["mode_id"]) != (
                        x["planned_start_min"], sorted(x["crew_ids"]), x["mode_id"]):
                    fail("HC-10", "%s had already started by t=%g and was changed" % (aid, now))
            elif reason.startswith("FAULT_"):
                notes.append("HC-10 note: %s (%s) allowed NON_PREEMPTIVE fault re-dispatch at t=%g" % (aid, reason, now))
            else:
                # PREEMPT_* handover/pause allowed: start & mode locked (unless mode unstaffable), prefix crew locked
                if y is None:
                    fail("HC-10", "%s was active at t=%g and was dropped during %s" % (aid, now, reason))
                    continue
                if y["s"] != x["planned_start_min"]:
                    fail("HC-10", "%s changed start time during %s handover at t=%g" % (aid, reason, now))
                if y["mode_id"] != x["mode_id"]:
                    if reason == "PREEMPT_CREW":
                        avail = [c for c in d.crew if not any(
                            e.get("event_type") == "CREW_UNAVAILABLE" and e.get("time_min", float("inf")) <= now
                            and e["payload"].get("crew_id") == c
                            and e["payload"].get("start", 0) <= now < e["payload"].get("end", 0)
                            for e in ev_list)]
                        prev_m = next((m for m in d.acts[aid]["modes"] if m["mode_id"] == x["mode_id"]), None)
                        if prev_m and staffable(prev_m["skills"], avail, d.crew):
                            fail("HC-10", "%s changed mode during %s even though original mode is staffable" % (aid, reason))
                    else:
                        fail("HC-10", "%s changed mode during %s handover at t=%g" % (aid, reason, now))
                segs = y.get("segments")
                if segs:
                    first = segs[0]
                    if first["start"] != x["planned_start_min"] or sorted(first["crew_ids"]) != sorted(x["crew_ids"]):
                        fail("HC-10", "%s prefix segment changed start/crew during %s at t=%g" % (aid, reason, now))
                notes.append("HC-10 note: %s allowed PREEMPTIVE handover/pause (%s) at t=%g" % (aid, reason, now))
    full = [p for p in d.projects if all(a["activity_id"] in plan for a in p["activities"])]
    notes.append("%d activities scheduled, %d of %d projects complete" % (len(plan), len(full), len(d.projects)))
    return bad, notes


def main():
    ap = argparse.ArgumentParser(description="Check the NSH 2027 starter dataset and, optionally, a schedule.")
    ap.add_argument("--data", default=os.path.dirname(os.path.abspath(__file__)), help="dataset folder")
    ap.add_argument("--schedule", help="schedule JSON to check")
    ap.add_argument("--previous", help="earlier schedule JSON, for the locked-past check (HC-10)")
    ap.add_argument("--now", type=int, help="current time in minutes, used with --previous")
    ap.add_argument("--events", help="optional events JSON for HC-10 handover exemptions (defaults to dataset events_stream.json; pass 'none' to disable)")
    args = ap.parse_args()
    if (args.previous is None) != (args.now is None):
        ap.error("--previous and --now go together")

    d, errors, notes = check_dataset(args.data)
    print("DATASET   " + ("PASS" if not errors else "FAIL"))
    for n in notes:
        print("  " + n)
    for e in errors:
        print("  ERROR  " + e)
    if d is None or errors or not args.schedule:
        return 1 if errors else 0

    previous = read_json(args.previous) if args.previous else None
    if args.events is None:
        events = d.events
    elif args.events.lower() == "none":
        events = []
    else:
        ev_doc = read_json(args.events)
        events = ev_doc["events"] if isinstance(ev_doc, dict) else ev_doc
    bad, notes = check_schedule(d, read_json(args.schedule), previous, args.now, events=events)
    print("SCHEDULE  " + ("PASS" if not bad else "FAIL (%d problems)" % len(bad)))
    for n in notes:
        print("  " + n)
    for b in bad:
        print("  " + b)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
