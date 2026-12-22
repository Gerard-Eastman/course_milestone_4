#!/bin/bash
# run_setting.sh <switches> <spec> [label]     one agent run of one experiment setting
#   switches  baseline | final | improved | no-compress | no-memory | gate2 | lean | lean2 | m3-final | imp1 | imp2 | imp3 | imp4     (see scoring/set_setting.sh)
#   spec      empty | gle2107 | gz2430 | gz2430-m4 | gz2430-m4-sec | gz2430-m4-sec2 | gz2430-m4-sec3 | gz2430-m4s | gz2430-m4s2 | gz2430-m4s3     (a folder of m2-specs/, or an empty /spec)
#   label     name for spec-copies/<label>/ (default: <switches>_<spec>_<time>)
# The five milestone 4 settings:
#   Baseline                    run_setting.sh baseline empty
#   Baseline + improvements     run_setting.sh improved empty          (as run on Dec 21: with the first compaction on)
#   Milestone 2 only            run_setting.sh baseline gz2430
#   Milestone 2 + improvements  run_setting.sh improved gz2430         (as run on Dec 21: with the first compaction on)
#   All improvements (final)    run_setting.sh final gz2430-m4-sec3    (the committed state of the repo)
# It sets the yaml switches, fills milestone-4-specs/ with the spec, keeps a copy of what the agent gets in
# spec-copies/<label>/, and starts ./run_student_openai.sh 4. The run reads the yaml and the spec when it starts,
# so wait until a run's agent is working (about 5 minutes) before starting a run of a DIFFERENT setting; runs of
# the same setting can be started together.
# Platform: OpenAI by default. When the OpenAI credits are used up, the same runs go through AWS Bedrock with
#   PLATFORM=bedrock scoring/run_setting.sh <switches> <spec> [label]
# (needs AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_REGION and BEDROCK_ARN_GPT_5_6_LUNA in dev.env).
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
PLATFORM=${PLATFORM:-openai}
case "$PLATFORM" in openai|bedrock) ;; *) echo "PLATFORM must be openai or bedrock" >&2; exit 1 ;; esac
if [ "$PLATFORM" = bedrock ]; then
  for v in AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY BEDROCK_ARN_GPT_5_6_LUNA; do
    if ! grep -E "^$v=" "$REPO/dev.env" | grep -vq "<"; then echo "dev.env: $v is missing or still the template placeholder" >&2; exit 1; fi
    if grep -Eq "^$v=[\"']?[\"']?\$" "$REPO/dev.env"; then echo "dev.env: $v is empty" >&2; exit 1; fi
  done
fi
SW=${1:?usage: run_setting.sh <switches> <spec> [label]}; SPEC=${2:?spec: empty or a folder of m2-specs/}
LABEL=${3:-${SW}_${SPEC}_$(date +%m%d-%H%M%S)}
M4="$REPO/tasks/slack-clone-course/course-staff-files/final_task/environment/milestone-specs/milestone-4-specs"
[ "$SPEC" = empty ] || [ -f "$REPO/m2-specs/$SPEC/README.md" ] || { echo "no spec folder m2-specs/$SPEC" >&2; exit 1; }
bash "$REPO/scoring/set_setting.sh" "$SW"
find "$M4" -mindepth 1 ! -name .gitkeep -delete
[ "$SPEC" = empty ] || cp -R "$REPO/m2-specs/$SPEC/." "$M4/"
mkdir -p "$REPO/spec-copies/$LABEL"
cp -R "$M4/." "$REPO/spec-copies/$LABEL/"
printf 'switches: %s\nspec: %s\nplatform: %s\nstarted: %s\n' "$SW" "$SPEC" "$PLATFORM" "$(date '+%Y-%m-%d %H:%M:%S')" > "$REPO/spec-copies/$LABEL/RUN.txt"
cd "$REPO/tasks/slack-clone-course/student-files"
ln -sfn ../course-staff-files/final_task/environment/milestone-specs/milestone-4-specs spec
echo "== run '$LABEL': switches=$SW spec=$SPEC platform=$PLATFORM =="
out=$("./run_student_${PLATFORM}.sh" 4 2>&1 | tee /dev/stderr) || true
job=$(grep -oE "jobs/[0-9_-]+" <<<"$out" | tail -1 || true)
cost=$(grep -o 'COST: total=.*' <<<"$out" | tail -1 || true)
printf 'job: %s\n%s\n' "${job:-unknown}" "$cost" >> "$REPO/spec-copies/$LABEL/RUN.txt"
echo "== run '$LABEL' finished: ${job:-job folder unknown} =="
