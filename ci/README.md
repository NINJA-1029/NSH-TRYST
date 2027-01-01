# Offline regression checks

Build with `docker build -t chronos-check .` then run `bash ci/offline.sh` for the pull request smoke test. For the weekly check run `GITHUB_SHA=$(git rev-parse HEAD) bash ci/offline.sh quality`. The container runs without networking, with four CPUs and 8 GiB. The workflow archives smoke.json and the weekly quality.json.

Each fixture uses three solver seeds and 512 independent reporting trials per seed. The mixed case replaces first-activity distributions in the starter. The 500-activity case extends the 120-activity roster with 95 optional four-task chains competing for the same resources. The supplied validator receives the scenario's actual distribution families, crew and calendar. Any nominal violation fails immediately. The unit suite independently enumerates small feasible and infeasible two-task calendars.

Quality checks flag severe regressions. Fail if the one-sided 95% Student t upper bound on mean robustness across solver seeds falls below 0.30 on mixed or 0.10 on synthetic missions. These conservative floors allow variation in search time. They are smoke thresholds, not performance targets. Three seeds give limited power to detect small regressions.
