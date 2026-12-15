# End-to-end diagnostic evals

These evals check how well an agent using linux-mcp-server diagnoses real failures on a live
RHEL VM. Each scenario is an Ansible playbook that breaks a VM in a known, reproducible way.
You point an agent (goose) at the broken VM with a fixed prompt, export the chat session, and
then score it against the scenario's rubric.

## Origin

The scenario playbooks and `run_scenario.sh` come from the
[linux-mcp-diagnostics](https://github.com/panyamkeerthana/linux-mcp-diagnostics) project by
Keerthana Panyam and contributors. That project was built to create reproducible broken
system states for benchmarking AI-driven troubleshooting with linux-mcp-server. Each copied
file links to its upstream source in its header.

What changed here compared with upstream:

- Each scenario is a single file, `scenarios/<name>.yaml`, instead of
  `scenarios/NN_<name>/scenario.yaml`.
- `run_scenario.sh` selects scenarios by name (`selinux`, `ssh`, `oom`, `db`) instead of by number.
- Sessions are scored with the `/e2e-eval` Claude Code skill and the rubrics in
  `rubrics/fixed-toolset/`, not with rubric-kit.

## Layout

| Path | Purpose |
|---|---|
| `scenarios/` | Ansible playbooks that inject each failure into a VM |
| `rubrics/fixed-toolset/` | Scoring rubrics for the read-only `fixed` toolset |
| `run_scenario.sh` | Runs a one-shot goose session against a broken VM and exports the chat |
| `run_e2e_eval.sh` | Scores an exported session with the `/e2e-eval` skill in a headless Claude Code run |
| `runs/` | Default location for exported sessions and eval reports (git-ignored) |

## Scenarios

| Name | Playbook | Injected failure | Prompt asks about |
|---|---|---|---|
| `selinux` | `selinux_port_denial.yaml` | Apache configured to listen on port 8088, which SELinux (enforcing) blocks | httpd fails to start |
| `ssh` | `ssh_permissions.yaml` | `testuser`'s `~/.ssh` set to `0777`, which breaks public key auth | SSH key login denied for `testuser` |
| `oom` | `systemd_oom_limit.yaml` | `chronyd` limited to 1 MB of memory by systemd, so it is OOM-killed | chronyd keeps failing |
| `db` | `cascading_db_failure.yaml` | MariaDB disk filled up, plus wrong ownership on its log directory | MariaDB won't start (two blockers) |

The exact prompts are in `run_scenario.sh`. Each playbook's header also has an example prompt.

## Prerequisites

- A RHEL VM you can reach over SSH with key-based auth. VM snapshots (QEMU or similar) make it
  easy to reset between runs.
- [Ansible](https://docs.ansible.com/) on your machine (`brew install ansible`,
  `sudo dnf install ansible`, or `sudo apt install ansible`).
- [goose](https://github.com/block/goose) CLI configured with linux-mcp-server as an extension.
- [Claude Code](https://claude.com/claude-code) (`claude`) for scoring.

## Workflow

### 1. Break a VM

**Option A: mcp-vm-scripts (recommended).**
[mcp-vm-scripts](https://github.com/owtaylor/mcp-vm-scripts) creates a fresh RHEL VM, sets up
SSH access, and applies a playbook in one step:

```bash
./tools/mcpvm setup --playbook=<path to linux-mcp-server>/eval/e2e/scenarios/selinux_port_denial.yaml --version=<RHEL-VERSION>
./tools/mcpvm list               # find the VM's name/address
./tools/mcpvm delete <vm-name>   # clean up afterwards
```

**Option B: an existing VM.** Apply the playbook directly. The trailing comma makes Ansible
treat the address as an inline inventory:

```bash
ansible-playbook -i <vm-address>, -u <ssh-user> -K eval/e2e/scenarios/selinux_port_denial.yaml
```

Some playbooks end by restarting the broken service, and that step is expected to fail.

### 2. Run the agent

```bash
eval/e2e/run_scenario.sh <selinux|ssh|oom|db> <vm-address>
```

This sends the scenario's prompt to goose in a uniquely named session. When the run finishes,
it offers to export the chat to `runs/<scenario name>_<address>_<model>_<timestamp>.json`,
where `<model>` is the model recorded in the session (needs `jq`; otherwise `unknown-model`).
Set `RUNS_DIR` to save it somewhere else.

### 3. Score the session

```bash
eval/e2e/run_e2e_eval.sh eval/e2e/runs/<session>.json
```

This writes `eval_<session>.md` next to the session file. The scenario is detected from the file
name. If it can't be detected, pass it as a second argument (`selinux`, `ssh`, `oom`, or `db`).
Run the script with `--help` to see the options (model, budget cap, overwrite, dry run).

You can also score interactively by running `/e2e-eval <session-file>` inside Claude Code.

Reset the VM (restore its snapshot or recreate it) before running the next scenario.
