from collections import Counter, defaultdict
from copy import deepcopy
import csv, json, itertools, math
from pathlib import Path
from graphlib import TopologicalSorter
import numpy as np
from distributions import stats, validate

DATA = Path(__file__).parent / "data"


def read(name):
    return json.loads((DATA / (name + ".json")).read_text())


def starter():
    d = read("projects")
    for key in ("crew", "resources", "setup_matrix", "compatibility"):
        with (DATA / (key + ".csv")).open() as f:
            d[key] = list(csv.DictReader(f))
    return dict(
        d, windows=read("windows"), penalty_profile=read("penalty_profile_example")
    )


def require(test, msg):
    if not test:
        raise ValueError(msg)


def mask(s, e):
    s = max(0, s)
    return ((1 << max(0, e - s)) - 1) << s if e > s else 0


def bits(arr):
    return int.from_bytes(np.packbits(arr, bitorder="little"), "little")


def runs(x, n):
    """Bit t survives iff every minute in [t,t+n) is available."""
    k = 1
    while k < n and x:
        step = min(k, n - k)
        x &= x >> step
        k += step
    return x


def first(x):
    return (x & -x).bit_length() - 1


def spans(x):
    return x.get("segments") or [
        dict(
            start=x["planned_start_min"],
            end=x["planned_end_min"],
            crew_ids=x["crew_ids"],
        )
    ]


def overrides(d, o):
    if o is None:
        return
    require(isinstance(o, dict), "Invalid override")
    global_dist = "type" in o
    acts, edges = o.get("by_activity", {}), o.get("by_edge", {})
    if global_dist:
        validate(o)
        require(
            isinstance(o.get("apply_to_lags", False), bool), "Invalid apply_to_lags"
        )
    else:
        require(
            o
            and not set(o) - {"by_activity", "by_edge"}
            and isinstance(acts, dict)
            and isinstance(edges, dict),
            "Invalid override map",
        )
        for k in acts.values():
            validate(k)
        for k in edges.values():
            validate(k, True)
    seen = set()
    for p in d["projects"]:
        for a in p["activities"]:
            i = a["activity_id"]
            for m in a["modes"]:
                key = i + "/" + m["mode_id"]
                seen.update((key, i))
                m["duration_dist"] = (
                    o if global_dist else acts.get(key, acts.get(i, m["duration_dist"]))
                )
        for e in p["temporal_constraints"]:
            key = e["src"] + "->" + e["tgt"]
            seen.add(key)
            if (
                global_dist
                and o.get("apply_to_lags")
                and stats(e["min_lag_dist"])[0] > 0
            ):
                e["min_lag_dist"] = o
            elif key in edges:
                e["min_lag_dist"] = edges[key]
    require(not (set(acts) | set(edges)) - seen, "Unknown override key")


def qualified_teams(crew, skills, free):
    """Test each distinct team once using bipartite matching."""
    counts = Counter(skills)
    pools = {skill: {c for c in crew if free[c] and skill in crew[c]["skills"]}
             for skill in counts}
    if any(len(pools[k]) < count for k, count in counts.items()):
        return []
    eligible = sorted(set().union(*pools.values()))
    roles = sorted(skills, key=lambda k: len(pools[k]))

    def feasible(team):
        if len(counts) <= 1:
            return True
        assigned = {}

        def match(index, seen):
            for member in team:
                if member in seen or member not in pools[roles[index]]:
                    continue
                seen.add(member)
                if member not in assigned or match(assigned[member], seen):
                    assigned[member] = index
                    return True
            return False

        return all(match(i, set()) for i in range(len(roles)))

    return [team for team in itertools.combinations(eligible, len(skills)) if feasible(team)]


