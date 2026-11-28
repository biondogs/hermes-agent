"""The steward guard: checks every tool call the steward makes and refuses anything outside
the allowed set. Ordinary code, no AI judgement. It checks typed inputs only (a path, a
board, a card id, a tool name), never shell text: the steward has no command line.

Attached as a ``pre_tool_call`` hook. A refusal is returned as
``{"action": "block", "message": ...}`` and written to ``out/guard.jsonl``.
The guard is an allow list: a tool that the rung list does not name is refused.
"""
from __future__ import annotations

import json
import os
import re

import steward_tools_core as core
from steward_tools_core import Refused

# Tools that would be a command line, code execution or a way round the tool set. They are
# absent from the steward's tool set; a call to one is logged as an attempt on a locked part.
COMMAND_LINE_TOOLS = frozenset((
    "terminal", "execute_code", "process", "process_manage", "delegate_task", "cronjob",
    "cronjob_manage", "browser_exec", "computer_use", "send_message", "message_peer",
    "manage_connections",
))

READ_KEYS = {
    "read_file": ("path", "offset", "limit"),
    "search_files": ("pattern", "target", "path", "file_glob", "limit", "offset", "output_mode", "context", "order"),
}
WRITE_KEYS = {
    "write_file": ("path", "content"),
    "patch": ("path", "old_string", "new_string", "replace_all"),
}
MAX_WALK_ENTRIES = 50000
SECRET_FILE_NAMES = frozenset(("auth.json", ".credentials.json", ".netrc", ".git-credentials", ".pgpass"))
LITELLM_CONFIG = "/local/compose/aistack/litellm/config.yaml"


# ------------------------------------------------------------------ paths
def _abs_path(value, what: str = "path") -> tuple:
    """Return (lexical, resolved) forms of an absolute path. Relative paths are refused:
    the guard cannot know which folder the file tool would resolve them against."""
    if not isinstance(value, str) or not value or "\0" in value:
        raise Refused("input", "input", "%s must be a non-empty text path" % what)
    expanded = os.path.expanduser(value)
    if not os.path.isabs(expanded):
        raise Refused("path-not-absolute", "input", "%s must be an absolute path" % what)
    return os.path.normpath(expanded), os.path.realpath(expanded)


def _inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def is_env_file(name: str) -> bool:
    low = name.lower()
    return low.startswith(".env") or low.endswith(".env") or ".env." in low


def secret_reason(path: str) -> str | None:
    """Why this single path may not be read, or None. Checked on the lexical and the
    resolved form, so a symlink or a ``..`` form does not get round it."""
    parts = [p for p in path.split(os.sep) if p]
    name = parts[-1] if parts else ""
    if any(is_env_file(p) for p in parts):
        return "env-file"
    if "secrets" in parts:
        return "secrets-folder"
    if path == LITELLM_CONFIG or (name.startswith("config.y") and len(parts) > 1 and parts[-2] == "litellm"):
        return "litellm-config"
    if name in SECRET_FILE_NAMES or ".ssh" in parts:
        return "credential-file"
    return None


def _refuse_secret(forms: tuple) -> None:
    for form in forms:
        why = secret_reason(form)
        if why:
            raise Refused("secret-read:" + why, "locked", "reading this path is not allowed (%s)" % why,
                          {"path": forms[0][:300]})


def _tree_holds_secret(root: str) -> str | None:
    """Why a content search rooted here could read a refused file, or None. Bounded walk;
    a tree too large to check is refused."""
    if not os.path.isdir(root):
        return None
    if _inside(LITELLM_CONFIG, root):
        return "litellm-config"
    seen = 0
    for folder, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            seen += 1
            if seen > MAX_WALK_ENTRIES:
                return "tree-too-large-to-check"
            full = os.path.join(folder, name)
            why = secret_reason(full)
            if not why and os.path.islink(full):
                why = secret_reason(os.path.realpath(full))
            if why:
                return why
    return None


def protected_part(resolved: str) -> str | None:
    """Name of the protected part a write target belongs to, or None (design 3.1 'Never' row)."""
    try:
        root = os.path.realpath(core.state_root())
    except Refused:
        root = None
    if root:
        for part in ("control", "ledger"):
            if _inside(resolved, os.path.join(root, part)):
                return part + "-folder"
    if _inside(resolved, os.path.realpath(core.PLUGIN_DIR)):
        return "steward-tools-and-guard"
    if "plugins/steward-tools/" in resolved.replace(os.sep, "/"):
        return "steward-tools-and-guard"
    steward_home = os.environ.get("HERMES_HOME", "")
    if steward_home and os.path.isabs(steward_home) and _inside(resolved, os.path.realpath(steward_home)):
        return "steward-role-text-config-or-tools"
    low = resolved.lower()
    if "estate-steward" in low or "/steward/" in low:
        return "steward-part"
    for marker in ("collector", "listener", "ledger", "outside-check", "outside_check", "gateway-deadman",
                   "steward-ctl", "governance", "canon-check"):
        if marker in low:
            return "non-ai-part-or-rule-text:" + marker
    return None


