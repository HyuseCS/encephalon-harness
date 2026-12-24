# Encephalon Harness

An agent harness for LLM-maintained knowledge vaults (Obsidian-style second brains). It turns a bare coding agent — Claude Code, OpenCode, Codex CLI, Gemini CLI, Antigravity (`agy`), Cline, pi, DeepSeek Harness — into a repeatable wiki maintainer: ingest sources into distilled pages, keep repo-backed pages synced, and health-check the vault, fanning big jobs out to parallel workers that never collide.

Extracted from a working vault where its first run ingested a 27-repo GitHub account across six parallel workers with zero write conflicts.

## How it works

- **One canonical file.** Your vault carries an `AGENTS.md` that defines its folder schema and writing rules. Every tool reads it (natively or via a thin adapter). The harness never duplicates it.
- **`harness/` — the protocol.** `Orchestration.md`: scout first, scale effort (one territory of work → inline; more → one worker per territory), workers own exactly one folder subtree, bookkeeping files are orchestrator-only, workers return a fixed report and terminate. `roles/`: ingester, linter, quickfix disciplines.
- **Skills — the operations.** `/ingest`, `/lint`, `/sync`. Skills route; method lives in `harness/`.
- **`scripts/` — the parts a model should not guess at.** `repo-diff.py` compares a repo with its last sync and says whether the stamp may move. `build-index.py` writes `index.md` from the pages; with `--check` it lists broken frontmatter, orphans, open conflicts and other mechanical problems. `sync.sh` is the unattended run.
- **Degrades to sequential.** Orchestration is written as ordered task lists with independence notes. Tools without subagents (Cline, Aider) run the same lists top to bottom.

## What your vault needs

1. An `AGENTS.md` describing your folder layout, page format, and writing rules (see [agents.md](https://agents.md/)). The skills reference its Ingest/Lint sections by convention.
2. An `index.md` catalog and a `log.md` timeline (or adjust the bookkeeping list in `harness/Orchestration.md` to your own files). `index.md` is generated, so put a page's summary in the first sentence of its `## What it is`.
3. A `raw/` folder for sources. Its root is the inbox; ingested files move to `raw/ingested/`.
4. For `/sync`: a "Repository Map" page listing repos as local paths or `github:owner/repo` refs. Synced pages carry a `synced_commit:` frontmatter key.
5. `git`, `python3` (no packages) and, for GitHub repos, a logged-in `gh`.

## Install

### Any tool (the universal step)

Copy the protocol and the scripts into your vault, and build the first index:

```sh
cp -r harness scripts /path/to/your/vault/
cd /path/to/your/vault
python3 scripts/build-index.py
```

Run the copy again after you update the harness. If you already have an `index.md` written by hand, run `python3 scripts/build-index.py --check` first: it lists the summaries a build would replace.

### Claude Code (plugin)

```sh
claude plugin marketplace add HyuseCS/encephalon-harness
claude plugin install encephalon-harness
```

Or without the marketplace: copy `skills/*` into `.claude/skills/` and `agents/*` into `.claude/agents/` in the vault.

### Codex CLI / pi / DeepSeek Harness

Read `AGENTS.md` natively. Symlink the skills:

```sh
mkdir -p /path/to/your/vault/.agents
ln -s /path/to/encephalon-harness/skills /path/to/your/vault/.agents/skills
```

If your Codex version does not find them there, link them to `.codex/skills`.

(pi: `~/.pi/agent/skills/`; dsh: its skills plugin dir.)

### OpenCode

Reads `AGENTS.md` natively. Copy `adapters/opencode/agent/*` into `.opencode/agent/`.

### Antigravity (`agy`)

Reads `AGENTS.md` natively. Copy `adapters/antigravity/agents/` into `.agents/agents/`, and link the skills to `.agents/skills` as for Codex. The ingester and linter use the model of your session (`model: inherit`); quickfix uses the fast tier (`model: flash`). To set the thinking effort of the session, use `agy --effort`.

### Gemini CLI

Copy `adapters/gemini/settings.json` into `.gemini/` (it makes Gemini load `AGENTS.md`).

### Cline

Copy `adapters/clinerules/00-harness.md` into `.clinerules/`. Cline is single-thread; the harness runs sequentially there.

### Scheduled headless sync (optional, systemd)

`scripts/sync.sh` runs `/sync headless` with a restricted toolset; `systemd/*.timer` schedules it weekly. It finds the vault from its own location, so run the copy inside the vault. It also needs `jq` and `flock`. Edit the vault path in `systemd/encephalon-sync.service`, then:

```sh
cp systemd/encephalon-sync.* ~/.config/systemd/user/
systemctl --user enable --now encephalon-sync.timer
```

- **What it may do.** Edit pages, run the two Python scripts, and `git status`, `git add` and `git commit` in the vault. It cannot push, call `gh`, write outside the vault, or change the scripts, the harness, agent settings or `AGENTS.md`. Allow rules in your own `~/.claude/settings.json` still apply, so keep broad ones out of it on this machine.
- **What it logs.** `scripts/sync.log` gets the report, each denied call, and one line with the exit code, cost, turns, time and number of denied calls.
- **Exit codes.** `0` is a clean run. `75` means another run holds the lock. Anything else is a failure: an error result, a denied call, or a protected file that changed.
- **Limits.** `SYNC_MAX_BUDGET_USD` caps the spend of one run (default 5). `TimeoutStartSec` in the service stops a run that hangs (30 minutes).

## Development

```sh
python3 -m unittest discover -s tests
```

The tests use temporary vaults and stub programs. They make no network or model calls.

## Design lineage

The design applies published multi-agent principles — orchestrator-worker, context isolation, territory ownership, condensed structured reports, generator ≠ verifier, degrade-to-sequential — from [Anthropic's multi-agent research system](https://www.anthropic.com/engineering/multi-agent-research-system), [Cognition's counter-argument](https://cognition.ai/blog/dont-build-multi-agents), and the [AGENTS.md standard](https://agents.md/).

## License

MIT
