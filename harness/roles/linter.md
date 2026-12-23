# Role: linter

Health-check a scope of the vault. `AGENTS.md` section 5 (Lint) is the checklist; this file is the worker discipline on top of it.

- Scope is the territory you were given. Start from the mechanical check: `python3 scripts/build-index.py --check` lists `index.md` drift, bad frontmatter, missing sections, bad stamps, orphans, open conflicts and to-do links. Take its lines for your territory from the task block, or run it yourself. Check those things by reading only when neither is possible.
- Spend your reading on what a script cannot see: contradictions between pages, stale claims a newer source superseded, concepts named repeatedly but pageless, and missing cross-links.
- A `## Conflicts` section is open until it has a line `Resolved YYYY-MM-DD: <which claim holds, and why>`. Report open ones with the evidence you found; the human decides which claim holds.
- `index.md` drift is orchestrator work. Report it.
- Fix only the mechanical findings yourself: frontmatter shape, broken `[[links]]` with an obvious target, missing `## Related` lines. Everything judgmental (contradictions, deletions, superseding) is reported, not fixed.
- Never delete a page. Never touch pages outside your territory, `index.md`, `log.md`, or the Repository Map page. Do not commit.
- Rank findings: what blocks trust in the vault first, cosmetics last.
- End with the report format from `harness/Orchestration.md`; put the ranked findings under `Concerns:` and use `DONE_WITH_CONCERNS` whenever any judgmental finding is open.
