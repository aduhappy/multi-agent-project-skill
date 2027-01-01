<p align="right"><a href="README.md">简体中文</a> · <strong>English</strong></p>

<p align="center"><img src="docs/images/wordmark.svg" width="380" alt="multi-agent-project"><br><strong>A Pure-Markdown Project Skeleton for Multi-Agent Handoffs Across AI Tools</strong></p>

<p align="center"><a href="LICENSE-MIT"><img src="https://img.shields.io/badge/Code-MIT-3b6998?labelColor=455569" alt="License: MIT"></a> <a href="LICENSE-CC-BY-SA-4.0"><img src="https://img.shields.io/badge/Content-CC%20BY--SA%204.0-0d9488?labelColor=455569" alt="License: CC BY-SA 4.0"></a> <a href="https://agents.md/"><img src="https://img.shields.io/badge/Standard-agents.md-475569?labelColor=334155" alt="agents.md standard"></a> <a href="#how-it-works"><img src="https://img.shields.io/badge/Python-Stdlib%20Only-3b6998?labelColor=455569" alt="Python Stdlib Only"></a></p>

<p align="center"><a href="#installation"><strong>Installation</strong></a> · <a href="#how-it-works">How It Works</a> · <a href="#daily-workflow">Workflow</a> · <a href="#documentation">Documentation</a> · <a href="CHANGELOG.md">Changelog</a></p>

## Why This Exists

**Switch to a different AI coding tool—or start a new session—and you end up re-explaining the whole project.**

