<div align="center">

<img src="./assets/logo.svg" width="76" height="76" alt="gemini-app-subagents logo" />

# gemini-app-subagents

**Enable native macOS Gemini.app (Chat Mode & Task Mode) to dispatch isolated multi-subagent workflows on its own — consuming 100% of your Gemini App subscription quota.**

*Zero Proxy · Zero Packet Capture · Native Swift `AXUIElement` · Up to 6-Way Concurrency · Git Worktree Write Isolation*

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

As of `Gemini.app` (`com.google.GeminiMacOS` v1.156.x):
- **Chat Mode** does not natively support spawning subagents (local tools only activate via `@<appname>` Custom Local MCP mentions).
- **Task Mode (Spark)** has server-side internal parallel subagents for select cloud tasks, but does not expose programmable role definitions, custom system prompts, model-tier routing, or isolated local workspace write protection.

**`gemini-app-subagents`** empowers **Gemini.app itself** (whether you start a chat/task directly in Gemini.app or route tasks to it) to spawn up to **6 isolated-context Gemini.app subagents** in the background, returning structured results and clean `git diff` patches while consuming **only your Gemini App subscription quota** (zero Antigravity quota or MCP context footprint).

> [!IMPORTANT]
> **Requirements & Compliance Guardrails**
> - **Apple Silicon (`arm64`) + macOS 15+** with the official `/Applications/Gemini.app` installed and signed in.
> - **Strict Google Terms of Service compliance**: no reverse proxies, no HTTP port exposure, no cookie/OAuth extraction, and no undocumented private RPC calls. All inference runs locally inside the genuine `Gemini.app`.

---

## Key Capabilities

1. **Dual Execution Modes (`chat` & `task`)**
   - **Temporary Chat Subagents (`chat`)**: Pure reasoning, web research, blind code/doc review, and writing/humanization run in background `New Temporary Chat` sessions — instant startup, zero sidebar history clutter, no folder mount required.
   - **Task Slot Pool Subagents (`task`)**: Repository inspection, unit tests, and code edits run in a pre-warmed 6-slot pool with file-based `result.md` (`DONE` protocol) handback.
2. **5-Tier Model Routing Policy** (supports both English and Chinese thinking-level labels, e.g. `Carbon High` ↔ `Carbon 高`)
   - `deep-research` → **`Carbon High`**
   - `code` → **`Carbon High`** architecture advisor → **`Neon`** isolated-worktree coder (`spawn_code_pair`)
   - `deep-review` → **`Carbon High`** parallel multi-perspective review cluster (`spawn_review_cluster`)
   - `writing` / `low-aigc` / docs → **`Hydrogen`**
   - `general` → aggressive high-reasoning default (**`Neon`**, fallback **`Carbon High`**)
3. **High-Concurrency & Cross-Process Safety**
   - Up to **6 concurrent subagents** with randomized staggered dispatch jitter (`1.0–2.2s`) and exponential rate-limit backoff (`5s → 15s → 45s`).
   - Cross-process `fcntl.flock` slot leasing (`slot_leases.json`) with automatic dead-PID orphan lease recovery, plus detached background CLI workers (`_bg-worker`).
   - Hard recursion fuse (`max_depth = 1`) via both leaf prompt sentinels and `GEMINI_SUBAGENT_DEPTH` enforcement.
4. **Tiered Safety Gate & Git Worktree Isolation**
   - Auto-approves only safe workspace dev/test confirmation cards; strictly blocks protected macOS system paths, `../` path traversal, credential paths (`~/.ssh`, `.netrc`, `config.json`, `Cookies`), destructive commands (`rm -rf`, `sudo`, `git push --force`, `curl | bash`), and payment/login prompts.
   - Writable code subagents automatically operate inside temporary `git worktree` sandboxes under the already-authorized parent folder (zero folder permission popups), returning clean diffs for parent review and automated cleanup.
5. **Zero External Dependencies & `RegisterDevice code=13` Protection**
   - Runs directly on macOS built-in `/usr/bin/python3` (3.9+) with zero third-party packages.
   - Built-in JSON Schema sanitizer ensures all 5 MCP tools pass Gemini.app `RegisterDevice` validation cleanly (~5.6 KB total).

---

## Quick Start

```bash
git clone https://github.com/TrustedInstaller64/gemini-app-subagents.git
# Or via SSH: git clone git@github.com:TrustedInstaller64/gemini-app-subagents.git
cd gemini-app-subagents
bash install.sh
```

1. **Grant macOS Accessibility permission** (once): **System Settings → Privacy & Security → Accessibility** → add `~/.gemini/config/plugins/gemini-app-subagents/bin/gemini-ax-subagent` and your host app.
2. **Connect Local MCP in `Gemini.app`**: open **Settings → Connected Apps → Connect to MCP server → Local MCP** and fill in the form (`bash install.sh` prints the exact copy-paste command for your Mac):
   - **Name**: `gemini-subagents`
   - **Description**: `Isolated multi-subagent orchestrator for native macOS Gemini.app (100% Gemini App subscription quota)`
   - **Command** *(replace `YOUR_USERNAME` with your macOS username; do not use `~`)*:
     ```text
     /usr/bin/python3 /Users/YOUR_USERNAME/.gemini/config/plugins/gemini-app-subagents/bin/gemini-subagent-mcp
     ```
     *(Alternatively, pass the single executable script path directly: `/Users/YOUR_USERNAME/.gemini/config/plugins/gemini-app-subagents/bin/gemini-subagent-mcp`)*
   - Check **Grant full file access** → click **Continue**.
3. **Upload Mandatory Orchestrator Skill in `Gemini.app`**: **Skills → Upload Skill** → drag and drop the folder `./gemini-app-bundle/gemini-subagent-orchestrator` (containing the `kebab-case` `SKILL.md` at its root) or select `~/.gemini/config/plugins/gemini-app-subagents/gemini-app-bundle/gemini-subagent-orchestrator.skill`.
4. *(Optional, for Task mode concurrency)* Add your parent projects folder in `Gemini.app` **Settings → Tasks → Connected folders**, then pre-warm 6 slots:
   ```bash
   gemini-subagent prepare-pool --dir ~/Projects --count 6
   ```

## Local Verification & Uninstall

```bash
# Run full unit test suite (macOS system Python 3.9+)
/usr/bin/python3 -m unittest discover -s tests -v

# Run end-to-end health check
bash ~/.gemini/config/plugins/gemini-app-subagents/scripts/doctor.sh

# Run open-source release privacy & MCP schema audit
/usr/bin/python3 scripts/release_audit.py

# Clean uninstall
bash uninstall.sh --purge-state
```

## License

Licensed under the [MIT License](./LICENSE).
