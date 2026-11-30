#!/usr/bin/env bash
# Run the /e2e-eval skill headlessly in a clean Claude Code session.
#
# Usage: eval/e2e/run_e2e_eval.sh <session-file> [scenario]
#
#   session-file  Path to a .json or .md chat session export.
#   scenario      Optional: selinux | ssh | oom | db. Needed when the scenario
#                 cannot be inferred from the file path or contents.
#
# Environment:
#   EVAL_MODEL         Optional model override (e.g. opus, sonnet).
#   EVAL_MAX_BUDGET    Optional spending cap in USD (e.g. 2.00).
#   OVERWRITE=1        Delete an existing report before running (otherwise the script refuses).
#   DRY_RUN=1          Print the claude command instead of running it.
#
# Auth/provider config comes from settings files (e.g. the `env` block in
# ~/.claude/settings.json), which --bare still reads. --bare never reads
# OAuth/keychain login, so use an API key or a cloud provider (Vertex/Bedrock).
#
# Output: eval_<session filename without extension>.md, in the session file's directory
# (e.g. runs/session_01.json -> runs/eval_session_01.md).

set -euo pipefail

usage() {
    awk 'NR > 1 && !/^#/ { exit } NR > 1 { sub(/^# ?/, ""); print }' "$0"
    exit "${1:-0}"
}

[[ "${1:-}" == "-h" || "${1:-}" == "--help" ]] && usage 0
[[ $# -ge 1 && $# -le 2 ]] || usage 1

session_file="$1"
scenario="${2:-}"

if [[ ! -f "$session_file" ]]; then
    echo "error: session file not found: $session_file" >&2
    exit 1
fi

session_file="$(cd "$(dirname "$session_file")" && pwd)/$(basename "$session_file")"
session_dir="$(dirname "$session_file")"
repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

# The model won't replace an existing report without asking, and nobody can answer in a
# headless run, so it would stop without writing anything. Decide here instead.
session_base="$(basename "$session_file")"
report_file="$session_dir/eval_${session_base%.*}.md"
if [[ -e "$report_file" ]]; then
    if [[ "${OVERWRITE:-}" != "1" ]]; then
        echo "error: report already exists: $report_file" >&2
        echo "       rename it, or rerun with OVERWRITE=1 to delete it first" >&2
        exit 1
    fi
    [[ "${DRY_RUN:-}" == "1" ]] || rm -- "$report_file"
fi

# Must match the skill's frontmatter `name:` (.agents/skills/e2e-eval/SKILL.md). An unknown
# /command is not an error in -p mode: the model just gets the text and improvises.
skill_name="e2e-eval"
prompt="/$skill_name $session_file"
[[ -n "$scenario" ]] && prompt+=" (scenario: $scenario)"

cmd=(
    claude
    --print
    --bare                           # no hooks, CLAUDE.md, auto-memory, plugins, skill auto-discovery
    --no-session-persistence         # don't save the session to disk
    --add-dir "$repo_root"           # --bare loads skills only from --add-dir dirs' .claude/skills/
    --add-dir "$session_dir"         # allow reading the session and writing the report
    --tools "Read,Edit"              # --bare only offers Bash/Read/Edit; others are silently dropped
    --permission-mode acceptEdits    # auto-approve writing the report
    --permission-prompts none        # deny anything else instead of waiting for input
    --append-system-prompt "This is a non-interactive run; nobody can answer questions. \
There is no Write tool: create the report file with the Edit tool (empty old_string). \
If the scenario cannot be determined, do not ask: print an error listing the available \
scenarios (selinux, ssh, oom, db) and stop without writing a report."
)
[[ -n "${EVAL_MODEL:-}" ]] && cmd+=(--model "$EVAL_MODEL")
[[ -n "${EVAL_MAX_BUDGET:-}" ]] && cmd+=(--max-budget-usd "$EVAL_MAX_BUDGET")
cmd+=("$prompt")

cd "$repo_root"
if [[ "${DRY_RUN:-}" == "1" ]]; then
    printf '%q ' "${cmd[@]}"
    echo
else
    exec "${cmd[@]}"
fi
