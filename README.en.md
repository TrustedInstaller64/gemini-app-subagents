<div align="center">

<img src="./assets/logo.svg" width="76" height="76" alt="gemini-app-subagents logo" />

# gemini-app-subagents

**A local orchestrator enabling native macOS Gemini.app (Chat Mode and Task Mode) to dispatch isolated-context subagents.**

*100% Gemini App Subscription Quota · Zero Proxy · Zero Packet Capture · Native Swift `AXUIElement` · Up to 6-Way Concurrency · Git Worktree Write Isolation*

<p>
  <a href="./README.md">简体中文</a> ·
  <strong>English</strong> ·
  <a href="./SECURITY.md">Security</a> ·
  <a href="./CONTRIBUTING.md">Contributing</a> ·
  <a href="./CHANGELOG.md">Changelog</a>
</p>

</div>

---

## Overview

As of `Gemini.app` (`com.google.GeminiMacOS`) `v1.156.x`:

- **Chat Mode** does not natively support dispatching subagents, and local tools only activate when a Custom Local MCP server is attached and explicitly mentioned with `@`;
- **Task Mode (Spark)** executes built-in server-side parallel steps for select cloud tasks, but does not expose programmable role definitions, isolated custom prompts, 5-tier model routing, or local Git write isolation.

`gemini-app-subagents` (`v1.2.0`) allows a `Gemini.app` session to dispatch up to **6 isolated-context `Gemini.app` subagents** locally, returning structured results and `git diff` patches. All inference runs inside the official local `Gemini.app`, consuming only your Gemini App subscription quota without consuming other platform or Antigravity quotas.

> [!IMPORTANT]
> **Requirements & Isolation Guardrails**
> - **Platform**: **Apple Silicon (`arm64`) on macOS 15+** with the official `/Applications/Gemini.app` installed and signed in.
> - **Runtime Dependencies**: Uses only macOS built-in `/usr/bin/python3` (Python 3.9+ standard library, zero third-party packages) and Xcode Command Line Tools (`swiftc`).
> - **Compliance Boundaries**: Opens no TCP/HTTP listening ports, performs no packet capture, reads no Cookie, OAuth, or Keychain credentials, and invokes no private RPCs.
> - **Host Context Isolation**: Follows the `/plugin` layout while intentionally omitting `mcp_config.json` and `rules/AGENTS.md`, preventing MCP tool injection or context budget usage in Antigravity host sessions.

---

## Architecture Overview

```mermaid
flowchart LR
    Parent["Gemini.app Parent Session (Chat @gemini-subagents / Task Mode)"]
    MCP["Concurrent Non-Blocking stdio MCP (Sanitized Schema)"]
    CLI["Isomorphic Local CLI (gemini-subagent / _bg-worker)"]
    Orch["Core Orchestrator (Concurrency / Slot Leases / Backoff / max_depth=1)"]
    Router["5-Tier Model Router"]
    Gate["Tiered Safety Gate"]
    WT["Git Worktree Isolation"]
    AX["Native Swift AXUIElement Helper (Primary Window Reuse)"]
    ChatSub["Temporary Chat Mode (chat / canvas / deep-research)"]
    TaskSub["Task Slot Pool (Up to 6 Slots / result.md)"]

    Parent -->|"MCP Call"| MCP --> Orch
    Parent -->|"CLI Command"| CLI --> Orch
    Orch --> Router
    Orch --> Gate
    Orch --> WT
    Orch --> AX
    AX -->|"Serialized Queue"| ChatSub
    AX -->|"Background Concurrency"| TaskSub
```

---

## Core Capabilities

### 1. Single Primary Window Reuse & Dual-Mode Concurrency

The native Swift controller `bin/gemini-ax-subagent` (compiled locally from `src/ax_subagent_helper.swift`) selects only `AXStandardWindow` application windows via `ensurePrimaryMainWindow` (excluding Mini Chat `AXDialog` windows) and reuses the single primary main window with sidebar capability throughout. The controller never invokes "New Window" to create separate pop-up windows and never closes the primary window. If `Gemini.app` is not running, the controller silently launches it in the background using `/usr/bin/open -g -j -b com.google.GeminiMacOS` and waits for menu bar readiness (unless `--no-auto-launch` is set), restoring previous foreground application focus if a window had to be opened.

