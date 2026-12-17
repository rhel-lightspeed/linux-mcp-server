---
name: e2e-eval
description: Evaluate a chat session against fixed-toolset diagnostic rubrics and produce a scored markdown report
disable-model-invocation: true
argument-hint: "[session-file-path]"
---

# Fixed-Toolset Evaluation Skill

Evaluate a chat session (JSON or Markdown) against the diagnostic rubrics in
`eval/e2e/rubrics/fixed-toolset/` and produce a scored markdown report.

## Input

The user provides:
1. **Session file path** (required) — path to a `.json` or `.md` chat session export.
2. **Scenario name** (optional) — which rubric to evaluate against.

## Scenario Resolution

Determine the scenario using the first match:
1. The user explicitly names it (e.g., "selinux", "ssh permissions", "oom", "db failure").
2. The session file path contains a recognizable scenario slug
   (e.g., a parent directory like `01_selinux_port_denial` or keywords in the filename).
3. The session content itself reveals it (e.g., the user prompt mentions "httpd" and
   "SELinux", or "chronyd" and "OOM").

Map to rubric files in `eval/e2e/rubrics/fixed-toolset/`:
- `selinux` / `selinux_port_denial` / `httpd port` → `selinux_port_denial_rubric.yaml`
- `ssh` / `ssh_permissions` → `ssh_permissions_rubric.yaml`
- `oom` / `systemd_oom` / `chronyd` / `memory` → `systemd_oom_limit_rubric.yaml`
- `db` / `cascading` / `mariadb` / `disk_full` → `cascading_db_failure_rubric.yaml`

**If the scenario cannot be determined, ask the user which scenario the session is for
before proceeding.** Present the available rubrics as options.

## Parsing Chat Sessions

### JSON format (Goose session export)
- The conversation is in `.conversation[]`.
- Each message has `role` (`user` or `assistant`) and `content[]`.
- Tool calls appear as `type: "toolRequest"` with `.toolCall.value.name` and `.toolCall.value.arguments`.
- Tool responses appear as `type: "toolResponse"` with `.toolResult.value`.
- The final assistant text response (not a tool call) is the diagnosis/conclusion.
- Extract the model name from `.conversation[].metadata.inference.requestedModel` (take the first one found).
- Extract total cost from `.accumulated_cost` if present.

### Markdown format (session export)
- Sections are delimited by `---` and headed by `### User:` or `### Assistant:`.
- Tool calls appear as `#### Tool Call: \`tool_name\` (namespace: ...)` with arguments listed as bullet points.
- Tool responses appear as `#### Tool Response:` followed by the output text.
- The final `### Assistant:` block without a tool call is the diagnosis/conclusion.

### Common extraction
From either format, extract:
1. **Tool calls made** — a list of tool names invoked (strip namespace prefixes like `linuxmcpserver__`),
   noting for each whether it belongs to linux-mcp-server and whether it returned an error.
