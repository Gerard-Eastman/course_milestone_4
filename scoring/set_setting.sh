#!/bin/bash
# set_setting.sh baseline|final|improved|no-compress|no-memory|gate2|lean|lean2|m3-final|imp1|imp2|imp3|imp4
# Sets the switches in the Luna yaml for one experiment setting, then prints them.
#   baseline  every switch off (Baseline and "Milestone 2 only": the spec folder decides which)
#   final     the final setup (the committed yaml, "All improvements"): milestone 3's three improvements with their
#             milestone 4 fixes (memory_auto; gate_persist, check_every_minutes, security_checks; rollback_retry).
#             Improvement 4 (compress_context) is off: with the spec, runs without it were as good or better and
#             more consistent (206, 206 of 218 rules against 171, 214 with it; see the report).
#   improved  everything on, improvement 4 (compress_context) included
#   m3-final  the milestone 3 final setup as submitted (gate + memory + checkpoints, none of the milestone 4 changes)
#   imp1|imp2|imp3  one milestone 3 improvement alone (memory | gate | checkpoints), as in milestone 3
#   imp4      context compaction alone
#   no-compress  the same switches as final (the name the ablation runs used)
#   no-memory    the final setup without improvement 1 (to measure what the memory adds; the memory's milestone 4
#                version is fed by the harness checks, so it cannot run without the gate)
#   gate2        the milestone 4 gate and checkpoints alone (improvements 2 and 3; no memory, no compaction)
#   lean         final without the periodic harness checks and the ledger updates they drive (both pulled the agent
#                away from the spec's work order)
#   lean2        lean without the ledger: nothing updates it there, so it only repeats "0/76 done" and uses budget
# The spec is separate: link tasks/slack-clone-course/spec to the folder the run should get.
set -euo pipefail
Y="$(cd "$(dirname "$0")/.." && pwd)/tasks/slack-clone-course/course-staff-files/final_task/agent_llm_config/mswea-openai-gpt-5.6-luna-no-reasoning.yaml"
#                 verify      memory   ckpt     mem_auto persist  security every rollback compress
case "${1:-}" in
  baseline)    V='"off"';     M=false; C=false; A=false; P=false; S=false; E=0; R=false; X=false ;;
  imp1)        V='"off"';     M=true;  C=false; A=false; P=false; S=false; E=0; R=false; X=false ;;
  imp2)        V='"enforce"'; M=false; C=false; A=false; P=false; S=false; E=0; R=false; X=false ;;
  imp3)        V='"off"';     M=false; C=true;  A=false; P=false; S=false; E=0; R=false; X=false ;;
  imp4)        V='"off"';     M=false; C=false; A=false; P=false; S=false; E=0; R=false; X=true  ;;
  m3-final)    V='"enforce"'; M=true;  C=true;  A=false; P=false; S=false; E=0; R=false; X=false ;;
  final|no-compress) V='"enforce"'; M=true;  C=true;  A=true;  P=true;  S=true;  E=6; R=true;  X=false ;;
  lean)        V='"enforce"'; M=true;  C=true;  A=false; P=true;  S=true;  E=0; R=true;  X=false ;;
  lean2)       V='"enforce"'; M=false; C=true;  A=false; P=true;  S=true;  E=0; R=true;  X=false ;;
  no-memory)   V='"enforce"'; M=false; C=true;  A=false; P=true;  S=true;  E=6; R=true;  X=true  ;;
  gate2)       V='"enforce"'; M=false; C=true;  A=false; P=true;  S=true;  E=6; R=true;  X=false ;;
  improved)    V='"enforce"'; M=true;  C=true;  A=true;  P=true;  S=true;  E=6; R=true;  X=true  ;;
  *) echo "usage: $0 baseline|final|improved|no-compress|no-memory|gate2|lean|lean2|m3-final|imp1|imp2|imp3|imp4" >&2; exit 1 ;;
esac
sed -i.bak -E "s/^  verify_mode: .*/  verify_mode: $V/; s/^  enable_memory: .*/  enable_memory: $M/; s/^  enable_checkpoints: .*/  enable_checkpoints: $C/; s/^  memory_auto: .*/  memory_auto: $A/; s/^  gate_persist: .*/  gate_persist: $P/; s/^  security_checks: .*/  security_checks: $S/; s/^  check_every_minutes: .*/  check_every_minutes: $E/; s/^  rollback_retry: .*/  rollback_retry: $R/; s/^  compress_context: .*/  compress_context: $X/" "$Y" && rm -f "$Y.bak"
grep -E "^  (verify_mode|enable_memory|memory_auto|enable_checkpoints|gate_persist|security_checks|check_every_minutes|rollback_retry|compress_context):" "$Y"
# Keep the AWS Bedrock config in step: runs on Bedrock (PLATFORM=bedrock scoring/run_setting.sh ...) read
# mswea-bedrock-gpt-5.6-luna-no-reasoning.yaml. The course's OpenAI and Bedrock configs for GPT 5.6 Luna hold the same
# data (same prompts, model settings and prices; only their comments differ), so the Bedrock file is written as a copy
# of the OpenAI file. It must be the whole file: the template that shows the harness's <memory>, <checkpoint> and
# <harness> blocks to the agent (observation_template) is in the model section.
B="$(dirname "$Y")/mswea-bedrock-gpt-5.6-luna-no-reasoning.yaml"
{ echo "# AWS Bedrock variant of mswea-openai-gpt-5.6-luna-no-reasoning.yaml: the same content, written by scoring/set_setting.sh."
  echo "# (The model itself is chosen by run_end_to_end.sh --platform bedrock from BEDROCK_ARN_GPT_5_6_LUNA; nothing here names it.)"
  cat "$Y"; } > "$B.tmp" && mv "$B.tmp" "$B"
