#!/usr/bin/env python3
"""Generate the public starter instance T1-STARTER-4C4D60A (Project CHRONOS, NSH 2027).

Usage:  python3 generate_dataset.py [output_dir]

The instance is written out from the fixed tables below, so every run gives the same
files, byte for byte. Standard library only.
"""
import csv
import json
import os
import sys

SCENARIO_ID = "T1-STARTER-4C4D60A"
DAY = 1440
DAYS = 4
HORIZON = DAY * DAYS
LAMBDA = 4.0
DISTRIBUTION_SCHEMA = "generalized_icdf_v1"
SUPPORTED_DISTRIBUTIONS = [
    "mpert",
    "triangular",
    "lognormal",
    "weibull",
    "gamma",
    "trunc_normal",
    "empirical",
    "mixture",
]


def dist_mpert(a, m, b, lam=LAMBDA):
    """Build a generalized_icdf_v1 Modified-PERT distribution object."""
    return {"type": "mpert", "params": {"a": a, "m": m, "b": b, "lambda": lam}}

# --------------------------------------------------------------------------- crew
CREW_HEADER = ["crew_id", "name", "skills", "shift_start_min", "shift_end_min",
               "max_work_min_day", "total_allowable_min", "eta_up", "eta_down",
               "fatigue_max", "sleep_start_min", "sleep_dur_min"]
CREW = [
    ["C01", "Cmdr_A", "ENG|ROBOTICS|MED", 420, 1140, 375, 1500, 0.001, 0.0046, 0.9, 1350, 510],
    ["C02", "Sci_B", "BIO|MED|ROBOTICS", 480, 1200, 375, 1500, 0.0012, 0.0043, 0.9, 1380, 510],
    ["C03", "Eng_C", "ENG|ROBOTICS|BIO", 360, 1080, 375, 1500, 0.001, 0.0048, 0.9, 1320, 510],
    ["C04", "Med_D", "MED|BIO|ENG", 450, 1170, 375, 1500, 0.0011, 0.0045, 0.9, 1365, 510],
]

# Meal and exercise blocks that fall inside the shift (minute of day, minutes).
PROTECTED = [
    ("C01", "LUNCH", 720, 45), ("C01", "EXERCISE", 1020, 90),
    ("C02", "LUNCH", 765, 45), ("C02", "EXERCISE", 1110, 90),
    ("C03", "LUNCH", 675, 45), ("C03", "EXERCISE", 930, 90),
    ("C04", "LUNCH", 720, 45), ("C04", "EXERCISE", 1020, 90),
]

# ---------------------------------------------------------------------- resources
RESOURCES_HEADER = ["resource_id", "class", "capacity", "zone", "notes"]
RESOURCES = [
    ["GLOVEBOX_1", "UNARY", 1, "LAB_BIO", "Shared sterile life-science enclosure"],
    ["CENTRIFUGE_1", "UNARY", 1, "LAB_BIO", "Refrigerated sample centrifuge"],
    ["ROBOT_ARM_1", "UNARY", 1, "NODE_EXT", "External/internal robotic manipulation console"],
    ["AIRLOCK_1", "UNARY", 1, "AIRLOCK_1", "Crew airlock and suit servicing stand"],
    ["POWER_BUS_A", "CUMULATIVE", 18.0, "STATION", "kW nominal; drops to 11.5 kW during orbital eclipse"],
    ["DOWNLINK_KU", "CUMULATIVE", 2000, "STATION", "kbps shared by all comms and downlink tasks"],
    ["REAGENT_KITS", "CONSUMABLE", 40, "LAB_BIO", "Single-use sterile assay reagent packs"],
    ["EVA_O2_KG", "CONSUMABLE", 12, "AIRLOCK_1", "Suit oxygen reserve; no resupply in this scenario"],
]