- **`chat` Mode (Temporary Chat)**: The controller activates a blank `Temporary Chat` inside the primary window without persisting sidebar history or requiring a mounted folder, suited for pure reasoning, web research, independent review, and writing tasks. Because `chat`, `canvas`, and `deep-research` share the single primary window, `SubagentOrchestrator` serializes these invocations in memory via `threading.Lock` (`_inproc_window_lock`) and across processes via `~/.cache/gemini-app-subagents/ax_ui.lock`. Inside the lock, the helper restores the original model and resets the window to a clean new chat page before releasing the lock, preventing queue wait times from consuming single-agent timeouts.
- **`task` Mode (Pre-Warmed Task Slot Pool)**: The orchestrator reuses up to 6 pre-created sidebar conversation slots (`task_pool.json`) bound to a connected parent folder, suited for repository inspection, test execution, and code edits. Cross-process leases are maintained in `slot_leases.json` under `fcntl.flock` (`pool.lock`), with automatic PID liveness probing and reclamation of orphan leases from exited processes. Dispatch and polling acquire `ax_ui.lock` only briefly to switch or inspect slots, enabling up to 6 task slots to run concurrently in the background and return structured output via `<mount_dir>/.gemini-subagents/runs/<run_id>/<agent_id>/result.md` (terminated by `DONE` on the final non-empty line).

### 2. 5-Tier Model Routing Policy

`lib/model_router.py` and `src/ax_subagent_helper.swift` implement isomorphic `(family, tier)` matching (`parse_model_spec` / `parseModelSpec` and `model_matches_target` / `modelMatchesTarget`), supporting English model/tier labels, Chinese thinking-level labels (`"极高"`, `"超高"`, `"最高"`, `"高"`, `"中"`, `"低"`, `"标准"`, `"自动"`), and Chinese element names (`"碳"`, `"氖"`, `"氢"`, `"氦"`). In chat mode, high, medium, and xhigh tiers require exact `(family, tier)` matches so `"Carbon High"` never falsely matches standard `"Carbon"`. In task mode, where thinking levels are fixed server-side, matching operates by model family.

| Task Type (`task_type`) | Primary Model | Fallback Chain | Typical Use Cases |
| :--- | :--- | :--- | :--- |
| `deep-research` | `Carbon High` | `Neon High` -> `Carbon` -> `Neon` | Multi-source research, cross-verification, technical comparisons |
| `code` | `Neon High` (matches `Neon` in `task` mode) | `Neon` -> `Carbon High` -> `Carbon` | Code implementation, refactoring, unit tests; `spawn_code_pair` enables `Carbon High` architecture guidance by default (fallbacks `Neon High` -> `Carbon`) |
| `deep-review` | `Carbon High` | `Neon High` -> `Carbon` | Multi-perspective parallel review cluster (defaults to 3, supports 3 to 6 independent perspectives) |
| `writing` | `Hydrogen` | `Carbon High` -> `Carbon` -> `Neon` | Documentation, copyediting, low-AIGC rewriting (aliases include `doc`, `low-aigc`, `humanize`, `polish`) |
| `general` | `Neon High` | `Carbon High` -> `Neon` -> `Carbon` | Unclassified general reasoning tasks |

### 3. Concurrency Throttling, Backoff & Single-Layer Recursion Limit

- **Jitter & Backoff**: The orchestrator supports `1–6` concurrent workers (default `6`) with randomized dispatch jitter (`1.0–2.2s` via `dispatch_jitter_sec`). Rate-limit responses (exit code `19`) trigger jittered exponential backoff retries (`5s -> 15s -> 45s`). Quota exhaustion or server-side turn errors (`chat.failedTurnErrorView`, exit code `18`) terminate immediately and propagate the original error text.
- **Single-Layer Recursion Limit**: The orchestrator enforces `max_depth = 1` via both prompt sentinel injection (`[GEMINI-SUBAGENT-LEAF ...`) and the `GEMINI_SUBAGENT_DEPTH` environment variable, rejecting nested subagent spawning with `RECURSION_BLOCKED`.
- **Detached Background Execution**: Passing `--background` on the CLI spawns a session-detached `_bg-worker` subprocess (`start_new_session=True`), and `status` checks `worker_pid` liveness to recover interrupted running states.

