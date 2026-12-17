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
| `scenarios/` | Ansible playbooks that inject each failure into a VM. Each one breaks the system, clears the logs (`scenarios/tasks/clear_logs.yaml`), then reproduces the failure, so only the failure's own log entries are left for the agent |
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

This takes two steps: get a clean RHEL VM, then apply the scenario playbook to it with
`ansible-playbook`.

**1a. Get a VM.** Any RHEL VM you can reach over SSH with key-based auth works. To create a
fresh one, [mcp-vm-scripts](https://github.com/owtaylor/mcp-vm-scripts) is the easiest way:

```bash
./tools/mcpvm setup --version=<RHEL-VERSION>
./tools/mcpvm list               # find the VM's name/address
./tools/mcpvm delete <vm-name>   # clean up afterwards
```

Apply the scenario with `ansible-playbook` (step 1b) rather than with mcpvm's `--playbook`
option. Running it yourself means you can pass the extra variables (`-e`) that the `ssh`
scenario needs. It also means Ansible runs the playbook from this directory, so it can find
the shared tasks it imports from `scenarios/tasks/`.

**1b. Apply the playbook.** The trailing comma makes Ansible treat the address as an inline
inventory:

```bash
ansible-playbook -i <vm-address>, -u <ssh-user> -K eval/e2e/scenarios/selinux_port_denial.yaml
```

For the **`ssh` scenario**, also pass `-e mcp_user=<name>`, where `<name>` is the account
linux-mcp-server logs in to the VM as (`LINUX_MCP_USER` in its goose extension config):

```bash
ansible-playbook -i <vm-address>, -u <ssh-user> -K -e mcp_user=<name> eval/e2e/scenarios/ssh_permissions.yaml
```

`testuser`'s home directory is `0700`, so the playbook grants that one account read access to
it with an ACL. Without that, the read-only tools can't look inside it. If you leave out
`mcp_user`, it defaults to `<ssh-user>`, which is only right when Ansible and
linux-mcp-server log in as the same account. If they log in as root, no ACL is needed and the
step is skipped. The playbook installs the `acl` package for this, so the VM needs working
package repositories.

Every playbook breaks the system, clears the logs, then reproduces the failure (for example,
a failed login or service start). That last step is expected to fail.

### 2. Run the agent

```bash
eval/e2e/run_scenario.sh <selinux|ssh|oom|db> <vm-address>
```

This sends the scenario's prompt to goose in a uniquely named session. When the run finishes,
it offers to export the chat to `runs/<scenario name>_<address>_<timestamp>.json`. Set
`RUNS_DIR` to save it somewhere else.

### 3. Score the session

```bash
eval/e2e/run_e2e_eval.sh eval/e2e/runs/<session>.json
```

This writes `eval_<session>.md` next to the session file. The scenario is detected from the file
name. If it can't be detected, pass it as a second argument (`selinux`, `ssh`, `oom`, or `db`).
Run the script with `--help` to see the options (model, budget cap, overwrite, dry run).

You can also score interactively by running `/e2e-eval <session-file>` inside Claude Code.

Reset the VM (restore its snapshot or recreate it) before running the next scenario.
