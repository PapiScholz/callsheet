#!/usr/bin/env python3
"""callsheet apply: switch plugins, MCP servers, connectors and skills off for ONE repo.

Nothing is uninstalled. Every change is per-project and reversible:

  plugins     -> <repo>/.claude/settings.local.json  enabledPlugins["<id>"] = false
  mcpjson     -> <repo>/.claude/settings.local.json  disabledMcpjsonServers  (servers from .mcp.json files)
  skills      -> <repo>/.claude/settings.local.json  skillOverrides["<name>"] = "user-invocable-only"
  mcp         -> ~/.claude.json projects["<repo>"].disabledMcpServers  (user servers, claude.ai connectors)

The last one is the same list /mcp writes when you switch a server off "for this project".
A ledger with the reasons lives at <repo>/.claude/callsheet.local.json. It also records
which entries callsheet itself added (and what was there before), so `restore` reverts
only those and keeps everything Claude Code wrote afterwards.

Close other Claude Code sessions before writing: they rewrite ~/.claude.json too. Every
write aborts if that file changed while callsheet was working.

Usage:
  apply.py apply   --repo PATH --decision FILE.json
  apply.py enable  --repo PATH --name NAME
  apply.py status  --repo PATH
  apply.py reapply --repo PATH
  apply.py restore --repo PATH

Decision file: {"plugins": {id: reason}, "mcpjson": {...}, "mcp": {...}, "skills": {...}}
Standard library only.
"""
import argparse
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

KINDS = ("plugins", "mcpjson", "mcp", "skills")
HIDE = "user-invocable-only"  # never "off": that also drops /name from the user's menu
LEDGER_NAME = "callsheet.local.json"
GITIGNORE_LINES = (".claude/settings.local.json", ".claude/" + LEDGER_NAME)


# ---------- paths and io ----------

def project_key(repo):
    """Key Claude Code uses in ~/.claude.json projects: absolute, forward slashes."""
    return str(Path(repo).resolve()).replace("\\", "/")


def key_variants(projects, key):
    """Every spelling of this repo's key. Claude Code stores the same repo as
    "C:/x", "c:/x" and sometimes "C:\\x", and which one a session reads depends on
    how it was launched (terminal vs. IDE). Writing only one leaves the others on."""
    def norm(k):
        return k.replace("\\", "/").lower()
    canon = key.replace("\\", "/")
    keys = [k for k in projects if norm(k) == norm(canon)]
    if re.match(r"^[A-Za-z]:/", canon):
        for v in (canon[0].upper() + canon[1:], canon[0].lower() + canon[1:]):
            if v not in keys:
                keys.append(v)
    elif not keys:
        keys = [canon]
    return keys


def home_dir(home=None):
    return Path(home) if home else Path(os.environ.get("CALLSHEET_HOME") or Path.home())


def files(repo, home=None):
    repo = Path(repo)
    return {
        "local": repo / ".claude" / "settings.local.json",
        "ledger": repo / ".claude" / LEDGER_NAME,
        "claude_json": home_dir(home) / ".claude.json",
        "gitignore": repo / ".gitignore",
    }


def read_json(path, default=None):
    path = Path(path)
    if not path.exists():
        return {} if default is None else default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ValueError(f"{path} is not valid JSON: {e}") from e


