"""remoteexec plugin — RX-2b Hermes tool verbs."""
from __future__ import annotations


def register(ctx):
    try:
        from .tools import handle_remote_exec, handle_remote_file, handle_remote_ctx, handle_remote_shell
    except ImportError:
        from plugins.remoteexec.tools import handle_remote_exec, handle_remote_file, handle_remote_ctx, handle_remote_shell

    ctx.register_tool(
        name="remote_exec",
        toolset="remoteexec",
        description="Execute argv on remote host via typed executor (no shell). Returns {exit, stdout, stderr, signal, timed_out}.",
        schema={
            "type": "object",
            "properties": {
                "host": {"type": "string", "description": "Target host (must be in reach map)"},
                "argv": {"type": "array", "items": {"type": "string"}, "description": "argv to execve (byte-exact, no shell)"},
                "stdin": {"type": "string", "description": "Optional stdin bytes (script via interpreter stdin)"},
                "cwd": {"type": "string", "description": "Remote cwd"},
                "env": {"type": "object", "description": "Env overlay"},
                "timeout": {"type": "number", "description": "Timeout in seconds (default 120)"},
                "session_id": {"type": "string", "description": "Session id for cwd/env persistence"},
            },
            "required": ["host", "argv"],
        },
        handler=handle_remote_exec,
    )

    ctx.register_tool(
        name="remote_file",
        toolset="remoteexec",
        description="Put/get/stat remote files with sha256 verification (atomic put).",
        schema={
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "action": {"type": "string", "enum": ["put", "get", "stat", "list"], "description": "put|get|stat|list"},
                "path": {"type": "string", "description": "Remote path"},
                "content": {"type": "string", "description": "Content for put"},
                "local_path": {"type": "string", "description": "Local path for put/get"},
                "mode": {"type": "integer", "description": "File mode (e.g. 420 for 0o644)"},
                "mkdir": {"type": "boolean", "description": "Create parent dirs"},
            },
            "required": ["host", "action", "path"],
        },
        handler=handle_remote_file,
    )

    ctx.register_tool(
        name="remote_ctx",
        toolset="remoteexec",
        description="Manage remote session context: open/close/cd/setenv/unsetenv/show — cwd/env persistence (feels local).",
        schema={
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "action": {"type": "string", "enum": ["open", "close", "cd", "setenv", "unsetenv", "show", "probe"]},
                "session_id": {"type": "string"},
                "cwd": {"type": "string"},
                "env": {"type": "object"},
                "key": {"type": "string"},
                "value": {"type": "string"},
            },
            "required": ["host", "action"],
        },
        handler=handle_remote_ctx,
    )

    ctx.register_tool(
        name="remote_shell",
        toolset="remoteexec",
        description="Explicit shell escape hatch — runs script via interpreter (bash/sh/python3). Audited shell=true. Use only when argv cannot express the operation.",
        schema={
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "script": {"type": "string", "description": "Shell script body"},
                "interpreter": {"type": "string", "enum": ["bash", "sh", "python3"], "description": "Interpreter (default bash)"},
                "cwd": {"type": "string"},
                "env": {"type": "object"},
                "timeout": {"type": "number"},
            },
            "required": ["host", "script"],
        },
        handler=handle_remote_shell,
    )
    # N1: design §5.3 names it remote_script; implementation shipped as remote_shell.
    # Both names resolve to the same handler so pilot consumers can bind to either.
    ctx.register_tool(
        name="remote_script",
        toolset="remoteexec",
        description="Alias for remote_shell — explicit shell escape hatch (design §5.3 name).",
        schema={
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "script": {"type": "string", "description": "Shell script body"},
                "interpreter": {"type": "string", "enum": ["bash", "sh", "python3"], "description": "Interpreter (default bash)"},
                "cwd": {"type": "string"},
                "env": {"type": "object"},
                "timeout": {"type": "number"},
            },
            "required": ["host", "script"],
        },
        handler=handle_remote_shell,
    )
