# NSH 2027 starter data: T1-STARTER-4C4D60A

Public practice instance for Project CHRONOS: 4 crew, 4 days, 14 projects, 60 activities, 5 events.
The projects ask for 119.93 h of work but only 100.0 h is allowed, so some optional projects have to go.

## Quick check

    python3 validate_dataset.py
    python3 validate_dataset.py --schedule plan.json
    python3 validate_dataset.py --schedule new.json --previous old.json --now 2880

Python 3.8 or later, no extra packages. `plan.json` is your `/api/schedule/optimize` response.
The schedule check covers HC-01 to HC-12 on your planned times. It runs no Monte Carlo rollouts
and gives no score, so passing it does not tell you how robust your plan is.

## Files

| File | What's in it |
|---|---|
| `crew.csv` | Skills, shift, daily and total work caps, sleep, optional fatigue parameters |
| `resources.csv` | 4 unary, 2 cumulative and 2 consumable resources |
| `compatibility.csv` | Tag pairs that clash |
| `setup_matrix.csv` | Setup time between consecutive tasks on a unary resource |
| `windows.json` | Comms, quiet and sunlight windows, eclipse power dips, lunch and exercise blocks |
| `projects.json` | Projects, activities, modes and temporal constraints (`generalized_icdf_v1`: `mpert` worked example in T1) |
| `distribution_schema_examples.json` | Sample payloads for all 8 supported distribution families (`mpert`, `triangular`, `lognormal`, `weibull`, `gamma`, `trunc_normal`, `empirical`, `mixture`) |
| `events_stream.json` | 5 disruptions, including C02 dropping out on Day 3 |
| `penalty_profile_example.json` | Example weights (plus `distribution_override` and bonus fatigue flag). Grading uses different, hidden weights |
| `generate_dataset.py` | Rebuilds every data file exactly |
| `validate_dataset.py` | Checks the data and, if you like, your schedule |

## How to read the data

**Time**
- All times are whole minutes from mission start. Day 1 is 0 to 1440, Day 2 is 1440 to 2880, and so on.
- Shifts, sleep and protected blocks repeat every day at the same minute of the day. In this instance
  they are fixed, so you can't shift them.

**Work and crew**
- Requested hours are average duration x crew count, using each activity's first mode.
- `skills` lists one role per crew member. `["BIO", "ENG"]` needs two people, one for each skill.
- `crew_count: 0` (`AUTO` modes) needs nobody, so it can run outside shifts.
- Lunch and exercise don't count towards the daily work cap.

**Activities**
- An activity uses its project's `release_min` and `due_min`, unless it has its own `earliest_start_min`
  or `latest_end_min`.
- If it has a `window_id`, all of it must fit inside one interval of that window.
- `latent_factor` and `rho` describe correlated delays. The factor correlation matrix is not included.
- Optional `checkpoints` (sorted positive elapsed minutes, default `[]`) and `resume_overhead_min` (default `10`) govern pausing `PREEMPTIVE` tasks; when `checkpoints` is omitted/empty, pausing may occur at any integer minute.
- Optional edge `latent_factor` (default `null`) and `rho` (default `0.0`) couple stochastic lags via the same Gaussian copula.
- Optional scenario `transit_matrix` (default `0` min cross-module transit) and `resupplies` (default none) apply when provided.
- **Hard vs. soft tasks & penalties:** Tasks inherit their project's `mandatory` flag and atomic `omission_penalty`. Hard (`mandatory: true`) projects carry heavy penalties (`350`–`600` in T1, plus HC-03 failure if missed); soft (`mandatory: false`) projects carry lighter, distinct penalties (`50`–`180` in T1; `P-OPP-01` carries `0`). If `omission_penalty` is `null`/omitted, fall back to `mandatory_omission_multiplier * priority_weight` or `optional_omission_multiplier * priority_weight` (because every T1 starter project sets its own penalty, those runtime multipliers have no effect on T1).
- **`distribution_override` precedence:** A non-`null` `distribution_override` on the request payload overrides `penalty_profile.distribution_override`; when the request omits it or sends `null`, fall back to `penalty_profile.distribution_override`.

**Distributions (`generalized_icdf_v1`)**
- Every duration and lag is stored as `duration_dist` / `min_lag_dist`: `{"type": "<family>", "params": {...}, "bounds": [low, high]}` (`bounds` optional).
- `T1-STARTER-4C4D60A` uses `mpert` as the worked example. Hidden Tiers T2–T4 mix all 8 families (`mpert`, `triangular`, `lognormal`, `weibull`, `gamma`, `trunc_normal`, `empirical`, `mixture`). Test your sampler against `distribution_schema_examples.json`.

**Resources**
- Setup rows match on activity tags, and `*` matches anything. The most specific row wins (tie-break by longest `setup_min`). No match means 0. Setup applies between consecutive tasks on a unary resource; overlap is forbidden for all pairs.
- For `FORBIDDEN` compatibility pairs (`SAME_MODULE` or `STATION_WIDE`), overlap is forbidden in both directions, and `tag_b` must wait `flush_min` after `tag_a` ends. The reverse order (`tag_b` before `tag_a`) only prohibits overlap.
- Exercise blocks carry `HIGH_VIBRATION`, so they block `QUIET_MICROG` work anywhere on the station (`STATION_WIDE`).
- Capacity profiles replace the normal capacity while they are active.
- With `--previous` and `--now`, completed tasks (`planned_end_min <= now`) and unaffected active tasks are strictly locked under HC-10. Authorized `PREEMPTIVE` handovers/pauses (e.g., `CREW_UNAVAILABLE`, `RESOURCE_OUTAGE`, `POWER_DERATING`, `WINDOW_SHIFT`) are allowed via optional `segments` (prefix crew locked) using `--events` (defaults to `events_stream.json`; pass `--events none` to disable).

**Events**
- `time_min` is when your system hears about the event.
- `ACTIVITY_OVERRUN`: optional `ref_start_min` / `ref_end_min` (defaults to `actual_end - overrun_min`). Use `actual_end` on a reference match; otherwise add `overrun_min` to your planned end (never double-add).
- `CREW_UNAVAILABLE`: `PREEMPTIVE` active tasks pause causally (advance notice: latest checkpoint in `[elapsed_now, start - s]`; unannounced interruption: discard unsaved progress past `c_last <= elapsed_now`, clock never rewinds) and hand over remaining work (`+resume_overhead_min`) to qualified remaining crew. `NON_PREEMPTIVE` active tasks cannot be paused mid-task and trigger an HC-04/HC-12 fault requiring re-dispatch from scratch (planned day-boundary stand-downs like `E4` at `2880` span no active task).
- `RESOURCE_OUTAGE`: `PREEMPTIVE` active tasks pause causally and resume at `t >= max(now, end)`; `NON_PREEMPTIVE` active tasks log an HC-05 fault and must be re-dispatched after `end`.
- `POWER_DERATING`: stacks monotonically via pointwise `min` with existing baseline `capacity_profiles` (eclipse dips) and earlier deratings.

Questions: https://discord.gg/U7rkCaYZA6