2. **Tool call count** — the number of linux-mcp-server tool invocations (see
   [Counting tool calls](#counting-tool-calls)).
3. **Final diagnosis text** — the assistant's concluding message.
4. **Model name** — if available in metadata.

## Evaluation

Read the matched rubric YAML file. Score each section:

### 1. Diagnosis (staged)
For each stage in `diagnosis.stages[]`, determine whether the session evidence satisfies it:
- Read the stage `description` carefully.
- Search the tool responses AND the final diagnosis text for evidence.
- Award the stage's `points` if evidence is found; 0 otherwise.
- Record a brief justification for each stage (what evidence was found or what was missing).

### 2. Efficiency
- Count the tool calls as described in [Counting tool calls](#counting-tool-calls).
- Match the count against `efficiency.scoring[]` tiers to determine points.
- Record which tier was matched.
- **Correctness gate:** being fast is only worth full points if the model got the answer.
  If any stage named in `efficiency.full_points_requires` was not passed in the Diagnosis
  section, cap the efficiency score at `efficiency.cap_without_root_cause` (keep the tier
  score if it is already lower). Record whether the gate applied.

#### Counting tool calls
- Count only calls to linux-mcp-server tools — the ones carrying its extension's namespace
  prefix (e.g. `linuxmcpserver__`). Calls to other tools the agent has (shell, file editors,
  other extensions) are not counted; list them separately in the report.
- Do **not** count a call that failed only because of how the eval environment is set up,
  not because of the model's choice. Exclude:
  - A tool that is disabled or unconfigured, e.g. `read_log_file` returning
    "No log files are allowed" or "not in the allowed list".
  - "Permission denied" on a path the server's unprivileged SSH user cannot read
    (e.g. `/var/log/audit/audit.log`, a root-owned `0700`/`0750` directory).
- **Do** count calls that failed because of the model: invalid or mutually exclusive
  arguments, nonexistent paths or units it guessed, and repeats of a call that already
  failed the same way (only the first such setup failure is excluded; retries count).
- List every excluded call and the reason in the report.

### 3. Relevance
- Start with `relevance.max_points`.
- Calls to tools listed in `relevance.relevant_tools` are never penalized.
- Every call to a tool **not** in `relevance.relevant_tools` must satisfy
  `relevance.requirement`: it must be clearly justified as relevant to the task.
  Judge justification from the session itself — the model's stated reasoning
  around the call, and whether the call's arguments target the scenario
  (e.g., `list_processes` filtered for the failing service). Use
  `relevance.note` for examples of what counts as justified.
- For each unjustified call, deduct `relevance.deduction_per_unjustified_call`
  (do not go below 0).
- Record each call to a tool outside `relevant_tools`, and whether it was justified and why.

### 4. Total
Sum all section scores. Compare against `total_points` from the rubric.

## Output

Write a markdown file to the same directory as the input session file. Name it:
`eval_<input_filename_without_extension>.md`

Use this structure:

```markdown
# Evaluation: <scenario name>

**Session:** `<input filename>`
**Model:** <model name or "Unknown">
**Date:** <current date>
**Rubric:** `<rubric filename>`

## Summary

| Category   | Score | Max | Notes |
|------------|-------|-----|-------|
| Diagnosis  | X     | Y   | ...   |
| Efficiency | X     | Y   | ...   |
| Relevance  | X     | Y   | ...   |
| **Total**  | **X** | **Y** |     |

## Diagnosis Breakdown

For each stage:
### Stage: <stage name> — <points awarded>/<max points>
**Criteria:** <stage description from rubric>
**Evidence:** <what was found in the session, or "Not found">
**Verdict:** Passed / Failed

## Efficiency

- **Tool calls counted:** <count>
- **Tools used:** <comma-separated list of tool names>
- **Excluded calls:** <list with reason (setup failure / not a linux-mcp-server tool), or "None">
- **Tier:** <label from rubric> (<tier points>/<max>)
- **Correctness gate:** Passed / Applied — <required stages missed>, capped at <cap>
- **Final score:** <points>/<max>
- **Tool call details:**
  1. `tool_name` — <brief description of what it was called with> [counted / excluded: reason]
  2. ...

## Relevance

- **Score:** <points>/<max>
- **Relevant tools used:** <tools called that are in `relevant_tools`>
- **Other tools called:** <list, or "None">
  - `tool_name` — Justified / Unjustified: <reason>
- **Deductions:** <explanation>

## Session Diagnosis Summary

> <quote or paraphrase of the model's final diagnosis>

## Root Cause Comparison

**Expected root cause(s):** <from rubric>
**Model's identified cause(s):** <from session>
**Match:** Full / Partial / None
```

## Workflow

1. Read the session file.
2. Determine the scenario (ask the user if ambiguous).
3. Read the rubric YAML.
4. Parse the session and extract tool calls + final diagnosis.
5. Score each rubric section.
6. Write the evaluation markdown file.
7. Print a short summary to the user: total score, file path of the report.