def write_json_atomic(path, data):
    """Write to a temp file in the same folder, re-read it as JSON, then replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        json.loads(Path(tmp).read_text(encoding="utf-8"))
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _sig(path):
    """(mtime_ns, size) of a file, or None if it does not exist."""
    try:
        st = Path(path).stat()
    except FileNotFoundError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _assert_unchanged(path, sig):
    """Abort if someone else (another Claude Code session) wrote the file since we read it."""
    if _sig(path) != sig:
        raise RuntimeError(
            f"{path} changed while callsheet was working (another Claude Code session "
            "probably wrote it). Close other Claude Code sessions and run the command again. "
            "Nothing was written.")


def default_backup_root(paths):
    """Backups live next to ~/.claude.json, not in the OS temp folder, which gets cleaned."""
    return paths["claude_json"].parent / ".claude" / "callsheet-backups"


def _private(path, mode):
    try:
        os.chmod(path, mode)  # ~/.claude.json can hold MCP env/tokens
    except OSError:
        pass


def backup(paths, backup_root=None):
    """Copy both files to a fresh folder and verify byte-for-byte before going on."""
    root = Path(backup_root) if backup_root else default_backup_root(paths)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    dest = root / f"callsheet-backup-{stamp}"
    dest.mkdir(parents=True)
    _private(dest, 0o700)
    manifest = {}
    for label, src in (("claude.json", paths["claude_json"]), ("settings.local.json", paths["local"])):
        if src.exists():
            shutil.copy2(src, dest / label)
            _private(dest / label, 0o600)
            if (dest / label).read_bytes() != src.read_bytes():
                raise RuntimeError(f"backup of {src} does not match the original")
            manifest[label] = str(src)
        else:
            manifest[label] = None  # did not exist before callsheet
    (dest / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return dest


# ---------- the four switches ----------

def _uniq_add(lst, items):
    for i in items:
        if i not in lst:
            lst.append(i)
    return lst


def _set_local(local, kind, names):
    if kind == "plugins":
        ep = local.setdefault("enabledPlugins", {})
        for n in names:
            ep[n] = False
    elif kind == "mcpjson":
        _uniq_add(local.setdefault("disabledMcpjsonServers", []), names)
        if "enabledMcpjsonServers" in local:
            local["enabledMcpjsonServers"] = [s for s in local["enabledMcpjsonServers"] if s not in names]
    elif kind == "skills":
        so = local.setdefault("skillOverrides", {})
        for n in names:
            so[n] = HIDE


def _normalize_off(local):
    so = local.get("skillOverrides", {})
    for k, v in so.items():
        if v == "off":
            so[k] = HIDE


def _project_items(cj, repo):
    projects = cj.setdefault("projects", {})
    return [(k, projects.setdefault(k, {})) for k in key_variants(projects, project_key(repo))]


def _project_entries(cj, repo):
    return [e for _, e in _project_items(cj, repo)]


def ensure_gitignore(repo):
    gi = files(repo)["gitignore"]
    text = gi.read_text(encoding="utf-8") if gi.exists() else ""
    lines = text.splitlines()
    missing = [l for l in GITIGNORE_LINES if l not in lines]
    if missing:
        sep = "" if (not text or text.endswith("\n")) else "\n"
        with open(gi, "w", encoding="utf-8", newline="\n") as f:
            f.write(text + sep + "\n".join(missing) + "\n")
    return missing  # lines added to the repo's tracked .gitignore: the report must say so


def validate(decision):
    unknown = set(decision) - set(KINDS)
    if unknown:
        raise ValueError(f"unknown kinds {sorted(unknown)}; allowed: {list(KINDS)}")
    for k, v in decision.items():
        if not isinstance(v, dict):
            raise ValueError(f"{k} must map name -> reason")


def _ledger_added(ledger):
    """What callsheet itself added: kind -> name -> what was there before.
    A ledger from 0.1.0 has no such record: every name it lists counts as added
    (nothing is known about the prior state)."""
    if "added" in ledger:
        return ledger["added"]
    return {kind: {n: {} for n in names} for kind, names in ledger.get("disabled", {}).items()}


def _record_prior(added, local, items, decision):
    """Before switching anything off, note which entries callsheet is really adding and
    what they held, so restore can put exactly that back. Entries already off, or already
    recorded by an earlier apply, are not ours to undo."""
    ep = local.get("enabledPlugins", {})
    so = local.get("skillOverrides", {})
    dj = local.get("disabledMcpjsonServers", [])
    en = local.get("enabledMcpjsonServers", [])
    for n in decision.get("plugins", {}):
        if n not in added.setdefault("plugins", {}) and ep.get(n) is not False:
            added["plugins"][n] = {"existed": n in ep, "value": ep.get(n)}
    for n in decision.get("skills", {}):
        if n not in added.setdefault("skills", {}) and so.get(n) not in (HIDE, "off"):
            added["skills"][n] = {"existed": n in so, "value": so.get(n)}
    for n in decision.get("mcpjson", {}):
        if n not in added.setdefault("mcpjson", {}) and n not in dj:
            added["mcpjson"][n] = {"was_enabled": n in en}
    for n in decision.get("mcp", {}):
        known = added.setdefault("mcp", {}).get(n, {}).get("keys", [])
        new = [k for k, e in items if k not in known and n not in e.get("disabledMcpServers", [])]
        if new:
            added["mcp"][n] = {"keys": known + new}


def apply(repo, decision, home=None, backup_root=None):
    validate(decision)
    p = files(repo, home)
    # Read everything first: a broken file aborts before anything is written.
    local = read_json(p["local"])
    cj_sig = _sig(p["claude_json"])
    cj = read_json(p["claude_json"])
    ledger = read_json(p["ledger"], {"disabled": {}})
    dest = backup(p, backup_root)

    added = _ledger_added(ledger)
    _record_prior(added, local, _project_items(cj, repo), decision)
    for kind in ("plugins", "mcpjson", "skills"):
        _set_local(local, kind, list(decision.get(kind, {})))
    _normalize_off(local)
    for entry in _project_entries(cj, repo):
        _uniq_add(entry.setdefault("disabledMcpServers", []), list(decision.get("mcp", {})))

    _assert_unchanged(p["claude_json"], cj_sig)
    write_json_atomic(p["local"], local)
    write_json_atomic(p["claude_json"], cj)

    ledger.setdefault("disabled", {})
    for kind in KINDS:
        ledger["disabled"].setdefault(kind, {}).update(decision.get(kind, {}))
    ledger["added"] = added
    ledger.setdefault("first_backup_dir", str(dest))
    ledger["backup_dir"] = str(dest)
    ledger["applied_at"] = datetime.now().isoformat(timespec="seconds")
    write_json_atomic(p["ledger"], ledger)
    gitignore_added = ensure_gitignore(repo)
    return {"backup_dir": str(dest), "ledger": str(p["ledger"]), "gitignore_added": gitignore_added}


def enable(repo, name, home=None):
    """Switch one item back on. Returns its kind, or None if it was not off."""
    p = files(repo, home)
    local = read_json(p["local"])
    cj_sig = _sig(p["claude_json"])
    cj = read_json(p["claude_json"])
    found = None
    if local.get("enabledPlugins", {}).get(name) is False:
        del local["enabledPlugins"][name]
        found = "plugins"
    elif name in local.get("disabledMcpjsonServers", []):
        local["disabledMcpjsonServers"].remove(name)
        found = "mcpjson"
    elif local.get("skillOverrides", {}).get(name) in (HIDE, "off"):
        del local["skillOverrides"][name]
        found = "skills"
    else:
        for entry in _project_entries(cj, repo):
            if name in entry.get("disabledMcpServers", []):
                entry["disabledMcpServers"].remove(name)
                found = "mcp"
    if not found:
        return None
    if found == "mcp":
        _assert_unchanged(p["claude_json"], cj_sig)
        write_json_atomic(p["claude_json"], cj)
    else:
        write_json_atomic(p["local"], local)
    if p["ledger"].exists():
        ledger = read_json(p["ledger"])
        ledger.get("disabled", {}).get(found, {}).pop(name, None)
        ledger.get("added", {}).get(found, {}).pop(name, None)
        write_json_atomic(p["ledger"], ledger)
    return found


def status(repo, home=None):
    """What the ledger says is off, and what is no longer off on disk (drift)."""
    p = files(repo, home)
    ledger = read_json(p["ledger"], {"disabled": {}})
    local = read_json(p["local"])
    projects = read_json(p["claude_json"]).get("projects", {})
    # Off only if it is off under EVERY spelling of the key.
    mcp_sets = [set(projects.get(k, {}).get("disabledMcpServers", []))
                for k in key_variants(projects, project_key(repo))]
    actual = {
        "plugins": {k for k, v in local.get("enabledPlugins", {}).items() if v is False},
        "mcpjson": set(local.get("disabledMcpjsonServers", [])),
        "skills": {k for k, v in local.get("skillOverrides", {}).items() if v in (HIDE, "off")},
        "mcp": set.intersection(*mcp_sets) if mcp_sets else set(),
    }
    drift = {}
    for kind in KINDS:
        missing = sorted(set(ledger.get("disabled", {}).get(kind, {})) - actual[kind])
        if missing:
            drift[kind] = missing
    return {"ledger": ledger, "actual": {k: sorted(v) for k, v in actual.items()}, "drift": drift}


def reapply(repo, home=None, backup_root=None):
    """Re-write what the ledger says, e.g. after Claude Code rewrote ~/.claude.json."""
    ledger = read_json(files(repo, home)["ledger"], {"disabled": {}})
    return apply(repo, ledger.get("disabled", {}), home=home, backup_root=backup_root)


def _revert_local(local, added):
    """Undo only what callsheet added to settings.local.json. Returns the names reverted."""
    done = []
    ep = local.get("enabledPlugins", {})
    for n, prior in added.get("plugins", {}).items():
        if ep.get(n) is False:  # still as callsheet left it
            if prior.get("existed"):
                ep[n] = prior.get("value")
            else:
                del ep[n]
            done.append(n)
    so = local.get("skillOverrides", {})
    for n, prior in added.get("skills", {}).items():
        if so.get(n) in (HIDE, "off"):
            if prior.get("existed"):
                so[n] = prior.get("value")
            else:
                del so[n]
            done.append(n)
    dj = local.get("disabledMcpjsonServers", [])
    for n, prior in added.get("mcpjson", {}).items():
        if n in dj:
            dj.remove(n)
            if prior.get("was_enabled"):
                _uniq_add(local.setdefault("enabledMcpjsonServers", []), [n])
            done.append(n)
    for k in ("enabledPlugins", "skillOverrides", "disabledMcpjsonServers"):
        if k in local and not local[k]:
            del local[k]
    return done


def _revert_claude_json(cj, repo, added):
    """Undo only what callsheet added to this repo's entries in ~/.claude.json."""
    projects = cj.setdefault("projects", {})
    variants = key_variants(projects, project_key(repo))
    done = []
    for n, info in added.get("mcp", {}).items():
        for k in info.get("keys") or variants:
            lst = projects.get(k, {}).get("disabledMcpServers", [])
            if n in lst:
                lst.remove(n)
                if n not in done:
                    done.append(n)
    for k in set(variants) | {k for i in added.get("mcp", {}).values() for k in i.get("keys", [])}:
        entry = projects.get(k)
        if entry is None:
            continue
        if not entry.get("disabledMcpServers", True):
            del entry["disabledMcpServers"]
        if not entry:
            del projects[k]
    return done


