"""Run from repository root with python -m ci.quality."""
import json
import os
import resource
from copy import deepcopy
from pathlib import Path
from statistics import mean, stdev

from benchmark import synthetic
from data.validate_dataset import Data, check_schedule
from model import Model, starter, read
from solver import solve
from simulation import Samples, evaluate


def scenario(size):
    if size == 60:
        d = starter()
        examples = list(read("distribution_schema_examples")["examples"].values())[1:]
        for j, project in enumerate(d["projects"]):
            for mode in project["activities"][0]["modes"]:
                mode["duration_dist"] = examples[j % len(examples)]
        return d
    d = synthetic()
    for j in range((size - 120) // 4):
        project = deepcopy(d["projects"][14 + j % 15])
        project.update(project_id=f"EXTRA-{j}", mandatory=False)
        for a in project["activities"]:
            a["activity_id"] += f"-{j}"
        for edge in project["temporal_constraints"]:
            for key in ("src", "tgt"):
                edge[key] += f"-{j}"
        d["projects"].append(project)
    return d


def reference(b):
    # Use the supplied independent validator with the actual distributions,
    # extended crew roster and window calendar for this fixture.
    ref = Data("data")
    ref.projects, ref.acts, ref.project_of = b.d["projects"], b.a, b.p
    ref.horizon, ref.days = b.H, len(b.days)
    ref.windows = b.windows
    ref.blocks = b.d["windows"]["protected_blocks"]
    ref.profiles = b.d["windows"]["capacity_profiles"]
    ref.crew = {i: dict(skills=set(c["skills"]), day_cap=c["max_work_min_day"],
                        total_cap=c["total_allowable_min"],
                        shift=(c["shift_start_min"], c["shift_end_min"]),
                        sleep=(c["sleep_start_min"], c["sleep_dur_min"]))
                for i, c in b.crew.items()}
    return ref


def main():
    ceiling = 8 * 1024 ** 3
    resource.setrlimit(resource.RLIMIT_AS, (ceiling, ceiling))
    rows = []
    output = Path("/tmp/quality.json")
    for size in (60, 120, 500):
        b = Model(scenario(size))
        assert len(b.a) == size
        validator = reference(b)
        values = []
        for seed in (42027, 42028, 42029):
            result = solve(b, dict(seed=seed, iterations=4, time_budget_sec=20))
            errors, _ = check_schedule(validator, result)
            if errors:
                raise AssertionError(errors)
            plan = {x["activity_id"]: x for x in result["assignments"]}
            metrics = evaluate(b, plan, Samples(b, 512, seed + 9000), b.d["penalty_profile"])
            values.append(metrics["robustness"])
            rows.append(dict(revision=os.getenv("GITHUB_SHA", "local"), size=size,
                             seed=seed, evaluation_seed=seed + 9000,
                             profile=b.d["penalty_profile"], metrics=metrics,
                             solve_ms=result["solve_time_ms"],
                             cpu_limit=Path("/sys/fs/cgroup/cpu.max").read_text().strip(),
                             address_space_bytes=resource.getrlimit(resource.RLIMIT_AS)[0],
                             cgroup_memory_bytes=Path("/sys/fs/cgroup/memory.max").read_text().strip()))
            output.write_text(json.dumps(rows, indent=2))
            print(size, seed, values[-1], flush=True)
        # One-sided 95% Student t upper bound across three solver seeds.
        upper = mean(values) + 2.920 * stdev(values) / len(values) ** .5
        if upper < {60: .30, 120: .10, 500: .10}[size]:
            raise AssertionError(f"{size}: robustness upper bound {upper} below floor")


if __name__ == "__main__":
    main()