COMPAT_HEADER = ["tag_a", "tag_b", "zone_scope", "rule", "flush_min"]
COMPAT = [
    ["HIGH_CONTAM", "STERILE_BIO", "SAME_MODULE", "FORBIDDEN", 35],
    ["HIGH_VIBRATION", "QUIET_MICROG", "STATION_WIDE", "FORBIDDEN", 10],
    ["HIGH_NOISE", "AUDIO_COMMS", "SAME_MODULE", "PENALTY_SOFT", 0],
    ["EMI_HEAVY", "MED_DIAGNOSTIC", "SAME_MODULE", "FORBIDDEN", 15],
]

SETUP_HEADER = ["resource_id", "from_tag", "to_tag", "setup_min"]
SETUP = [
    ["GLOVEBOX_1", "HIGH_CONTAM", "STERILE_BIO", 35],
    ["GLOVEBOX_1", "STERILE_BIO", "HIGH_CONTAM", 35],
    ["GLOVEBOX_1", "HIGH_CONTAM", "HIGH_CONTAM", 10],
    ["CENTRIFUGE_1", "*", "*", 10],
    ["ROBOT_ARM_1", "EMI_HEAVY", "EMI_HEAVY", 15],
    ["AIRLOCK_1", "*", "*", 20],
]

# ------------------------------------------------------------------------ windows
ECLIPSE_FIRST, ECLIPSE_LEN, ORBIT = 14, 35, 92
ECLIPSES = [[s, s + ECLIPSE_LEN] for s in range(ECLIPSE_FIRST, HORIZON, ORBIT)
            if s + ECLIPSE_LEN <= HORIZON]


def sunlight():
    out, t = [], 0
    for s, e in ECLIPSES:
        out.append([t, s])
        t = e
    out.append([t, HORIZON])
    return [iv for iv in out if iv[1] > iv[0]]


def daily(blocks, skip=()):
    return [[d * DAY + s, d * DAY + e] for d in range(DAYS) for s, e in blocks
            if (d + 1, s) not in skip]


# Ku-band passes. The Day-3 afternoon pass is lost to a ground-station blackout.
COMMS = daily([(480, 630), (810, 930), (1030, 1130)], skip={(3, 810)})
QUIET = daily([(500, 660), (770, 910)])

# --------------------------------------------------------------------- activities
# One latent factor per activity at most; None means independent (rho = 0).
LAB, SUIT, FAT, COMM = "LAB_CONTAM", "EVA_SUIT_ISSUES", "CREW_FATIGUE", "COMM_DEGRADATION"


def mode(mode_id, skills, a, m, b, unary=(), power=0.0, downlink=0, kits=0, o2=0, fail=0.0):
    cumulative = {}
    if power:
        cumulative["POWER_BUS_A"] = power
    if downlink:
        cumulative["DOWNLINK_KU"] = downlink
    consumables = {}
    if kits:
        consumables["REAGENT_KITS"] = kits
    if o2:
        consumables["EVA_O2_KG"] = o2
    return {"mode_id": mode_id, "crew_count": len(skills), "skills": list(skills),
            "duration_dist": dist_mpert(a, m, b, LAMBDA),
            "unary_resources": list(unary), "cumulative": cumulative,
            "consumables": consumables, "failure_prob": fail}


def act(activity_id, zone, modes, tags=(), factor=None, rho=0.0, kappa=1.0,
        window=None, preemptible=False, same_shift=True, earliest=None, latest=None):
    d = {"activity_id": activity_id, "zone": zone, "preemptible": preemptible,
         "same_shift": same_shift, "load_kappa": kappa, "tags": list(tags),
         "latent_factor": factor, "rho": rho, "modes": modes}
    if preemptible:
        d["resume_overhead_min"] = 10
    if window:
        d["window_id"] = window
    if earliest is not None:
        d["earliest_start_min"] = earliest
    if latest is not None:
        d["latest_end_min"] = latest
    return d