def restore(repo, home=None):
    """Revert only what callsheet added, using the ledger. Anything Claude Code wrote
    since (new permissions, other servers, other projects) is kept. The backup is not
    needed, so it still works if the backup folder was deleted.
    Ledgers from 0.1.0 do not record prior state: every name they list is removed."""
    p = files(repo, home)
    ledger = read_json(p["ledger"])
    if not ledger:
        raise ValueError("nothing to restore: no ledger in this repo")
    added = _ledger_added(ledger)
    reverted = {}

    if p["local"].exists():
        local = read_json(p["local"])
        reverted["local"] = _revert_local(local, added)
        if local:
            write_json_atomic(p["local"], local)
        else:
            p["local"].unlink()  # callsheet had created it and nothing else lives there

    if added.get("mcp") and p["claude_json"].exists():
        cj_sig = _sig(p["claude_json"])
        cj = read_json(p["claude_json"])
        reverted["mcp"] = _revert_claude_json(cj, repo, added)
        _assert_unchanged(p["claude_json"], cj_sig)
        write_json_atomic(p["claude_json"], cj)

    p["ledger"].unlink()
    return {"reverted": reverted}


# ---------- cli ----------

def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # Windows consoles default to cp1252
    ap = argparse.ArgumentParser(description="callsheet: per-repo switch for plugins, MCP and skills")
    ap.add_argument("command", choices=["apply", "enable", "status", "reapply", "restore"])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--decision")
    ap.add_argument("--name")
    a = ap.parse_args(argv)
    try:
        if a.command == "apply":
            if not a.decision:
                ap.error("apply needs --decision FILE.json")
            out = apply(a.repo, read_json(a.decision))
        elif a.command == "enable":
            if not a.name:
                ap.error("enable needs --name")
            kind = enable(a.repo, a.name)
            out = {"enabled": a.name, "kind": kind} if kind else {"error": f"'{a.name}' is not switched off here"}
        elif a.command == "status":
            out = status(a.repo)
        elif a.command == "reapply":
            out = reapply(a.repo)
        else:
            out = restore(a.repo)
    except (ValueError, RuntimeError) as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False))
        return 1
    except OSError as e:  # missing folder, permissions, full disk: say it, no traceback
        print(json.dumps({"error": f"{type(e).__name__}: {e}"}, ensure_ascii=False))
        return 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0 if "error" not in out else 1


if __name__ == "__main__":
    sys.exit(main())