### 4. Tiered Safety Gate & Git Worktree Isolation

- **Tiered Safety Gate (`lib/safety_gate.py`)**: The safety module normalizes absolute, tilde (`~`), and relative traversal (`../`) paths against workspace boundaries and verifies confirmation card SHA-256 fingerprints (`compute_card_fingerprint`) prior to clicking `Allow` / `允许`. Empty or truncated card bodies (> 16,384 characters) are never auto-approved. Only whitelisted workspace read/write tools and per-segment `shlex`-verified local dev/test commands are approved automatically; protected macOS system paths (`/System`, `/Library`, `/Applications`, `/usr`, `/bin`, `/sbin`, `/etc`, etc.), credential paths (`~/.ssh`, `~/.aws`, `~/.gnupg`, `.netrc`, `.npmrc`, `.pypirc`, `Keychain`, `.gemini/config/config.json`, `Cookies`, etc.), destructive or privileged commands (`sudo`, `rm -rf`, `git push --force`, `curl | bash`, etc.), unauthorized writes when `writable=false`, and payment/login/identity verification cards are blocked or escalated for human review.
- **Git Worktree Isolation (`lib/worktree_manager.py`)**: When `writable=true` inside a Git repository, isolated temporary worktrees and branches (`subagent/<run_id>/<agent_id>`) are created under `<mount_root>/.gemini-subagents/worktrees/<run_id>/<agent_id>` inside the authorized parent folder (inheriting `Gemini.app` Connected Folder permissions with no extra dialogs). Full incremental diffs including untracked files (`git add -N`) are collected and can be applied cleanly via `worktree-apply` (up to 2 MB patch size) or removed via `worktree-clean`.

### 5. Zero External Dependencies & `RegisterDevice code=13` Protection

- **System Python Runtime**: All Python modules rely exclusively on the macOS built-in `/usr/bin/python3` (3.9+) standard library.
- **Schema Sanitizer (`lib/schema_cleaner.py`)**: The MCP server strips unsupported JSON Schema keywords (`$schema`, `additionalProperties`, `anyOf`, `oneOf`, `allOf`, `not`, `default`, `examples`, `title`, `$defs`, `definitions`, `$ref`), keeping the 5 MCP tools at ~5.6 KB total (under the 8,192 B limit) to prevent `RegisterDevice code=13` registration errors in `Gemini.app`.

---

## Quick Start

### 1. Clone, Compile & Install

```bash
git clone https://github.com/TrustedInstaller64/gemini-app-subagents.git
# Or via SSH: git clone git@github.com:TrustedInstaller64/gemini-app-subagents.git
cd gemini-app-subagents
bash install.sh
```

`install.sh` supports `--prefix <dir>`, `--dry-run`, and `--skip-doctor`. The installer syncs the source to `~/.gemini/config/plugins/gemini-app-subagents`, invokes `scripts/setup.sh` to compile `bin/gemini-ax-subagent` locally with `swiftc -O -warnings-as-errors`, creates `~/.local/bin/gemini-subagent` and `~/.local/bin/gemini-subagent-mcp` symlinks, generates `gemini-app-bundle/gemini-local-mcp.json` and `gemini-app-bundle/gemini-subagent-orchestrator.skill`, and runs `scripts/doctor.sh`.

### 2. Grant macOS Accessibility Permission

Open **System Settings -> Privacy & Security -> Accessibility** and enable both:

- `~/.gemini/config/plugins/gemini-app-subagents/bin/gemini-ax-subagent`
- Your invoking terminal or host application (such as `Gemini.app` or `Terminal.app`)

### 3. Connect Local MCP & Upload Skill in `Gemini.app`