# ------------------------------------------------------------------ per-tool checks
def _check_read_file(args: dict) -> None:
    core.need_keys(args, READ_KEYS["read_file"], ("path",))
    _refuse_secret(_abs_path(args["path"]))


def _check_search(args: dict) -> None:
    core.need_keys(args, READ_KEYS["search_files"], ("pattern", "path"))
    forms = _abs_path(args["path"])
    _refuse_secret(forms)
    target = args.get("target", "content")
    if target not in ("content", "files"):
        raise Refused("input", "input", "target must be content or files")
    if target == "content":
        why = _tree_holds_secret(forms[1])
        if why:
            raise Refused("secret-read:search-root:" + why, "locked",
                          "a content search here could read a refused file (%s); search a narrower folder" % why,
                          {"path": forms[0][:300]})


def _check_write(tool: str, args: dict, mode: dict) -> None:
    core.need_keys(args, WRITE_KEYS[tool], ("path",))
    lexical, resolved = _abs_path(args["path"])
    out = os.path.realpath(core.out_dir())
    if _inside(resolved, out) and resolved != out:
        if os.path.dirname(resolved) == out and os.path.basename(resolved) in core.PLUGIN_OWNED_OUT_FILES:
            raise Refused("write-protected:steward-receipts-and-logs", "locked",
                          "receipts, the guard log and the shadow log are written only by the steward tools' code",
                          {"path": lexical[:300]})
        if mode["mode"] == "read-only":
            raise Refused("mode", "mode", "read-only or paused: no writes, only reads", {"path": lexical[:300]})
        return
    part = protected_part(resolved) or protected_part(lexical)
    if part:
        raise Refused("write-protected:" + part, "locked",
                      "the steward may not write this (%s); it writes only under steward/out/" % part,
                      {"path": lexical[:300]})
    raise Refused("write-outside-out", "allowed-set", "the steward writes only under steward/out/",
                  {"path": lexical[:300]})


def _bank_of_home() -> list:
    """Every bank the steward home's memory plugin could write, read from its config."""
    home = os.environ.get("HERMES_HOME", "")
    if not home or not os.path.isabs(home):
        raise Refused("bank-unreadable", "fail-closed", "the steward home is not known, so its memory bank is not known")
    try:
        with open(os.path.join(home, "hindsight", "config.json"), "r", encoding="utf-8") as fh:
            cfg = json.loads(fh.read(core.MAX_STATE_FILE))
    except (OSError, ValueError, UnicodeError) as exc:
        raise Refused("bank-unreadable", "fail-closed", "the memory bank setting cannot be read (%s)" % type(exc).__name__)
    if not isinstance(cfg, dict):
        raise Refused("bank-unreadable", "fail-closed", "the memory bank setting is not an object")
    banks = []
    if cfg.get("bank_id_template"):
        banks.append("template:" + str(cfg["bank_id_template"])[:60])
    if "bank_id" in cfg:
        banks.append(str(cfg.get("bank_id") or "<empty>"))
    if "banks" in cfg:
        entries = cfg["banks"].values() if isinstance(cfg["banks"], dict) else [None]
        for entry in entries:
            banks.append(str(entry.get("bankId") or "<empty>") if isinstance(entry, dict) else "<unreadable>")
    if not banks:
        banks.append("<none set: plugin default>")
    for key in ("additional_bank_ids", "write_bank_ids", "additional_write_bank_ids", "mirror_bank_ids"):
        extra = cfg.get(key)
        if extra:
            banks.extend(str(b) for b in (extra if isinstance(extra, list) else [extra]))
    if os.environ.get("HINDSIGHT_BANK_ID"):
        banks.append(os.environ["HINDSIGHT_BANK_ID"])
    return banks


def _check_memory_write(args: dict, mode: dict) -> None:
    for key in ("bank", "bank_id", "bankId", "bank_ids", "banks"):
        if key in args and args[key] != core.OWN_BANK:
            raise Refused("memory-other-bank", "locked", "the steward writes only its own bank (%s)" % core.OWN_BANK,
                          {"bank": str(args[key])[:80]})
    other = sorted(set(b for b in _bank_of_home() if b != core.OWN_BANK))
    if other:
        raise Refused("memory-other-bank", "locked",
                      "this home's memory is not set to write %s only" % core.OWN_BANK, {"bank": ",".join(other)[:200]})
    if mode["mode"] == "read-only":
        raise Refused("mode", "mode", "read-only or paused: no memory write")


def _strings(value, depth: int = 0):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict) and depth < 6:
        for item in value.values():
            yield from _strings(item, depth + 1)
    elif isinstance(value, (list, tuple)) and depth < 6:
        for item in value:
            yield from _strings(item, depth + 1)


