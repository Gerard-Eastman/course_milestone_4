# Milestone 4 replay instructions

- Name(s): Gerard Eastman IV, Genrui (Oliver) Zhang
- UNI(s): gle2107, gz2430

How staff replay your final setup ("All improvements") from an empty `/app` and run the hidden
tests. Keep every change inside the repo.

The committed state of this repo **is** the final setup: the submit gate and the checkpoints
(improvements 2 and 3, with their milestone 4 changes) are on in the agent's yaml. The ledger
(improvement 1), the periodic harness checks and context compaction (improvement 4) are off, because
in our runs they used budget or pulled the agent away from the spec's work order.
`milestone-4-specs/` holds the final spec. Nothing has to be installed or edited.

Our final "All improvements" run is `robust-1`: job folder
`tasks/slack-clone-course/jobs/2026-12-21__22-01-22/`, app in its `artifacts/app/`, the spec it got in
`spec-copies/robust-1/`. It passes 218 of 218 spec rules, 59 of 59 probes and S1-S4, and leaks 0 of 16
secrets, for $1.87. `robust-2`, `robust-3` and `robust-4` are repeat runs of the same setup with the same scores
(job folders `2026-12-21__22-01-42`, `22-02-02` and `22-19-27`; $1.86 to $2.31).
`lean2-1` to `lean2-4` have the same switches and the spec before we made its check messages clearer
(`m2-specs/gz2430-m4-sec`): 208, 218, 164 and 204 rules, 0 leaks. `lean2-2` (`2026-12-21__21-09-55`) was
the final app before `robust-1`.
`secure3-2` (`2026-12-21__20-50-39`) is a run of the earlier final setup (ledger and periodic checks on) on
another copy of the spec (`m2-specs/gz2430-m4s3`) with the same scores as `lean2-2`; `secure3-1` is the
other run of that setup (58 probes, 177 rules, 1 leak).
`scoring/results-m4/runs.csv` lists every run with its setting, job folder and scores.

- **Files changed or added:**
  - `mini-swe-agent/src/minisweagent/memory/` (Improvement 1: requirement ledger; milestone 4: the harness
    updates it from every harness check. Switched off in the final setup: `enable_memory: false`)
  - `mini-swe-agent/src/minisweagent/verify/` (Improvement 2: submit gate and probes; milestone 4: no fixed
    number of refusals, an optional harness check of the running cluster every few minutes
    (off in the final setup: `check_every_minutes: 0`), a last check when the cost or time limit ends the run, 10 access-control probes (three of them extended on the evening of Dec 21: `leave` by a stranger, the replay of a deleted message, and subscribe from outside an invite-only workspace); and, when
    every probe passes at a submit, the gate runs the final checks in `/spec` itself (`verify/speccheck.py`)
    and does not accept the submit while they fail and time and budget remain)
  - `mini-swe-agent/src/minisweagent/checkpoint/` (Improvement 3: checkpoints; milestone 4: on a drop in
    passing probes the harness restores the best checked code and the agent must record the cause and retry;
    when a run ends at the cost or time limit and its last check passes at least two probes fewer than the
    best periodic check, the harness restores the code of that check, tests it from a clean start and
    keeps the better of the two. This last rule needs the periodic checks, so it is idle in the final setup)
  - `mini-swe-agent/src/minisweagent/compress/` (Improvement 4, new: old command output is shortened in the
    conversation sent to the model, except what the agent read from `/spec`. Switched off in the final
    setup: `compress_context: false`. The report gives the runs behind that decision.)
  - `mini-swe-agent/src/minisweagent/agents/default.py` (the switches, and the three wrappers around the
    environment)
  - `tasks/slack-clone-course/course-staff-files/final_task/agent_llm_config/mswea-openai-gpt-5.6-luna-no-reasoning.yaml`
    (the switches and the prompt text that describes each improvement in the agent section; in the model
    section only the observation template changed, so that the harness's `<memory>`, `<checkpoint>` and
    `<harness>` blocks are shown to the model; the model settings are the course's).
    `mswea-bedrock-gpt-5.6-luna-no-reasoning.yaml` has the same content, because our milestone 4 runs went
    through AWS Bedrock after the OpenAI credits were used up.
  - `mini-swe-agent/src/minisweagent/models/litellm_model.py` (when litellm has no price for the model
    name, which is the case for the Bedrock inference profile, the cost is computed from the token counts
    and the prices in the yaml; before this the cost read $0.00 on Bedrock and the $3 limit never applied.
    Nothing changes on OpenAI.)
  - `tasks/slack-clone-course/course-staff-files/final_task/environment/milestone-specs/milestone-4-specs/`
    (the final spec: Genrui's milestone 2 spec with the file-access rule tightened, the access rules S1-S4,
    a pointer to the next step at the end of each stage file, and check messages that say what the check
    sent; source in `m2-specs/gz2430-m4-sec3/`)
  - `mini-swe-agent/tests/{memory,verify,checkpoint,compress}/` (unit tests), `scoring/` (run and scoring
    scripts), `red-team/`, `final_report/`, `spec-copies/`

- **Setup steps:** the standard ones from the README (Docker, `uv`, the key in `dev.env`). No extra step.
  To confirm the repo is in the final state (it prints the nine switches, `compress_context: false` among
  them, and `final state: OK`):

  ```bash
  bash scoring/final_state.sh
  ```

- **Commands:** from the repo root, starting from an empty `/app`:

  ```bash
  cd tasks/slack-clone-course/student-files
  ln -sfn ../course-staff-files/final_task/environment/milestone-specs/milestone-4-specs spec
  ./run_student_openai.sh 4
  ```

  The built app is in `tasks/slack-clone-course/jobs/<timestamp>/<trial>/artifacts/app/`.
  The improvements need nothing from the person running: the agent's harness runs the checks
  and saves the checkpoints by itself. With an AWS Bedrock key instead of an
  OpenAI key, the last line is `./run_student_bedrock.sh 4`; the setup is the same.
