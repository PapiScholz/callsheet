# Changelog

## 0.2.0 — 2026-12-09

- `restore` now reverts only what callsheet switched off, using the ledger (which records what each entry held before). Permissions and other settings Claude Code wrote since are kept. It no longer needs the backup folder. Ledgers from 0.1.0 have no such record: restore removes every name they list.
- Backups now go to `~/.claude/callsheet-backups/` (owner-only permissions where the OS supports it) instead of the OS temp folder, which gets cleaned.
- File and permission errors are reported as a JSON error instead of a traceback.
- Writes to `~/.claude.json` abort, without writing anything, if the file changed while callsheet worked (another Claude Code session). The skill asks to close other sessions first.
- `apply` reports the lines it added to the repo's tracked `.gitignore` (`gitignore_added`) and the skill passes that on in the final report.
- SKILL: `<py>` is `python3` or `python -X utf8` depending on the OS, `<out>` replaces `<scratchpad>`, and greenroom gates are explained.

## 0.1.0 — 2026-11-11

First release.

- `/callsheet`: inventories every plugin, MCP server, claude.ai connector, skill and hook that loads in the current repo, judges each one against the repo, and switches off the ones that are of no use there, for this repo only.
- `/callsheet status`, `enable <name>`, `restore`.
- `scripts/apply.py` writes every spelling of the repo's key in `~/.claude.json` (`C:/…`, `c:/…`, `C:\…`): Claude Code reads a different one depending on how the session was launched.
- Skills are hidden with `user-invocable-only`, never `off`, so they stay in your `/` menu.