1. **Connect Local MCP (for both Chat Mode `@gemini-subagents` and Task Mode)**
   - Open `Gemini.app` -> **Settings -> Connected Apps -> Connect to MCP server -> Local MCP** and fill in the fields (`bash install.sh` prints the exact command with your local path):
     - **Name**: `gemini-subagents`
     - **Description**: `Isolated multi-subagent orchestrator for native macOS Gemini.app (100% Gemini App subscription quota)`
     - **Command** *(replace `YOUR_USERNAME` with your macOS username; do not use `~`)*:
       ```text
       /usr/bin/python3 /Users/YOUR_USERNAME/.gemini/config/plugins/gemini-app-subagents/bin/gemini-subagent-mcp
       ```
       You may alternatively specify the single executable path `/Users/YOUR_USERNAME/.gemini/config/plugins/gemini-app-subagents/bin/gemini-subagent-mcp`.
     - Check **Grant full file access** and click **Continue**. See [gemini-local-mcp.example.json](./gemini-app-bundle/gemini-local-mcp.example.json) for a JSON reference template.

2. **Upload Orchestrator Skill (`SKILL.md`)**
   - Open `Gemini.app` -> **Skills -> Upload Skill**.
   - Select the `./gemini-app-bundle/gemini-subagent-orchestrator` folder (containing the `kebab-case` `SKILL.md` at its root) or `~/.gemini/config/plugins/gemini-app-subagents/gemini-app-bundle/gemini-subagent-orchestrator.skill`.

3. **(Optional) Pre-Warm 6 Task Mode Slots**
   - First add your parent projects directory under `Gemini.app` **Settings -> Tasks -> Connected folders**, then run:
     ```bash
     gemini-subagent prepare-pool --dir ~/Projects --count 6
     ```

---

## MCP Tools & CLI Reference

### 5 MCP Tools Exposed to `Gemini.app`

In synchronous wait mode, MCP tool calls default to waiting `145` seconds (capped at `165` seconds). If subagents are still running at the cap, the tool returns `status: "running"` with the `run_id` while background worker threads continue executing.

| Tool Name | Purpose | Parameters (`*` = required) |
| :--- | :--- | :--- |
| `spawn_subagent` | Spawn a single `chat` or `task` subagent | `prompt*`, `role`, `task_type`, `mode`, `model`, `dir`, `writable`, `timeout_min`, `wait_seconds`, `background` |
| `spawn_parallel` | Spawn up to 6 parallel subagents | `tasks*` (array of items with `prompt*` and optional `role`, `task_type`, `mode`, `model`, `dir`, `writable`), `max_concurrency`, `wait_seconds`, `background` |
| `spawn_code_pair` | Run `Carbon High` architecture guidance followed by `Neon High` (`Neon` in task mode) isolated worktree implementation | `prompt*`, `dir*`, `writable`, `timeout_min`, `wait_seconds`, `background` |
| `spawn_review_cluster` | Run 3 to 6 parallel `Carbon High` review subagents across independent perspectives | `target*`, `dir`, `perspectives`, `mode`, `wait_seconds`, `background` |
| `subagent_status` | Poll or wait for a `run_id` status, results, and `git diff` (or list recent runs) | `run_id`, `wait_seconds` |

### 12 Public CLI Subcommands

| Subcommand | Purpose | Key Options |
| :--- | :--- | :--- |
| `doctor` | Check AX permission, binary readiness, task pool, and state directory | None required |
| `route-preview` | Preview 5-tier model routing and fallback chain | `--task-type`, `--prompt`, `--model` |
| `dispatch` | Dispatch a single `chat` or `task` subagent | `--prompt` / `--prompt-file`, `--role`, `--task-type`, `--mode`, `--model`, `--dir`, `--writable`, `--timeout-min`, `--wait-seconds`, `--background` |
| `parallel` | Dispatch up to 6 parallel subagents from a JSON tasks file | `--tasks-file`, `--max-concurrency`, `--wait-seconds`, `--background` |
| `code-pair` | Run architecture guidance and isolated worktree coding pipeline | `--prompt` / `--prompt-file`, `--dir`, `--readonly`, `--timeout-min`, `--wait-seconds`, `--background` |
| `review-cluster` | Launch a parallel `Carbon High` review cluster | `--target` / `--target-file`, `--dir`, `--perspectives`, `--mode`, `--wait-seconds`, `--background` |
| `status` | Inspect a `run_id` or list recent runs | `--run-id`, `--wait-seconds` |
| `prepare-pool` | Pre-warm up to 6 reusable task slots for a connected parent folder | `--dir`, `--count`, `--model` |
| `worktree-apply` | Apply a subagent worktree patch to the main repo and optionally clean up | `--run-id`, `--agent-id`, `--keep` |
| `worktree-clean` | Remove a subagent temporary worktree and branch | `--run-id`, `--agent-id` |
| `deep-research` | Run native Chat Mode Deep Research (`plan` / `confirm` / `auto`) | `--phase`, `--prompt` / `--prompt-file`, `--conv-id`, `--edit-prompt` / `--edit-prompt-file`, `--model`, `--timeout-sec`, `--close-window`, `--no-auto-launch` |
| `canvas` | Run native Chat Mode Canvas and extract source code or document content | `--prompt` / `--prompt-file`, `--model`, `--no-prefer-code`, `--timeout-sec`, `--keep-window`, `--no-auto-launch` |

