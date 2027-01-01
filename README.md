# CHRONOS

An offline scheduling prototype for the NSH 2027 crew autonomy challenge. A Python service and a dependency-free browser dashboard share one mission. All minutes are measured from the mission epoch.

## Run

From the directory containing the Dockerfile, use Docker with BuildKit.

```sh
docker build -t chronos .
docker run --rm --cpus 4 --memory 8g -p 127.0.0.1:8000:8000 chronos
```

Open the root of the service in your browser on port 8000. The first visit initializes and optimizes the starter mission. The process inside the container listens on all interfaces on port 8000. Building needs access to the Python base image and PyPI. Runtime requires no network services. On a build host with an HTTPS inspection proxy, pass its trusted CA bundle using `--secret id=proxy_ca,src=/etc/ssl/certs/ca-certificates.crt` to Docker build. No CA is stored in the image.

For development use Python 3.12. The alternate port avoids collisions with cloud desktop services.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
OPENBLAS_NUM_THREADS=1 python main.py --port 3000
```

Use one server process. Mission state and the append-only audit trail live in memory. Restarting clears both. The app has no authentication and is intended for a trusted, isolated machine.

## Walkthrough

1. On **Timeline**, select a bar or a risk driver to see constraints, margin, predecessor chain and point trade-offs. Change days or switch to the full day to see work outside staffed shifts. Download the policy with **↓ JSON**.
2. Choose **Evaluate × 2,000** for a fresh estimate. **Compare shocks** holds the schedule fixed and runs the same seed with and without latent factors. Failure shares may overlap.
3. Open **Projects** and select a node to change its mode or duration parameters. An edit locks the selected mode and rebuilds the baseline. The graph shows the supplied edges. Use **Add science** for a new single-activity project or inject a multi-activity project via API.
4. Under **Resources**, inspect load, capacity, remaining stock, daily crew work and modeled peak fatigue. The settings control enables the fatigue penalty and duration coupling.
5. Choose **Synthetic · T2 scale** to generate a six-crew, seven-day, 120-task test case. Choose **Inject event** and accept the Day 3 illness to see a locked prefix, the repaired schedule and an expandable comparison. Inspect **Audit log** for event history. **Reset** starts a new mission.

## API

Send JSON with Content-Type application/json. A minimal session follows, using the default container port.

```sh
curl -fsS http://127.0.0.1:8000/api/health
python -c 'import json; from model import starter; print(json.dumps(starter()))' > scenario.json
curl -fsS --json @scenario.json http://127.0.0.1:8000/api/scenario/load
curl -fsS --json '{"seed":42027,"time_budget_sec":30}' http://127.0.0.1:8000/api/schedule/optimize > plan.json
curl -fsS --json '{"seed":99101,"num_samples":2000}' http://127.0.0.1:8000/api/schedule/evaluate
```

The scenario export command uses the local Python environment. In a container-only workflow, read the `scenario` object from `GET /api/demo`. The supplied starter files are unchanged in `data/`.

| Route after /api/ | Request and behavior |
| --- | --- |
| GET health | Readiness, busy flag, process high-water RSS in MiB |
| POST scenario/load | Unified scenario. Returns crew, project and activity counts |
| POST schedule/optimize | Seed, time budget, penalty profile, optional distribution override, policy preference and fatigue toggle |
| POST schedule/evaluate | num_samples, seed, include_correlated_shocks. Reports Wilson CI, CVaR, net points and risk drivers |
| POST events/inject | current_time_min and events array. Locks past work. Repeated IDs are rejected without reapplying changes |
| POST schedule/reoptimize | Current time and solve settings. Returns a complete plan, normalized churn and diff |
| POST simulate/step | delta_min, realized_durations and task_failures. Include activity_id and rework_task to create rework. Stops at the next queued event. Reoptimize when requires_replan is true |
| GET schedule/explain?activity_id=... | Binding limits and local alternatives |
| GET visualization/snapshot | Lanes, uncertainty, stock, capacity, loads, assignments and interim solutions |
| GET logs?since_id=0 | Decisions and disruptions after the given ID |

The demo endpoints also expose the synthetic generator at `/api/synthetic` and current scenario at `/api/session`. Mutating endpoints serialize through a nonblocking lock. A concurrent writer receives 503. A time budget with no incumbent yields 408. Search exhaustion yields 422 and malformed requests normally yield 400.

## How the planner works

- `model.py` builds minute calendars, task graphs, skills, capacity profiles and inventory. `distributions.py` implements the eight generalized inverse CDF families. Global and targeted overrides replace distributions before summaries are computed.
- `planner.py` uses shift-and-intersect bit operations to find whole feasible runs. Bounded depth-first insertion rolls back a project if its tasks do not fit. A risk reserve is internal to construction. Nominal spans and dispatch floors remain explicit in the returned policy.
- `solver.py` competes project selections, crew assignments and execution modes under the submitted objective. Common random numbers make changes comparable. Failure-driven repair can free a neighboring project's slot as well as regenerate a failing dependency chain. A second sample bank compares the five leaders when time permits. Online repair also tests retaining the incumbent project set to prevent avoidable churn.
- `simulation.py` samples correlated activity and lag percentiles, dispatches on a fixed resource order and evaluates scenario outcomes. `events.py` handles overrun, outage, crew loss, science, power, window shift and explicit failure. `insights.py` provides decision traces and view data.
- `main.py` and `web/` implement the REST and browser interfaces. The browser polls for improving solutions. No external fonts, scripts, model weights or inference calls are needed.

## Reproduce the results

```sh
python data/validate_dataset.py --schedule starter-plan.json
OPENBLAS_NUM_THREADS=1 python -m unittest -v
OPENBLAS_NUM_THREADS=1 python benchmark.py
python report.py
```

The tests use the supplied validator and extend its in-memory catalog with newly injected science. The benchmark regenerates `study.json`. The report script builds `CHRONOS-report.pdf`. Seeds, timings and top failure contributors are in the report and study. Timing and truncated search can vary by CPU. The exported starter plan carries a 512-trial estimate. The report evaluates that selection separately over 2,000 scenarios.

## Scope and assumptions

This is a competition prototype. The supplied validator checks nominal constraints. It does not run the official stochastic verifier. The public factor covariance is withheld, so distinct latent factors default to independent. A supplied matrix follows sorted factor names. The simulator preserves planned crew order through slips and checks aggregate overload after launch. All three policy choices use planned starts as dispatch floors. Simulated Bernoulli failures budget an immediate repeat. Explicit live failures use the supplied rework activity. Fatigue assumes idle time is recovery and uses gamma 0.2 unless specified. The editor changes node parameters and adds projects, but does not support arbitrary graph rewiring.

Bounded search can miss a feasible packing. Dense cases, simultaneous disruptions, repeated interruptions of a segmented job, and substitutions for an entirely unstaffable mode warrant additional testing. Some in-flight faults invalidate a plan even when its remaining work can be recovered. Inspect the audit log before execution. Hidden tiers and scoring profiles were unavailable.