`multi-agent-project` is an [Agent Skill](https://agentskills.io/) built on [agents.md](https://agents.md/) for research, data-intensive, and long-running pipeline projects. Project state, binding decisions, task cards, and handoff logs live in plain Markdown inside your repo, so an agent in Claude Code, Cursor, Gemini CLI, Codex, ZCode, or GitHub Copilot reads `AGENTS.md`, `STATUS.md`, and the active card to pick up where the last session stopped.

<table>
<tr><td width="50%" valign="top"><strong>Single Source of Truth</strong><br><code>AGENTS.md</code> is the only entry file; other tools use thin pointers.</td><td width="50%" valign="top"><strong>Tiered Independent Review</strong><br>Modeling requires an independent session; headline claims require another model family.</td></tr>
<tr><td width="50%" valign="top"><strong>Keep Recent Handoffs in STATUS.md</strong><br>Archive older entries on demand by count and size targets; move closed cards and superseded decisions to cold files.</td><td width="50%" valign="top"><strong>Single-ZIP Cloud Handoffs</strong><br>Pack cloud edits into one ZIP, stop on baseline or concurrent conflicts, and attempt rollback (reporting unrestored paths) on error.</td></tr>
</table>

## How It Works

Supports both single-workstream projects (`Scope: line`) and multi-workstream root indexes (`Scope: index`, where the root serves only as an index and each workstream tracks its own state). Tool configs (`CLAUDE.md` with `@AGENTS.md`, `GEMINI.md`, `.cursor/rules/multi-agent.mdc`, `.github/copilot-instructions.md`) stay thin and point to `AGENTS.md`.

[![Core Architecture: Thin Pointers to One Authoritative AGENTS.md](docs/images/architecture.en.svg)](docs/images/architecture.en.svg)

- **Markdown over client memory**: Clear every client's built-in memory and the next session should still resume from repo Markdown alone.
- **Zero third-party dependencies**: Seven stdlib Python tools (`handoff_lib.py`, `check_handoff.py`, `sync_board.py`, `archive_status.py`, `upgrade.py`, `fingerprint.py`, `cloud_drop.py`) enforce structure and handoff checks, sync boards, archive history, and merge cloud drops.
- **Guided requirement alignment ([`references/interview.md`](references/interview.md))**: Silently inspects existing files first; fast-tracks when context is clear, or asks one decision-tree question at a time (with numbered plain-text fallback in CLI clients) before locking `AGENTS.md`, decisions, or task specs.

## Daily Workflow

Each role starts in a fresh session driven by card state (commands in [`README.md`](README.md#常用维护命令)): spec & align → execute (`⬜`→`⏳`→`🟡`; pass automated checks, reopen final deliverables & verify numbers by script even if review is skipped, log 4-section handoff using `assets/STATUS.md` headings & run `--role executor --card T1`) → independent review (reopen deliverables & verify by script, write `PASS`/`NEEDS_FIX` report, always set `🔵`—never `⛔`—log 4-section handoff & run `--role reviewer --card T1`) → controller checks deliverables, any existing report & preflight before deciding `⛔` rework or marking `✅`, then runs `sync_board.py` and `check_handoff.py --scope line` (`--scope index` checks `I001–I003` only; post-closeout `A017` checks families, headers & snapshots: no reviewer family warns only, same-family modeling needs manual session check, paper-claim/headline/cross-family overlap, partial-missing multi-round family, or malformed headers block):

[![Daily Workflow: Spec, Execution, Tiered Review & Closeout](docs/images/workflow.en.svg)](docs/images/workflow.en.svg)

[![Long-Running Maintenance: Archiving & Cloud Drop Box](docs/images/lifecycle.en.svg)](docs/images/lifecycle.en.svg)

Run `archive_status.py` (or `sync_board.py --auto-archive` for `STATUS.md` only; `--archive-cards` / `--archive-decisions` for old cards and superseded decisions) to target the latest 5 entries / `15,000 B` (minimum 2 kept, active cards pinned) with OS-level locking; `A003` gates oversized files at line closeout (`a003_strict=false` downgrades to warn). For Google Drive repos, cloud sandboxes pack non-empty payloads, e.g. `python scripts/cloud_drop.py pack . -o /tmp/drops/ --role executor --model "Gemini" --deliverable results.csv` (see [`references/gemini_drive_bridge.md`](references/gemini_drive_bridge.md) for card/status flags); locally run `apply --drop <date_dir>` for external drop boxes or `apply [--all-lines]` for in-repo `文档/_云端投递/`—baseline or concurrent conflicts stop writes, commit failures attempt rollback and report unrestored paths (single-file writes use temp-file atomic replace), and `applied_ledger.jsonl` blocks replays (`python devtools/pack_gemini_web.py` exports a clean Gemini Web bundle).

## Installation

Ask an agent with shell/file access: **`Install aduhappy/multi-agent-project-skill as a skill`**, or clone manually (**keep the final directory name `multi-agent-project`** so it matches the `name` field in `SKILL.md`):

```bash
git clone https://github.com/aduhappy/multi-agent-project-skill.git ~/.agents/skills/multi-agent-project   # Codex CLI / ZCode
git clone https://github.com/aduhappy/multi-agent-project-skill.git ~/.claude/skills/multi-agent-project   # Claude Code
```

Start a new session after cloning. If you only want the templates and scripts, copy files directly from [`assets/`](assets/) (for multi-workstream roots, copy `ROOT_AGENTS.md` as root `AGENTS.md`; see [`references/multi_line.md`](references/multi_line.md)).

## Documentation

All templates and rules are maintained in Chinese as the single authoritative source:

- **Full Overview & Compatibility Table**: [`README.md`](README.md) · **Workflow (Init / Refactor / Upgrade) & 10 Hard Rules**: [`SKILL.md`](SKILL.md)
- **Guides & Examples**: [`references/interview.md`](references/interview.md) · [`references/install.md`](references/install.md) · [`references/example_filled_AGENTS.md`](references/example_filled_AGENTS.md) · [`references/multi_line.md`](references/multi_line.md) · [`references/advanced.md`](references/advanced.md) · [`references/gemini_drive_bridge.md`](references/gemini_drive_bridge.md)

## License

Code & scripts: [MIT](LICENSE-MIT) · Templates & documentation: [CC BY-SA 4.0](LICENSE-CC-BY-SA-4.0).