def link(src, tgt, kind="FS", lag=(0, 0, 0), max_lag=None, same_day=False, perishable=False):
    return {"src": src, "tgt": tgt, "type": kind,
            "min_lag_dist": dist_mpert(lag[0], lag[1], lag[2], LAMBDA),
            "same_day": same_day, "perishable": perishable, "max_lag": max_lag}


def project(project_id, name, mandatory, weight, omission, release, due, activities, links):
    return {"project_id": project_id, "name": name, "mandatory": mandatory,
            "priority_weight": weight, "omission_penalty": omission,
            "release_min": release, "due_min": due,
            "activities": activities, "temporal_constraints": links}


GB, CF, RA, AL = ["GLOVEBOX_1"], ["CENTRIFUGE_1"], ["ROBOT_ARM_1"], ["AIRLOCK_1"]


def build_projects():
    p = []
    p.append(project("P-BIO-01", "Microgravity Cellular Assay", True, 175, 500, 360, 5520, [
        act("BIO-01-EXT", "LAB_BIO", [
            mode("STD", ["BIO"], 30, 45, 75, GB, 1.5, kits=2)], ["STERILE_BIO"], LAB, 0.4),
        act("BIO-01-PREP", "LAB_BIO", [
            mode("STD", ["BIO"], 75, 100, 155, GB, 1.6, kits=3),
            mode("EXP_2CREW", ["BIO", "MED"], 50, 70, 110, GB, 2.0, kits=3, fail=0.02)],
            ["STERILE_BIO"], LAB, 0.4),
        act("BIO-01-SEED", "LAB_BIO", [
            mode("STD", ["BIO"], 65, 90, 140, GB, 1.7, kits=2),
            mode("EXP_2CREW", ["BIO", "ENG"], 45, 65, 105, GB, 2.12, kits=2, fail=0.02)],
            ["STERILE_BIO"], LAB, 0.4),
        act("BIO-01-IMG", "LAB_BIO", [
            mode("STD", ["BIO"], 60, 80, 125, (), 2.4)], ["STERILE_BIO"], LAB, 0.3),
        act("BIO-01-SPIN", "LAB_BIO", [
            mode("STD", ["BIO"], 30, 40, 60, CF, 3.0, kits=1)], ["HIGH_VIBRATION"]),
        act("BIO-01-STOW", "LAB_BIO", [
            mode("STD", ["BIO"], 25, 35, 60, (), 0.8)]),
    ], [
        link("BIO-01-EXT", "BIO-01-PREP", max_lag=40, same_day=True, perishable=True),
        link("BIO-01-PREP", "BIO-01-SEED", max_lag=180, same_day=True, perishable=True),
        link("BIO-01-SEED", "BIO-01-IMG", lag=(720, 1080, 2160)),
        link("BIO-01-IMG", "BIO-01-SPIN", max_lag=60, same_day=True, perishable=True),
        link("BIO-01-SPIN", "BIO-01-STOW", max_lag=90, same_day=True, perishable=True),
    ]))

    p.append(project("P-BIO-02", "Antibiotic Resistance Culture", False, 120, 180, 360, 5400, [
        act("BIO-02-THAW", "LAB_BIO", [mode("STD", ["BIO"], 60, 80, 125, (), 1.2, kits=2)],
            ["STERILE_BIO"], LAB, 0.3),
        act("BIO-02-INOC", "LAB_BIO", [
            mode("STD", ["BIO"], 125, 170, 265, GB, 1.8, kits=6),
            mode("EXP_2CREW", ["BIO", "MED"], 85, 120, 190, GB, 2.2, kits=6, fail=0.02)],
            ["STERILE_BIO"], LAB, 0.4),
        act("BIO-02-READ", "LAB_BIO", [mode("STD", ["BIO"], 100, 130, 205, (), 2.0, kits=4)],
            ["STERILE_BIO"], LAB, 0.3),
        act("BIO-02-SPIN", "LAB_BIO", [mode("STD", ["BIO"], 65, 90, 140, CF, 3.0, kits=2)],
            ["HIGH_VIBRATION"]),
    ], [
        link("BIO-02-THAW", "BIO-02-INOC", max_lag=90, same_day=True, perishable=True),
        link("BIO-02-INOC", "BIO-02-READ", lag=(720, 960, 1440)),
        link("BIO-02-READ", "BIO-02-SPIN", max_lag=180, same_day=True, perishable=True),
    ]))

    p.append(project("P-MED-01", "Crew Health Monitoring", True, 160, 450, 360, 5640, [
        act("MED-01-DRAW", "LAB_BIO", [mode("STD", ["MED"], 65, 90, 145, (), 0.6, kits=4)],
            ["STERILE_BIO"], FAT, 0.2),
        act("MED-01-SPIN", "LAB_BIO", [mode("STD", ["MED"], 45, 60, 90, CF, 3.0, kits=1)],
            ["HIGH_VIBRATION"]),
        act("MED-01-ULTRA", "NOD_CORE", [
            mode("STD", ["MED", "MED"], 85, 110, 170, (), 1.4)], ["MED_DIAGNOSTIC"], FAT, 0.2),
        act("MED-01-CONF", "NOD_CORE", [
            mode("STD", ["MED"], 45, 60, 90, (), 0.4, downlink=600)], ["AUDIO_COMMS"],
            COMM, 0.3, window="COMMS_KU"),
    ], [
        link("MED-01-DRAW", "MED-01-SPIN", max_lag=30, same_day=True, perishable=True),
        link("MED-01-SPIN", "MED-01-CONF"),
        link("MED-01-ULTRA", "MED-01-CONF"),
    ]))

    p.append(project("P-MED-02", "Vision and Cognition Study", False, 85, 130, 360, 5400, [
        act("MED-02-OCT", "NOD_CORE", [mode("STD", ["MED", "MED"], 85, 110, 170, (), 1.1)],
            ["MED_DIAGNOSTIC"], FAT, 0.3),
        act("MED-02-COG", "NOD_CORE", [mode("STD", ["MED"], 100, 130, 200, (), 0.5)],
            [], FAT, 0.4, preemptible=True),
        act("MED-02-EXAM", "NOD_CORE", [mode("STD", ["MED"], 90, 125, 190, (), 0.9)],
            ["MED_DIAGNOSTIC"], FAT, 0.3),
        act("MED-02-DOWN", "NOD_CORE", [
            mode("STD", ["MED"], 45, 60, 85, (), 0.6, downlink=900),
            mode("AUTO", [], 70, 95, 145, (), 0.9, downlink=900)],
            [], COMM, 0.3, same_shift=False, window="COMMS_KU"),
    ], [
        link("MED-02-OCT", "MED-02-EXAM"),
        link("MED-02-COG", "MED-02-EXAM", "SS"),
        link("MED-02-EXAM", "MED-02-DOWN"),
    ]))

    p.append(project("P-MAT-01", "Alloy Solidification Furnace", False, 95, 150, 360, 5640, [
        act("MAT-01-LOAD", "LAB_MAT", [mode("STD", ["ENG"], 100, 130, 205, (), 1.0)], ["HIGH_CONTAM"]),
        act("MAT-01-MELT", "LAB_MAT", [
            mode("STD", ["ENG"], 85, 110, 135, (), 7.5),
            mode("AUTO", [], 110, 150, 240, (), 8.5)],
            [], None, 0.0, same_shift=False),
        act("MAT-01-UNLOAD", "LAB_MAT", [mode("STD", ["ENG"], 80, 105, 160, (), 0.8)], ["HIGH_CONTAM"]),
        act("MAT-01-SCAN", "LAB_MAT", [mode("STD", ["ENG"], 100, 130, 200, (), 3.2)], ["EMI_HEAVY"]),
    ], [
        link("MAT-01-LOAD", "MAT-01-MELT"),
        link("MAT-01-MELT", "MAT-01-UNLOAD", lag=(180, 240, 360)),
        link("MAT-01-UNLOAD", "MAT-01-SCAN"),
    ]))

    p.append(project("P-MAT-02", "Regolith Simulant Polishing", False, 75, 120, 360, 5640, [
        act("MAT-02-MOUNT", "LAB_BIO", [mode("STD", ["ENG"], 75, 100, 150, (), 0.6)]),
        act("MAT-02-POLISH", "LAB_BIO", [
            mode("STD", ["ENG"], 105, 145, 230, GB, 2.6),
            mode("EXP_2CREW", ["ENG", "ENG"], 75, 100, 160, GB, 3.4, fail=0.02)],
            ["HIGH_CONTAM"], LAB, 0.4),
        act("MAT-02-CLEAN", "LAB_BIO", [mode("STD", ["ENG"], 65, 85, 130, (), 0.9)], ["HIGH_CONTAM"]),
        act("MAT-02-IMAGE", "LAB_MAT", [mode("STD", ["ENG"], 85, 120, 185, (), 2.8)], ["EMI_HEAVY"]),
    ], [
        link("MAT-02-MOUNT", "MAT-02-POLISH"),
        link("MAT-02-POLISH", "MAT-02-CLEAN", max_lag=60, same_day=True, perishable=True),
        link("MAT-02-POLISH", "MAT-02-IMAGE"),
    ]))

    p.append(project("P-MAT-03", "Colloid Crystal Growth", False, 90, 140, 360, 5640, [
        act("MAT-03-SETUP", "LAB_MAT", [mode("STD", ["ENG"], 100, 130, 205, (), 1.0)]),
        act("MAT-03-RUN", "LAB_MAT", [mode("STD", ["ENG"], 70, 90, 125, (), 2.2)],
            ["QUIET_MICROG"], window="QUIET_MICROG_A"),
        act("MAT-03-TEAR", "LAB_MAT", [mode("STD", ["ENG"], 90, 120, 175, (), 0.7)]),
    ], [
        link("MAT-03-SETUP", "MAT-03-RUN"),
        link("MAT-03-RUN", "MAT-03-TEAR"),
    ]))

    p.append(project("P-SYS-01", "ECLSS Preventive Maintenance", True, 200, 600, 360, 5520, [
        act("SYS-01-INSPECT", "NOD_CORE", [mode("STD", ["ENG"], 85, 120, 185, (), 0.5)], [], FAT, 0.2),
        act("SYS-01-FILTER", "NOD_CORE", [
            mode("STD", ["ENG"], 120, 160, 250, (), 0.8),
            mode("EXP_2CREW", ["ENG", "ENG"], 80, 105, 165, (), 1.0)],
            ["HIGH_NOISE"], FAT, 0.2, preemptible=True),
        act("SYS-01-SCRUB", "NOD_CORE", [mode("STD", ["ENG", "ENG"], 105, 145, 230, (), 1.6)],
            ["HIGH_NOISE"], FAT, 0.3),
        act("SYS-01-WATER", "LAB_BIO", [mode("STD", ["BIO"], 75, 100, 150, (), 0.7, kits=3)],
            ["STERILE_BIO"], LAB, 0.2),
        act("SYS-01-TEST", "NOD_CORE", [mode("STD", ["ENG"], 80, 105, 165, (), 2.5)]),
    ], [
        link("SYS-01-INSPECT", "SYS-01-FILTER"),
        link("SYS-01-FILTER", "SYS-01-SCRUB"),
        link("SYS-01-SCRUB", "SYS-01-TEST"),
        link("SYS-01-WATER", "SYS-01-TEST"),
    ]))

    p.append(project("P-SYS-02", "Power Converter Swap", True, 150, 420, 360, 5640, [
        act("SYS-02-SAFE", "LAB_MAT", [mode("STD", ["ENG"], 60, 80, 120, (), 0.4)]),
        act("SYS-02-SWAP", "LAB_MAT", [mode("STD", ["ENG", "ENG"], 110, 150, 245, (), 3.5)],
            ["EMI_HEAVY"], FAT, 0.3),
        act("SYS-02-CHECK", "LAB_MAT", [mode("STD", ["ENG"], 80, 105, 170, (), 4.0)], ["EMI_HEAVY"]),
        act("SYS-02-REPORT", "NOD_CORE", [
            mode("STD", ["ENG"], 35, 45, 70, (), 0.3, downlink=500)], ["AUDIO_COMMS"],
            COMM, 0.3, window="COMMS_KU"),
    ], [
        link("SYS-02-SAFE", "SYS-02-SWAP", same_day=True),
        link("SYS-02-SWAP", "SYS-02-CHECK"),
        link("SYS-02-CHECK", "SYS-02-REPORT"),
    ]))

    p.append(project("P-EVA-01", "EVA Suit and Airlock Readiness", True, 190, 550, 360, 5640, [
        act("EVA-01-SUIT", "AIRLOCK_1", [mode("STD", ["ENG", "MED"], 105, 140, 220, AL, 1.2)],
            [], SUIT, 0.5, kappa=1.3),
        act("EVA-01-LEAK", "AIRLOCK_1", [mode("STD", ["ENG"], 80, 105, 170, AL, 1.8, o2=3)],
            [], SUIT, 0.5, kappa=1.2),
        act("EVA-01-O2", "AIRLOCK_1", [mode("STD", ["ENG"], 60, 80, 125, (), 1.0, o2=4)],
            [], SUIT, 0.4),
        act("EVA-01-TOOLS", "AIRLOCK_1", [mode("STD", ["ENG"], 65, 90, 145, (), 0.3)]),
        act("EVA-01-DRYRUN", "AIRLOCK_1", [
            mode("STD", ["ENG", "ROBOTICS"], 120, 160, 245, AL, 1.5, o2=2)],
            [], SUIT, 0.5, kappa=1.4),
    ], [
        link("EVA-01-SUIT", "EVA-01-LEAK"),
        link("EVA-01-LEAK", "EVA-01-O2"),
        link("EVA-01-TOOLS", "EVA-01-DRYRUN", "FF"),
        link("EVA-01-O2", "EVA-01-DRYRUN"),
    ]))

    p.append(project("P-ROB-01", "External Robotic Inspection", True, 140, 380, 360, 5640, [
        act("ROB-01-PLAN", "NOD_CORE", [mode("STD", ["ROBOTICS"], 60, 80, 125, (), 0.3)]),
        act("ROB-01-CHECKOUT", "NODE_EXT", [mode("STD", ["ROBOTICS"], 65, 90, 145, RA, 2.8)],
            ["EMI_HEAVY"]),
        act("ROB-01-SURVEY", "NODE_EXT", [
            mode("STD", ["ROBOTICS", "ENG"], 35, 45, 55, RA, 4.5)], ["EMI_HEAVY"],
            window="SUNLIGHT_EXT", kappa=1.2),
        act("ROB-01-STOW", "NODE_EXT", [mode("STD", ["ROBOTICS"], 40, 55, 85, RA, 2.4)], ["EMI_HEAVY"]),
        act("ROB-01-DOWN", "NOD_CORE", [
            mode("STD", ["ROBOTICS"], 40, 50, 75, (), 0.6, downlink=1200),
            mode("AUTO", [], 60, 80, 120, (), 0.9, downlink=1200)],
            [], COMM, 0.3, same_shift=False, window="COMMS_KU"),
    ], [
        link("ROB-01-PLAN", "ROB-01-CHECKOUT"),
        link("ROB-01-CHECKOUT", "ROB-01-SURVEY", max_lag=240, same_day=True),
        link("ROB-01-SURVEY", "ROB-01-STOW", max_lag=120, same_day=True),
        link("ROB-01-SURVEY", "ROB-01-DOWN"),
    ]))

    p.append(project("P-ROB-02", "Payload Rack Transfer", False, 100, 160, 360, 5640, [
        act("ROB-02-GRAPPLE", "NODE_EXT", [mode("STD", ["ROBOTICS"], 80, 105, 165, RA, 3.0)],
            ["EMI_HEAVY"]),
        act("ROB-02-MOVE", "NODE_EXT", [
            mode("STD", ["ROBOTICS", "ROBOTICS"], 90, 125, 190, RA, 4.2),
            mode("SLOW_1CREW", ["ROBOTICS"], 145, 200, 305, RA, 3.6)],
            ["EMI_HEAVY", "HIGH_VIBRATION"], kappa=1.2),
        act("ROB-02-INSTALL", "LAB_MAT", [mode("STD", ["ENG"], 120, 160, 250, (), 1.1)], ["HIGH_NOISE"]),
        act("ROB-02-VERIFY", "LAB_MAT", [mode("STD", ["ENG"], 75, 100, 150, (), 2.0)]),
    ], [
        link("ROB-02-GRAPPLE", "ROB-02-MOVE", max_lag=120, same_day=True),
        link("ROB-02-MOVE", "ROB-02-INSTALL"),
        link("ROB-02-INSTALL", "ROB-02-VERIFY"),
    ]))

    p.append(project("P-OPS-01", "Daily Ground Sync", True, 130, 350, 360, 5700, [
        act("OPS-01-SYNC%d" % d, "NOD_CORE", [
            mode("STD", ["ENG"], 35, 45, 65, (), 0.4, downlink=700)], ["AUDIO_COMMS"],
            COMM, 0.4, window="COMMS_KU", earliest=(d - 1) * DAY + 360, latest=(d - 1) * DAY + 1200)
        for d in range(1, 5)
    ], [
        link("OPS-01-SYNC1", "OPS-01-SYNC2"),
        link("OPS-01-SYNC2", "OPS-01-SYNC3"),
        link("OPS-01-SYNC3", "OPS-01-SYNC4"),
    ]))

    p.append(project("P-OPT-01", "Earth Observation and Outreach", False, 40, 50, 360, 5640, [
        act("OPT-01-CAMERA", "CUPOLA", [mode("STD", ["ENG"], 60, 80, 125, (), 0.5)]),
        act("OPT-01-PHOTO", "CUPOLA", [mode("STD", ["ROBOTICS"], 90, 125, 190, (), 0.5)]),
        act("OPT-01-TALK", "NOD_CORE", [
            mode("STD", ["ENG", "MED"], 45, 60, 85, (), 0.4, downlink=1500)], ["AUDIO_COMMS"],
            COMM, 0.3, window="COMMS_KU"),
        act("OPT-01-SORT", "NOD_CORE", [mode("STD", ["ENG"], 85, 115, 170, (), 0.4)], [],
            preemptible=True),
    ], [
        link("OPT-01-CAMERA", "OPT-01-PHOTO"),
        link("OPT-01-PHOTO", "OPT-01-SORT"),
    ]))
    return p


