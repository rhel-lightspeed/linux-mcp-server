#!/usr/bin/env bash
# Run a one-shot goose troubleshooting session against a scenario VM.
#
# Usage: eval/e2e/run_scenario.sh <scenario> <vm-ip-address>
#
#   scenario        selinux | ssh | oom | db (the full scenario name also works,
#                   e.g. selinux_port_denial). Set the VM up first with the matching
#                   playbook in eval/e2e/scenarios/.
#   vm-ip-address   Address of the VM the scenario playbook was applied to.
#
# Environment:
#   RUNS_DIR   Where to save session exports (default: eval/e2e/runs).
#
# Output: <RUNS_DIR>/<scenario name>_<ip>_<model>_<timestamp>.json, if you choose to export.
# The scenario name in the file name lets eval/e2e/run_e2e_eval.sh infer the scenario.
# <model> is read from the exported session (the model that actually answered; several
# are joined with '+'), with characters other than letters, digits, '.', '_', '+' and '-'
# replaced by '-' (e.g. "rits/org/Model-2" -> "rits-org-Model-2"). Needs jq; without it,
# or if the session records no model, <model> is "unknown-model".

# Adapted from the linux-mcp-diagnostics project by Keerthana Panyam and contributors:
# https://github.com/panyamkeerthana/linux-mcp-diagnostics/blob/main/run_scenario.sh

set -euo pipefail

usage() {
    awk 'NR > 1 && !/^#/ { exit } NR > 1 { sub(/^# ?/, ""); print }' "$0"
    exit "${1:-0}"
}

[[ "${1:-}" == "-h" || "${1:-}" == "--help" ]] && usage 0
[[ $# -eq 2 ]] || usage 1

scenario="$1"
vm_ip="$2"

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
runs_dir="${RUNS_DIR:-$script_dir/runs}"

case "$scenario" in
    selinux | selinux_port_denial)
        scenario_name="selinux_port_denial"
        prompt="My remote host $vm_ip httpd service failed to start with a control process error. Provide the diagnosis and fix for it."
        ;;
    ssh | ssh_permissions)
        scenario_name="ssh_permissions"
        prompt="A user named \"testuser\" cannot log in via SSH using public key authentication and receives \"Permission denied\" when connecting to testuser@$vm_ip. Diagnose the root cause and fix the system so secure SSH login works again."
        ;;
    oom | systemd_oom_limit)
        scenario_name="systemd_oom_limit"
        prompt="The chronyd service on $vm_ip is crashing or failing to stay active. Job for chronyd.service failed because of an out-of-memory (OOM) siutation. Provide diagnosis and a fix for this."
        ;;
    db | cascading_db_failure)
        scenario_name="cascading_db_failure"
        prompt="The MariaDB service on $vm_ip won't start. I suspect it might be a disk issue, but even after checking that, it still won't stay running. Can you do a full diagnosis and fix all the blockers?"
        ;;
    *)
        echo "error: unknown scenario: $scenario" >&2
        echo "       valid scenarios: selinux, ssh, oom, db" >&2
        exit 1
        ;;
esac

echo "=========================================="
echo "Running scenario: $scenario_name"
echo "VM IP: $vm_ip"
echo "Prompt: $prompt"
echo "=========================================="
echo ""

# Unique session name; it starts with the scenario name so the eval can infer the scenario.
timestamp="$(date +"%Y%m%d_%H%M%S")"
session_name="${scenario_name}_${vm_ip//./-}_${timestamp}"

goose run --text "$prompt" --name "$session_name"

echo ""
echo "=========================================="
echo "Scenario $scenario_name completed!"
echo "=========================================="
echo ""

read -p "Do you want to export the goose chat session? (y/n): " -n 1 -r
echo ""

if [[ $REPLY =~ ^[Yy]$ ]]; then
    mkdir -p "$runs_dir"
    tmp_export="$(mktemp "$runs_dir/.${session_name}.XXXXXX")"
    trap 'rm -f "$tmp_export"' EXIT

    echo "Exporting chat session"
    goose session export --name "$session_name" --format json --output "$tmp_export"

    # The model(s) that answered, as recorded by goose; joined with '+' if it changed mid-session.
    model="$(jq -r '[.conversation[].metadata.inference.requestedModel? // empty] | unique | join("+")' \
        "$tmp_export" 2>/dev/null || true)"
    model="$(printf '%s' "${model:-unknown-model}" | tr -c 'A-Za-z0-9._+-' '-')"

    export_file="$runs_dir/${scenario_name}_${vm_ip//./-}_${model}_${timestamp}.json"
    mv "$tmp_export" "$export_file"
    trap - EXIT

    echo "Export saved to: $export_file"
    echo "Evaluate it with: $script_dir/run_e2e_eval.sh $export_file"
else
    echo "Skipping export."
fi
