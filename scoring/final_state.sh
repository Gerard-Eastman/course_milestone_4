#!/bin/bash
# final_state.sh: put the repo back into the final setup ("All improvements") that staff replay.
# Runs of other settings (scoring/run_setting.sh baseline ...) leave the yaml switches off and milestone-4-specs/
# empty. Run this once before committing: it sets the final switches (scoring/set_setting.sh final: submit gate and
# checkpoints on; ledger, periodic checks and context compaction off) in the OpenAI and the Bedrock config and fills
# milestone-4-specs/ with the final spec (m2-specs/gz2430-m4-sec3: gz2430-m4 plus the access rules S1-S4 and clearer check messages).
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
FINAL_SPEC=gz2430-m4-sec3
M4="$REPO/tasks/slack-clone-course/course-staff-files/final_task/environment/milestone-specs/milestone-4-specs"
bash "$REPO/scoring/set_setting.sh" final
find "$M4" -mindepth 1 ! -name .gitkeep -delete
cp -R "$REPO/m2-specs/$FINAL_SPEC/." "$M4/"
echo "milestone-4-specs/ = m2-specs/$FINAL_SPEC ($(find "$M4" -type f ! -name .gitkeep | wc -l | tr -d ' ') files)"
if diff -rq "$REPO/m2-specs/$FINAL_SPEC" "$M4" -x .gitkeep >/dev/null; then echo "final state: OK"; else echo "final state: spec folder differs" >&2; exit 1; fi