# ------------------------------------------------------------------------- events
def build_events():
    opp = project("P-OPP-01", "Solar Flare Particle Capture", False, 110, 0, 2760, 5040, [
        act("OPP-01-CONFIG", "CUPOLA", [mode("STD", ["ENG"], 25, 35, 55, (), 0.6)]),
        act("OPP-01-CAPTURE", "CUPOLA", [mode("STD", ["ROBOTICS"], 50, 65, 100, (), 1.4)]),
        act("OPP-01-DOWN", "NOD_CORE", [
            mode("STD", ["ROBOTICS"], 30, 40, 60, (), 0.5, downlink=900)], [],
            COMM, 0.3, window="COMMS_KU"),
    ], [
        link("OPP-01-CONFIG", "OPP-01-CAPTURE", max_lag=120, same_day=True),
        link("OPP-01-CAPTURE", "OPP-01-DOWN"),
    ])
    return [
        {"event_id": "E1", "time_min": 625, "event_type": "ACTIVITY_OVERRUN",
         "payload": {"activity_id": "BIO-01-PREP", "actual_end": 670, "overrun_min": 45}},
        {"event_id": "E2", "time_min": 1800, "event_type": "RESOURCE_OUTAGE",
         "payload": {"resource_id": "GLOVEBOX_1", "start": 1800, "end": 2010}},
        {"event_id": "E3", "time_min": 2760, "event_type": "OPPORTUNISTIC_SCI",
         "payload": {"project_def": opp, "expiry": 5040}},
        {"event_id": "E4", "time_min": 2880, "event_type": "CREW_UNAVAILABLE",
         "payload": {"crew_id": "C02", "start": 2880, "end": 4320, "reason": "ILLNESS_STAND_DOWN"}},
        {"event_id": "E5", "time_min": 4320, "event_type": "POWER_DERATING",
         "payload": {"resource_id": "POWER_BUS_A",
                     "profile": [{"start": 4680, "end": 5040, "capacity": 9.0}]}},
    ]


