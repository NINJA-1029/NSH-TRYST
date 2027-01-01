"""Reproducible public and synthetic experiments. Never uses hidden inputs."""

import json, resource, time
from copy import deepcopy
from model import starter, read, Model
from solver import solve
from simulation import evaluate, Samples
from data.validate_dataset import Data, check_schedule


def synthetic():
    d = starter()
    w = d["windows"]
    d["scenario_id"] = "SYNTHETIC-6C7D120A"
    d["horizon_min"] = w["horizon_min"] = 10080
    w["scenario_id"] = d["scenario_id"]
    for block in w["windows"] + w["capacity_profiles"]:
        block["intervals"] += [
            [s + 5760, e + 5760] for s, e in block["intervals"] if e <= 4320
        ]
    for c in d["crew"]:
        c["total_allowable_min"] = 2625
    for idx, c in enumerate(d["crew"][:2]):
        key = "C0" + str(5 + idx)
        d["crew"].append(dict(c, crew_id=key, name=["Pilot_E", "Tech_F"][idx]))
        w["protected_blocks"].extend(
            [
                dict(v, crew_id=key)
                for v in w["protected_blocks"]
                if v["crew_id"] == c["crew_id"]
            ]
        )
    dist = list(read("distribution_schema_examples")["examples"].values())
    for k in range(15):
        lo = 4320 + 1440 * (k % 4)
        a = []
        edges = []
        for j in range(4):
            i = f"LAB-{k + 1:02}-{j + 1}"
            mode = dict(
                mode_id="STD",
                skills=[["BIO", "MED", "ROBOTICS", "ENG"][j]],
                crew_count=1,
                duration_dist=dist[(k + j) % 8],
                unary_resources=[
                    ["GLOVEBOX_1", "CENTRIFUGE_1", "ROBOT_ARM_1", "AIRLOCK_1"][j]
                ],
                cumulative={"POWER_BUS_A": 2.5},
                consumables={},
                failure_prob=0,
            )
            a.append(
                dict(
                    activity_id=i,
                    modes=[mode],
                    zone="LAB_BIO",
                    tags=[],
                    latent_factor="LAB_CONTAM",
                    rho=0.5,
                    preemptible=True,
                    same_shift=True,
                    load_kappa=1.1,
                )
            )
            if j:
                edges.append(
                    dict(
                        src=a[-2]["activity_id"],
                        tgt=i,
                        type="FS",
                        min_lag_dist=dict(
                            type="triangular", params=dict(a=0, m=2, b=6)
                        ),
                        max_lag=None,
                        same_day=False,
                        perishable=False,
                    )
                )
        d["projects"].append(
            dict(
                project_id=f"P-LAB-{k + 1:02}",
                name=f"Orbital materials run {k + 1}",
                mandatory=k < 4,
                priority_weight=90,
                omission_penalty=100,
                release_min=lo,
                due_min=10080,
                activities=a,
                temporal_constraints=edges,
            )
        )
    return d


def study():
    results = []
    for mix in (False, True):
        d = starter()
        true = deepcopy(d)
        if mix:
            examples = list(read("distribution_schema_examples")["examples"].values())[
                1:
            ]
            for j, p in enumerate(true["projects"]):
                for m in p["activities"][0]["modes"]:
                    m["duration_dist"] = examples[j % len(examples)]
        b = Model(true)
        for label in ["mean", "independent", "full", "fatigue"] + (
            ["mpert"] if mix else []
        ):
            training = Model(d) if label == "mpert" else b
            timings = []
            for seed in [42027, 42028]:
                t = time.monotonic()
                r = solve(
                    training,
                    dict(seed=seed, fatigue_bonus_enabled=label == "fatigue"),
                    variant=label,
                )
                timings.append(time.monotonic() - t)
                if seed == 42027:
                    plan = r
            if not mix:
                errors, _ = check_schedule(Data("data"), plan)
                assert not errors, errors
            xs = {x["activity_id"]: x for x in plan["assignments"]}
            t = time.monotonic()
            ev = evaluate(
                b,
                xs,
                Samples(b, 2000, 99101),
                d["penalty_profile"],
                fatigue=label == "fatigue",
            )
            row = dict(
                mix=mix,
                variant=label,
                mean_time=sum(timings) / 2,
                eval_sec=time.monotonic() - t,
                tasks=len(xs),
                **ev,
            )
            print(
                mix,
                label,
                len(xs),
                row["mean_time"],
                ev["robustness"],
                ev["net_utility"],
                flush=True,
            )
            results.append(row)
            json.dump(results, open("study.json", "w"), indent=2)
    print("peak MiB", resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)


if __name__ == "__main__":
    study()
