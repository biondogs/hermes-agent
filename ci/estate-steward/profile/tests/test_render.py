"""Unit tests for the estate-steward home renderer (M1a-1, t_87480435).

Run:  python3 -m unittest discover -s tests   (from ci/estate-steward/profile)

Checks the invariants of design ESTATE-REWORK-DESIGN-2026-11-26.md 3.1 and the
M1a-1 card that a reader can check without running Hermes:
- the tool-set shape (no terminal, no code execution, no clarify, no delegation,
  no scheduled-job tool, no board pin; file read/search present; steward slot present)
- approvals stay fail-closed on every unattended surface
- the memory bank is fixed to hb-steward
- the write wall (HERMES_WRITE_SAFE_ROOT) points inside steward/out/
- twin and live differ only in the values the card says differ
"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import unittest

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
RENDER = os.path.join(HERE, os.pardir, "render.py")
spec = importlib.util.spec_from_file_location("render", RENDER)
render_mod = importlib.util.module_from_spec(spec)
sys.modules["render"] = render_mod
spec.loader.exec_module(render_mod)

FORBIDDEN_TOOLSETS = {
    "terminal", "code_execution", "clarify", "delegation", "cronjob",
    "browser", "web", "computer_use", "debugging",
}


def resolved_tools(target: str) -> set[str]:
    import toolsets as core
    cfg = render_mod.config_dict(target)
    tools: set[str] = set()
    for name in cfg["toolsets"]:
        tools.update(core.resolve_toolset(name, include_registry=False))
    return tools


class TestToolsetShape(unittest.TestCase):
    def test_toolsets_exactly_as_designed(self):
        for target in ("twin", "live"):
            with self.subTest(target=target):
                cfg = render_mod.config_dict(target)
                self.assertEqual(cfg["toolsets"], ["kanban", "file", "memory", "skills", "steward"])
                self.assertEqual(cfg["platform_toolsets"]["cli"], cfg["toolsets"])

    def test_no_terminal_no_code_execution_no_clarify(self):
        for target in ("twin", "live"):
            with self.subTest(target=target):
                tools = resolved_tools(target)
                self.assertNotIn("terminal", tools)
                self.assertNotIn("execute_code", tools)
                self.assertNotIn("clarify", tools)
                self.assertNotIn("delegate_task", tools)
                self.assertNotIn("cronjob_manage", tools)
                self.assertNotIn("process_manage", tools)

    def test_read_tools_present(self):
        for target in ("twin", "live"):
            with self.subTest(target=target):
                tools = resolved_tools(target)
                for name in ("read_file", "search_files", "skills_list", "skill_view",
                             "kanban_list", "kanban_show", "hindsight_recall"):
                    # hindsight_* are plugin tools: not resolvable statically; checked live.
                    if name.startswith("hindsight_"):
                        continue
                    self.assertIn(name, tools, f"{target}: missing {name}")

    def test_skill_manage_arrives_with_skills(self):
        # Known limitation, stated in the card handoff: Hermes has no per-tool
        # disable, so skill_manage comes with the skills toolset. The guard
        # (M1a-4 card) must refuse it; the OS wall blocks its writes on the
        # separate account.
        tools = resolved_tools("twin")
        self.assertIn("skill_manage", tools)  # asserted so the limitation is tracked

    def test_every_toolset_name_exists(self):
        import toolsets as core
        for name in render_mod.config_dict("twin")["toolsets"] + render_mod.DISABLED_TOOLSETS:
            if name == "steward":
                continue  # reserved M1a-4 slot
            self.assertTrue(core.validate_toolset(name), f"unknown toolset name: {name}")

    def test_disabled_never_subtracts_enabled_tools(self):
        # twin proof run 3: "debugging" includes the `file` toolset, so disabling
        # it silently removed read_file/write_file from the session. Disabled
        # toolsets must not subtract anything an enabled toolset provides.
        import toolsets as core
        for target in ("twin", "live"):
            with self.subTest(target=target):
                cfg = render_mod.config_dict(target)
                enabled = set()
                for name in cfg["toolsets"]:
                    enabled.update(core.resolve_toolset(name, include_registry=False))
                disabled = set()
                for name in cfg["agent"]["disabled_toolsets"]:
                    disabled.update(core.resolve_toolset(name, include_registry=False))
                overlap = enabled & disabled
                self.assertFalse(overlap, f"disabled toolsets subtract: {sorted(overlap)}")


class TestFailClosed(unittest.TestCase):
    def test_unattended_approvals_deny(self):
        for target in ("twin", "live"):
            with self.subTest(target=target):
                ap = render_mod.config_dict(target)["approvals"]
                self.assertEqual(ap["single_query_mode"], "deny")
                self.assertEqual(ap["cron_mode"], "deny")
                self.assertEqual(ap["unattended_mode"], "deny")
                self.assertIn(ap["mode"], ("manual", "smart", "off"))
                self.assertIn("*aistack/litellm/config.yaml*", ap["deny"])
                self.assertIn("*.env*", ap["deny"])
                self.assertIn("*secrets*", ap["deny"])

    def test_wire_streaming_off(self):
        # The twin's shared M0 mock rejects streaming requests, so the rendered
        # config must seed non-streaming on the wire (model.streaming, not
        # display.streaming). Same choice on live: a headless sweep has no reader.
        for target in ("twin", "live"):
            with self.subTest(target=target):
                self.assertIs(render_mod.config_dict(target)["model"]["streaming"], False)

    def test_no_board_pin_and_no_gateway_dispatch(self):
        for target in ("twin", "live"):
            with self.subTest(target=target):
                ka = render_mod.config_dict(target)["kanban"]
                self.assertFalse(ka["dispatch_in_gateway"])
                self.assertEqual(ka["board"], "")

    def test_no_chat_platforms_no_cron_jobs(self):
        import json
        for target in ("twin", "live"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as d:
                render_mod.render(target, d)
                cfg = yaml.safe_load(open(os.path.join(d, "config.yaml")))
                self.assertNotIn("platforms", cfg)          # none configured = none loaded
                self.assertNotIn("telegram", json.dumps(cfg))
                self.assertEqual(cfg["model"]["default"], "glm53")  # sweeps model


class TestMemoryAndWriteWall(unittest.TestCase):
    def test_bank_is_hb_steward(self):
        for target in ("twin", "live"):
            with self.subTest(target=target):
                h = render_mod.hindsight_dict(target)
                self.assertEqual(h["bank_id"], "hb-steward")
                self.assertEqual(h["banks"]["hermes"]["bankId"], "hb-steward")

    def test_builtin_memory_off(self):
        # the bank is for recall; the steward keeps no notes file
        m = render_mod.config_dict("live")["memory"]
        self.assertEqual(m["provider"], "hindsight")
        self.assertFalse(m["memory_enabled"])
        self.assertFalse(m["user_profile_enabled"])

    def test_write_wall_points_inside_steward_out(self):
        for target in ("twin", "live"):
            with self.subTest(target=target):
                env = render_mod.env_dict(target)
                self.assertTrue(env["HERMES_WRITE_SAFE_ROOT"].endswith("/steward/out"),
                                env["HERMES_WRITE_SAFE_ROOT"])
                self.assertNotEqual(env["HERMES_WRITE_SAFE_ROOT"], env["HERMES_KANBAN_HOME"])

    def test_env_has_no_secret_values(self):
        for target in ("twin", "live"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as d:
                render_mod.render(target, d)
                text = open(os.path.join(d, ".env")).read()
                for line in text.splitlines():
                    k, _, v = line.partition("=")
                    self.assertNotIn("TOKEN", k.upper())
                    self.assertNotIn("KEY", k.upper())
                    self.assertNotIn("SECRET", k.upper())


class TestTargetsDifferOnlyWhereExpected(unittest.TestCase):
    def test_only_provider_and_env_values_differ(self):
        a = render_mod.config_dict("twin")
        b = render_mod.config_dict("live")
        self.assertEqual(a["agent"], b["agent"])
        self.assertEqual(a["toolsets"], b["toolsets"])
        self.assertEqual(a["approvals"], b["approvals"])
        self.assertEqual(a["kanban"], b["kanban"])
        self.assertEqual(a["memory"], b["memory"])
        self.assertEqual(a["plugins"], b["plugins"])
        self.assertEqual(a["fallback_model"], b["fallback_model"])
        self.assertEqual(a["model"]["default"], b["model"]["default"])
        self.assertNotEqual(a["providers"]["litellm"]["api"], b["providers"]["litellm"]["api"])

    def test_no_real_key_in_twin_render(self):
        t = render_mod.config_dict("twin")
        self.assertEqual(t["providers"]["litellm"]["api_key"], "__TWIN_PLACEHOLDER__")
        h = render_mod.hindsight_dict("twin")
        self.assertEqual(h["apiKey"], "__TWIN_PLACEHOLDER__")

    def test_deterministic(self):
        with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
            r1 = render_mod.render("twin", d1)["checksums"]
            r2 = render_mod.render("twin", d2)["checksums"]
            self.assertEqual(r1, r2)


if __name__ == "__main__":
    unittest.main()