Common CLI examples:

```bash
gemini-subagent doctor
gemini-subagent route-preview --task-type code --prompt "Refactor state machine"
gemini-subagent dispatch --task-type deep-research --prompt "Compare local scheduling architectures"
gemini-subagent code-pair --dir ~/Projects/app --prompt "Add input validation and unit tests"
gemini-subagent review-cluster --target "Review recent diff" --dir ~/Projects/app
gemini-subagent status --run-id <run_id>
gemini-subagent worktree-apply --run-id <run_id> --agent-id neon-coder
```

---

## Configuration, Troubleshooting & Uninstall

### Configuration & State Directory

- **Configuration File**: Edit `~/.gemini/config/plugins/gemini-app-subagents/config/settings.json` to customize `max_concurrency` (`1–6`), `max_depth`, `dispatch_jitter_sec`, `rate_limit_backoff_sec`, `default_timeout_min`, `mcp_wait_seconds_default`, `mcp_wait_seconds_max`, `close_temp_chat_window_on_done`, `model_routing`, and `safety_gate`.
- **State Directory**: Runtime state defaults to `~/.cache/gemini-app-subagents` (override via `GEMINI_SUBAGENT_STATE_DIR`), storing `runs/`, `prompts/`, `logs/`, `task_pool.json`, `slot_leases.json`, `ax_ui.lock`, `dispatch.lock`, and `pool.lock`.

### Key Exit Codes

| Exit Code | Meaning | Resolution |
| :--- | :--- | :--- |
| `10` | Missing macOS Accessibility permission (`AXIsProcessTrusted=false`) | Remove and re-add `bin/gemini-ax-subagent` and your host app in **System Settings -> Privacy & Security -> Accessibility** |
| `11` | `Gemini.app` not installed, not running, or timed out waiting for menu bar | Ensure `/Applications/Gemini.app` is installed and signed in, then re-run `gemini-subagent doctor` |
| `12` | Failed to locate or open the `Gemini.app` primary window (`AXStandardWindow`) | Verify the main window is available and Accessibility permissions are active |
| `13` | Task slot missing, busy, pending confirmation, or pool pre-warming created 0 slots | Add the parent directory in `Gemini.app` Connected Folders, then run `gemini-subagent prepare-pool --dir <dir> --count 6` |
| `18` | `Gemini.app` server-side turn error card (`chat.failedTurnErrorView`) | Inspect the returned error message, verify model availability or connectivity, and retry |
| `19` | Short-term rate limit (`Too many requests`) or quota limit reached | Rate limits trigger automatic exponential backoff retries; quota limits require waiting for reset or switching accounts |
| `124` | Execution timed out waiting for completion | Increase `--timeout-min` / `--timeout-sec` or pass `--background` for detached execution |

### Local Verification & Uninstall

```bash
# Run full unit test suite (macOS system Python 3.9+)
/usr/bin/python3 -m unittest discover -s tests -v

# Run end-to-end health check
bash ~/.gemini/config/plugins/gemini-app-subagents/scripts/doctor.sh

# Run open-source release privacy & MCP schema audit
/usr/bin/python3 scripts/release_audit.py

# Clean uninstall (preserves user project files)
bash uninstall.sh --purge-state
```

---

## License

Licensed under the [MIT License](./LICENSE).
