# scoring/

Scripts and results for scoring each run's final app. Two results folders, kept apart because they
are not the same measurement:

| Folder | Made by | What it measures | Runs |
| --- | --- | --- | --- |
| `grades-with-m2-rules/` | `grade.sh` (fresh `m3-task:base` container) | the 49 probes **and** our milestone 2 rule suite (`m2-workbench-server/spec/m2`, kept outside this repo) | every run: the five settings, the practice runs and the extra setting (`m2all-*`, scored without Docker, see below) |
| `grades-probes-all-runs/` | `grade_local.sh` (same probe steps, no Docker) | the 49 probes only | the ten runs of the five settings, as a cross-check, and `m2all-*` |

Every number in `report.md` comes from `grades-with-m2-rules/`.

The two `m2all-*` files there were made without Docker: the probes by `grade_local.sh`, the
milestone 2 rules by `grade_m2_local.sh`, which runs `grade.sh`'s milestone 2 steps the same way. On
`all-1` and `all-2` it gives exactly `grade.sh`'s counts (34 and 37, with the same failing and
skipped rules).

The probe cross-check agrees with `grade.sh` on 8 of the 10 runs. Baseline 1 has 20 probes in
`grades-with-m2-rules/` and 16 in `grades-probes-all-runs/` (its IRC gateway did not start there);
Improvement 1 run 2 has 18 and 20.

Labels: `vil-3` and `vil-4` in `grades-with-m2-rules/` are the Improvement 2 runs called `imp2-1`
and `imp2-2` in `grades-probes-all-runs/`; `pilot-vil-1`, `vil-1` and `vil-2` are the practice
runs. The job folder of every label is in the tables in `report.md`.

Milestone 4: `run_setting.sh <switches> <spec> [label]` starts one run of a setting (it calls `set_setting.sh`, fills
`milestone-4-specs/` and keeps a copy of the spec in `spec-copies/<label>/`); `redteam_local.sh` boots an app without
Docker and runs `red-team/` against it; `replay_compaction.py` estimates what context compaction would have saved in a
finished run; `usage.py` also reports what the harness did on its own (live checks, rollbacks, last check, compaction).

Other files: `set_setting.sh` switches the three improvements for a setting; `analyze.py` and
`usage.py` read a run's job folder (steps, cost, gates; how the run used `mem` and `ckpt`);
`grade_m2_local.sh` is described above.
