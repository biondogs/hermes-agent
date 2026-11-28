"""steward-tools: the estate steward's fixed actions and its guard (ESTATE-REWORK M1a-4).

Registers ten typed actions in the ``steward`` toolset and one ``pre_tool_call`` hook.
The three sibling modules are loaded by file path, so the plugin does not depend on how
Hermes names the plugin package or on ``sys.path``.
"""
import importlib.util
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    if name in sys.modules and getattr(sys.modules[name], "__file__", None) == os.path.join(_HERE, name + ".py"):
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, os.path.join(_HERE, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


core = _load("steward_tools_core")
guard = _load("steward_tools_guard")
actions = _load("steward_tools_actions")

OWN_TOOLS = frozenset(actions.ACTIONS)


def _handler(name):
    def handle(args=None, **kw):
        return actions.call(name, args, kw.get("session_id", ""))
    return handle


def on_pre_tool_call(tool_name="", args=None, session_id="", **kw):
    return guard.on_pre_tool_call(tool_name=tool_name, args=args, session_id=session_id, own_tools=OWN_TOOLS)


def register(ctx):
    for name, (_fn, schema) in actions.ACTIONS.items():
        ctx.register_tool(name=name, toolset="steward", schema=schema, handler=_handler(name))
    ctx.register_hook("pre_tool_call", on_pre_tool_call)