PENALTY_PROFILE = {
    "profile_id": "EXAMPLE_BALANCED",
    "objective_weights": {"robustness": 0.35, "utility": 0.25, "wellness_bonus": 0.05,
                          "cvar_penalty": 0.20, "churn_penalty": 0.15},
    "point_penalties": {"mandatory_omission_multiplier": 3.0, "optional_omission_multiplier": 1.0,
                        "churn_decay_tau_min": 720, "lambda_shift": 1.0, "lambda_crew_reassign": 0.8,
                        "lambda_mode_flip": 0.4, "lambda_drop": 1.5},
    "distribution_override": None,
    "supported_distributions": SUPPORTED_DISTRIBUTIONS,
    "fatigue_bonus_enabled": False,
}


# ------------------------------------------------------------------------ writing
def write_csv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)


def write_json(path, obj):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, indent=2)
        f.write("\n")


def generate(out):
    os.makedirs(out, exist_ok=True)
    at = lambda name: os.path.join(out, name)
    write_csv(at("crew.csv"), CREW_HEADER, CREW)
    write_csv(at("resources.csv"), RESOURCES_HEADER, RESOURCES)
    write_csv(at("compatibility.csv"), COMPAT_HEADER, COMPAT)
    write_csv(at("setup_matrix.csv"), SETUP_HEADER, SETUP)
    write_json(at("windows.json"), {
        "scenario_id": SCENARIO_ID, "horizon_min": HORIZON,
        "windows": [
            {"window_id": "COMMS_KU", "type": "COMMS", "intervals": COMMS},
            {"window_id": "QUIET_MICROG_A", "type": "QUIET_MICROG", "intervals": QUIET},
            {"window_id": "SUNLIGHT_EXT", "type": "SUNLIGHT", "intervals": sunlight()},
        ],
        "capacity_profiles": [
            {"resource_id": "POWER_BUS_A", "reason": "ORBITAL_ECLIPSE", "capacity": 11.5,
             "intervals": ECLIPSES}],
        "protected_blocks": [
            {"crew_id": c, "block": b, "start_min_of_day": s, "dur_min": d, "zone": "NOD_CORE",
             "tags": ["HIGH_VIBRATION"] if b == "EXERCISE" else []}
            for c, b, s, d in PROTECTED],
    })
    write_json(at("projects.json"), {
        "scenario_id": SCENARIO_ID, "horizon_min": HORIZON,
        "distribution_schema": DISTRIBUTION_SCHEMA,
        "supported_distributions": SUPPORTED_DISTRIBUTIONS,
        "projects": build_projects()})
    write_json(at("events_stream.json"), {"scenario_id": SCENARIO_ID, "events": build_events()})
    write_json(at("penalty_profile_example.json"), PENALTY_PROFILE)


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.abspath(__file__))
    generate(target)
    print("Wrote %s to %s" % (SCENARIO_ID, target))