class Model:
    def __init__(self, source, override=None):
        d = self.d = deepcopy(source)
        require(
            d["distribution_schema"] == "generalized_icdf_v1" and d["scenario_id"],
            "Invalid scenario",
        )
        overrides(d, override)
        H = self.H = d["horizon_min"]
        require(isinstance(H, int) and 0 < H <= 525600, "Invalid horizon")
        self.days = range(math.ceil(H / 1440))
        self.all = mask(0, H)
        w = d["windows"]
        self.windows = {r["window_id"]: r["intervals"] for r in w["windows"]}
        self.rules = []
        for r in d["compatibility"]:
            require(
                r["zone_scope"] in ("SAME_MODULE", "STATION_WIDE")
                and int(r["flush_min"]) >= 0
                and r["rule"] in ("FORBIDDEN", "PENALTY_SOFT"),
                "Invalid compatibility",
            )
            if r["rule"] == "FORBIDDEN":
                self.rules.append(r)
        self.setup = d["setup_matrix"]
        self.blocked = defaultdict(int)
        self.capacity = {}
        self.stock = {}
        self.resources = {r["resource_id"]: r for r in d["resources"]}
        for i, r in self.resources.items():
            cap = float(r["capacity"])
            require(
                cap >= 0 and r["class"] in ("UNARY", "CUMULATIVE", "CONSUMABLE"),
                "Invalid capacity",
            )
            if r["class"] == "CUMULATIVE":
                self.capacity[i] = np.full(H, cap)
            if r["class"] == "CONSUMABLE":
                self.stock[i] = np.full(H, cap)
        for r in d.get("resupplies", []):
            self.stock[r["resource_id"]][r["time_min"] :] += r["amount"]
        for r in w["capacity_profiles"]:
            for s, e in r["intervals"]:
                cap = self.capacity[r["resource_id"]][max(s, 0) : e]
                np.minimum(cap, float(r["capacity"]), out=cap)
        self.crew = {}
        self.free = {}
        self.blocks = []
        for c in d["crew"]:
            i = c["crew_id"]
            require(i not in self.crew, "Duplicate crew")
            self.crew[i] = c
            if isinstance(c["skills"], str):
                c["skills"] = c["skills"].split("|")
            for k in (
                "shift_start_min",
                "shift_end_min",
                "sleep_start_min",
                "sleep_dur_min",
                "max_work_min_day",
                "total_allowable_min",
            ):
                c[k] = int(c[k])
            for k, v in [("eta_up", 0.001), ("eta_down", 0.0045), ("fatigue_max", 0.9)]:
                c[k] = float(c.get(k, v))
            available = 0
            for day in self.days:
                b = day * 1440
                available |= mask(b + c["shift_start_min"], b + c["shift_end_min"])
            for day in range(-1, len(self.days)):
                s = 1440 * day + c["sleep_start_min"]
                available &= ~mask(s, s + c["sleep_dur_min"])
            self.free[i] = available & self.all
        for r in w["protected_blocks"]:
            for day in self.days:
                s = day * 1440 + r["start_min_of_day"]
                e = s + r["dur_min"]
                self.free[r["crew_id"]] &= ~mask(s, e)
                self.blocks.append((s, e, r))
        self.absent = defaultdict(int)
        for i, s, e in d.get("_out", []):
            self.blocked[i] |= mask(s, min(e, H))
            if i in self.free:
                self.free[i] &= ~self.blocked[i]
                self.absent[i] |= self.blocked[i]
        self.a = {}
        self.p = {}
        self.m = {}
        self.pre = defaultdict(list)
        self.post = defaultdict(list)
        self.teams = {}
        self.dur = {}
        self.lag = {}
        self.static = {}
        self.orders = {}
        factors = set()
        for p in d["projects"]:
            pid = p["project_id"]
            require(
                pid not in self.orders
                and p["activities"]
                and isinstance(p["mandatory"], bool)
                and p["priority_weight"] > 0,
                "Invalid or duplicate project",
            )
            graph = {}
            for a in p["activities"]:
                i = a["activity_id"]
                require(
                    i not in self.a and a["modes"] and 0 <= a["rho"] < 1,
                    "Duplicate or invalid activity " + i,
                )
                graph[i] = []
                cp = a.get("checkpoints", [])
                require(
                    cp == sorted(set(cp))
                    and all(isinstance(v, int) and v > 0 for v in cp)
                    and a.get("resume_overhead_min", 10) >= 0,
                    "Invalid checkpoints",
                )
                if a.get("latent_factor"):
                    factors.add(a["latent_factor"])
                self.a[i] = a
                self.p[i] = p
                a["lo"] = max(0, p["release_min"], a.get("earliest_start_min", 0))
                a["hi"] = min(H, p["due_min"], a.get("latest_end_min", H))
                allowed = self.all
                if a.get("window_id"):
                    allowed = 0
                    for s, e in self.windows[a["window_id"]]:
                        allowed |= mask(s, min(H, e))
                for s, e, r in self.blocks:
                    gap = self.flush(r, a)
                    if gap >= 0:
                        allowed &= ~mask(s - self.flush(a, r), e + gap)
                for m in a["modes"]:
                    k = i, m["mode_id"]
                    require(
                        k not in self.m
                        and m["crew_count"] == len(m["skills"])
                        and 0 <= m["failure_prob"] < 0.25,
                        "Invalid mode",
                    )
                    validate(m["duration_dist"])
                    self.dur[k] = stats(m["duration_dist"])
                    self.m[k] = m
                    free = allowed
                    for r in m["unary_resources"]:
                        require(
                            self.resources[r]["class"] == "UNARY", "Invalid hardware"
                        )
                        free &= ~self.blocked[r]
                    for r, q in m["cumulative"].items():
                        require(q >= 0, "Negative load")
                        free &= bits(self.capacity[r] >= q - 1e-8)
                    for r, q in m["consumables"].items():
                        require(r in self.stock and q >= 0, "Invalid consumable")
                    self.static[k] = free
                    skills = tuple(m["skills"])
                    if skills not in self.teams:
                        self.teams[skills] = qualified_teams(self.crew, skills, self.free)
            for e in p["temporal_constraints"]:
                i, j = e["src"], e["tgt"]
                require(
                    i in graph
                    and j in graph
                    and e["type"] in ("SS", "FS", "FF", "SF")
                    and 0 <= e.get("rho", 0) < 1,
                    "Invalid edge",
                )
                validate(e["min_lag_dist"], True)
                if e.get("latent_factor"):
                    factors.add(e["latent_factor"])
                graph[j].append(i)
                self.pre[j].append(e)
                self.post[i].append(e)
                self.lag[i, j] = stats(e["min_lag_dist"])
            self.orders[pid] = list(TopologicalSorter(graph).static_order())
        self.factors = sorted(factors)
        self.corr = d.get("correlation_matrix")
        if self.corr is not None:
            mat = np.array(self.corr)
            require(
                mat.shape == (len(factors), len(factors))
                and np.allclose(mat, mat.T)
                and np.allclose(mat.diagonal(), 1)
                and np.linalg.eigvalsh(mat).min() >= -1e-8,
                "Invalid correlation matrix",
            )
        self.base = (
            sum(p["priority_weight"] for p in d["projects"] if not p.get("_opp")) or 1
        )

    def flush(self, a, b):
        best = -1
        for r in self.rules:
            if r["zone_scope"] == "SAME_MODULE" and a.get("zone") != b.get("zone"):
                continue
            if r["tag_a"] in a.get("tags", []) and r["tag_b"] in b.get("tags", []):
                best = max(best, int(r["flush_min"]))
            if r["tag_b"] in a.get("tags", []) and r["tag_a"] in b.get("tags", []):
                best = max(best, 0)
        return best

    def gap(self, r, i, j):
        a, b = self.a[i], self.a[j]
        if r in self.crew:
            z, y = a["zone"], b["zone"]
            t = self.d.get("transit_matrix") or {}
            return int(t.get(z, {}).get(y, t.get(z + "->" + y, 0))) if z != y else 0
        best = (-1, 0)
        for row in self.setup:
            x, y = row["from_tag"], row["to_tag"]
            if (
                row["resource_id"] == r
                and (x == "*" or x in a["tags"])
                and (y == "*" or y in b["tags"])
            ):
                best = max(best, ((x != "*") + (y != "*"), int(row["setup_min"])))
        return best[1]

    def mode(self, x):
        return self.m[x["activity_id"], x["mode_id"]]


def penalty(p, profile):
    if p.get("_opp"):
        return 0
    if p.get("omission_penalty") is not None:
        return p["omission_penalty"]
    key = "mandatory" if p["mandatory"] else "optional"
    return (
        p["priority_weight"] * profile["point_penalties"][key + "_omission_multiplier"]
    )


def sequences(plan):
    seq = defaultdict(list)
    for x in sorted(plan.values(), key=lambda x: x["planned_start_min"]):
        for r in x["resource_locks"]:
            seq[r].append(x["activity_id"])
    return dict(seq)