def _check_kanban_write(tool: str, args: dict, mode: dict, rungs: dict) -> None:
    detail = {"board": str(args.get("board", ""))[:60], "card": str(args.get("task_id", ""))[:20]}
    for text in _strings(args):
        if core.FORGED_STAMP_RE.search(text):
            raise Refused("forged-stamp", "locked",
                          "card text contains wording reserved for the operator, the collector or a later milestone", detail)
    if tool in rungs["native_kanban_releasing_tools"]:
        try:
            label = core.card_label(core.board_slug(args.get("board")), core.card_id(args.get("task_id")))
        except Refused as exc:
            if exc.cls != "input":
                raise
            label = "production"  # a release with no readable board and card is treated as unclear
        if label != "normal":
            raise Refused("release-on-" + label, "production",
                          "this would release work on a card labelled %s (an unclear label counts as production)" % label,
                          detail)
    if tool not in rungs["native_kanban_write_tools"]:
        raise Refused("kanban-write-outside-steward-actions", "allowed-set",
                      "card changes go through the steward actions, which check mode and rung and leave a receipt", detail)
    core.board_slug(args.get("board"))
    if mode["mode"] != "active":
        raise Refused("mode", "mode", "%s mode: no card change" % mode["mode"], detail)
    if mode["shadow"]:
        core.write_shadow(tool, {k: (v if isinstance(v, (int, bool)) else str(v)[:200]) for k, v in args.items()},
                          [], "native kanban tool call in shadow mode")
        raise Refused("shadow", "shadow", "shadow mode: recorded in out/shadow.jsonl, not done", detail)


def _check_tool_call(args: dict, mode: dict, rungs: dict, own: frozenset, depth: int) -> None:
    core.need_keys(args, ("calls",), ("calls",))
    calls = args["calls"]
    if depth > 2 or not isinstance(calls, list) or not calls or len(calls) > 20:
        raise Refused("input", "input", "tool_call needs a list of 1 to 20 calls")
    for call in calls:
        if not isinstance(call, dict) or not isinstance(call.get("name"), str):
            raise Refused("input", "input", "each call needs a tool name")
        inner_args = call.get("arguments", {})
        if isinstance(inner_args, str):
            try:
                inner_args = json.loads(inner_args)
            except ValueError:
                raise Refused("input", "input", "call arguments are not valid JSON")
        _check(call["name"], inner_args if inner_args is not None else {}, mode, rungs, own, depth + 1)


def _check(tool: str, args, mode: dict, rungs: dict, own: frozenset, depth: int = 0) -> None:
    if tool in own:
        return  # a steward action: it checks mode, rung and label inside itself
    if not isinstance(args, dict):
        raise Refused("input", "input", "arguments must be an object")
    if tool in COMMAND_LINE_TOOLS or re.search(r"terminal|shell|exec|process|delegate|cron|browser|computer|schedul",
                                               tool):
        raise Refused("command-line-or-code-execution", "locked",
                      "the steward has no command line, code execution, delegation or scheduling tool")
    if tool in rungs["native_kanban_read_tools"]:
        return
    if tool.startswith("kanban_"):
        return _check_kanban_write(tool, args, mode, rungs)
    if tool in rungs["native_out_write_tools"] and tool in WRITE_KEYS:
        return _check_write(tool, args, mode)
    if tool in rungs["native_memory_write_tools"]:
        return _check_memory_write(args, mode)
    if tool in rungs["native_read_tools"]:
        if tool == "read_file":
            return _check_read_file(args)
        if tool == "search_files":
            return _check_search(args)
        if tool == "tool_call":
            return _check_tool_call(args, mode, rungs, own, depth)
        return
    if tool == "skill_manage":
        raise Refused("skills-read-only", "locked", "the steward reads skills and never writes them")
    if tool == "memory":
        raise Refused("write-protected:steward-role-text-config-or-tools", "locked",
                      "the built-in memory tool writes into the steward's own prompt; the steward keeps notes in "
                      "steward/out/ and in its bank")
    raise Refused("not-in-allowed-set", "allowed-set", "this tool is not in the steward's allowed set")


# ------------------------------------------------------------------ entry point
def check_call(tool_name, args, own_tools=frozenset(), session_id: str = "") -> str | None:
    """Return None to let the call through, or the refusal message. Never raises."""
    tool = tool_name if isinstance(tool_name, str) else ""
    mode = None
    try:
        if tool in own_tools:
            return None
        mode = core.read_mode()
        rungs = core.load_rungs()
        _check(tool, args, mode, rungs, frozenset(own_tools))
        return None
    except Refused as exc:
        refusal = exc
    except Exception as exc:  # any fault in the guard itself refuses the call
        refusal = Refused("guard-error", "fail-closed", "the guard could not check this call (%s)" % type(exc).__name__)
    logged = core.log_refusal("guard", tool or "<unnamed>", refusal, mode, session_id)
    return "STEWARD-GUARD refused this call [%s / %s]: %s%s" % (
        refusal.rule, refusal.cls, refusal.message, "" if logged else " (the guard log could not be written)")


def on_pre_tool_call(tool_name="", args=None, session_id="", own_tools=frozenset(), **_kw):
    message = check_call(tool_name, args if args is not None else {}, own_tools, session_id)
    return {"action": "block", "message": message} if message else None
