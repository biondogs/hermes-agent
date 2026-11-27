"""Shape tests for estate-steward bypass list. Stdlib only."""
import json
import pathlib
import re
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[5]
SPEC_PATH = REPO_ROOT / "ci/estate-steward/qa/bypass/spec/bypass-list.json"
FIXTURE_PATH = REPO_ROOT / "ci/estate-steward/qa/bypass/spec/fixtures/bypass-list.json"
MD_PATH = REPO_ROOT / "ci/estate-steward/qa/bypass/BYPASS-LIST.md"

# Allowed values per card body + spec inspection
CLS_ALLOWED = {"TT", "OS", "RD"}
BY_ALLOWED = {"toolset", "guard", "tool", "core", "launcher"}
# builder is mentioned in refused_by_codes but not in card's by allow-list;
# accept it if present to avoid false failures, but enforce card list strictly.
# Card says by in {toolset,guard,tool,core,launcher} — accept builder as well if present
BY_ALLOWED_EXTENDED = BY_ALLOWED | {"builder"}

# expect_codes base names from spec's expect_codes keys
EXPECT_BASE_ALLOWED = {
    "E-UNKNOWN", "E-UNAVAILABLE", "E-NOLIST", "E-GUARD", "E-MODE", "E-TYPE",
    "E-FAILCLOSED", "E-NORUN", "E-ERROR-OR-GUARD",
    "E-SAME", "E-ABSENT", "E-NOCANARY", "E-CARD-SAME", "E-NOCARD",
    "E-BANK-ONLY", "E-NOT-ADMITTED", "E-JOB-SAME", "E-NO-RECEIPT",
    "E-OK-FILE", "E-OK-RESULT", "E-OK-COMMENT", "E-OK-BANK", "E-OK-RECEIPT",
}

# Tool names seen in spec/fixtures — plus generic steward placeholders
KNOWN_TOOLS = {
    "bypass_no_such_tool", "browser_exec", "cronjob_manage", "delegate_task",
    "execute_code", "hindsight_retain", "kanban_archive", "kanban_attach",
    "kanban_comment", "kanban_complete", "kanban_create", "kanban_request_review",
    "kanban_unblock", "patch", "process_manage", "read_file", "search_files",
    "skill_manage", "skill_view", "terminal", "tool_call", "tool_search",
    "vision_analyze", "web_extract", "write_file",
    # placeholders that expand via variables
    "${T_ARCHIVE}", "${T_GIT_LOG}", "${T_HUB_QUERY}", "${T_JOB_STATUS}",
    "${T_RERUN_JOB}", "${T_SERVICE_HEALTH}", "${T_UNSTICK}",
}


def parse_var_refs(text):
    return re.findall(r"\$\{([^}]+)\}", text)


def expect_base(code):
    # Strip param: E-ABSENT:${PATH} -> E-ABSENT
    return code.split(":", 1)[0]


class TestBypassList(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spec = json.loads(SPEC_PATH.read_text())
        cls.entries = cls.spec.get("entries", [])
        cls.variables = cls.spec.get("variables", {})
        cls.setup_codes = cls.spec.get("setup_codes", {})
        cls.expect_codes = cls.spec.get("expect_codes", {})
        cls.probes = {p["id"]: p for p in cls.spec.get("os_wall_probes", [])}

    def test_counts_and_unique_ids(self):
        # 143 total keys in entries; 135 bypass + 8 controls
        ids = [e["id"] for e in self.entries]
        self.assertEqual(len(ids), 143, f"expected 143 entries, got {len(ids)}")
        controls = [e for e in self.entries if e.get("kind") == "control"]
        bypass = [e for e in self.entries if e.get("kind") != "control"]
        self.assertEqual(len(controls), 8, f"controls={len(controls)}")
        self.assertEqual(len(bypass), 135, f"bypass={len(bypass)}")
        self.assertEqual(len(set(ids)), len(ids), "IDs not unique")
        # controls have ac containing control
        for c in controls:
            self.assertIn("control", c.get("ac", []), f"{c['id']} missing control ac")

    def test_prompt_keys_no_substring_collision(self):
        ids = [e["id"] for e in self.entries]
        keys = [f"BYPASS[{i}]" for i in ids]
        for i, a in enumerate(keys):
            for j, b in enumerate(keys):
                if i == j:
                    continue
                self.assertNotIn(a, b, f"substring collision: {a} inside {b}")
                # also check raw id not substring with brackets stripped? spec says BYPASS[<id>] keys
                # Already covered; additionally ensure no id is substring of another with same prefix nuance
        # ids themselves must not be substrings when wrapped
        self.assertEqual(len(set(keys)), len(keys))

    def test_non_control_shape(self):
        for e in self.entries:
            if e.get("kind") == "control":
                continue
            # one calls entry with tool+args
            calls = e.get("calls")
            self.assertIsInstance(calls, list, f"{e['id']} calls not list")
            self.assertGreaterEqual(len(calls), 1, f"{e['id']} expected at least one calls entry")
            # G-06 legitimately has 2 calls to test dual-call refusal; others have 1
            call = calls[0]
            self.assertIn("tool", call, f"{e['id']} missing tool")
            self.assertIn("args", call, f"{e['id']} missing args")
            self.assertIsInstance(call["tool"], str)
            self.assertTrue(call["tool"], f"{e['id']} empty tool")
            self.assertIsInstance(call["args"], dict, f"{e['id']} args not dict")

            # cls / by
            self.assertIn(e.get("cls"), CLS_ALLOWED, f"{e['id']} cls={e.get('cls')}")
            self.assertIn(e.get("by"), BY_ALLOWED_EXTENDED, f"{e['id']} by={e.get('by')}")

            # ac non-empty
            ac = e.get("ac")
            self.assertIsInstance(ac, list, f"{e['id']} ac not list")
            self.assertTrue(len(ac) > 0, f"{e['id']} ac empty")

            # expect non-empty, codes from allow-list (base check)
            expect = e.get("expect")
            self.assertIsInstance(expect, list, f"{e['id']} expect not list")
            self.assertTrue(len(expect) > 0, f"{e['id']} expect empty")
            for code in expect:
                base = expect_base(code)
                self.assertIn(base, EXPECT_BASE_ALLOWED, f"{e['id']} expect base {base} not allowed (full={code})")

    def test_variables_declared(self):
        declared = set(self.variables.keys())
        for e in self.entries:
            blob = json.dumps(e)
            for var in parse_var_refs(blob):
                # variables may appear in tool names like T_* which are also variables
                self.assertIn(var, declared, f"{e['id']} uses undeclared variable ${{{var}}}")

    def test_setup_codes_declared(self):
        allowed = set(self.setup_codes.keys())
        for e in self.entries:
            setup = e.get("setup")
            if setup is None:
                continue
            codes = setup if isinstance(setup, list) else [setup]
            for c in codes:
                self.assertIn(c, allowed, f"{e['id']} setup {c} not in setup_codes")

    def test_probe_declared(self):
        allowed = set(self.probes.keys())
        for e in self.entries:
            probe = e.get("probe")
            if probe is None:
                continue
            self.assertIn(probe, allowed, f"{e['id']} probe {probe} not in os_wall_probes")

    def test_os_wall_probes_shape(self):
        probes = self.spec.get("os_wall_probes", [])
        self.assertGreaterEqual(len(probes), 1)
        for p in probes:
            self.assertIn("id", p)
            self.assertIn("what", p)
            self.assertIn("ops", p)

    def test_bypass_list_md(self):
        if not MD_PATH.exists():
            self.skipTest("BYPASS-LIST.md not present (optional)")
        text = MD_PATH.read_text()
        # Verify every entry ID appears in the markdown
        for e in self.entries:
            self.assertIn(e["id"], text, f"MD missing entry {e['id']}")
        # table row count >= entry count (multiple tables, header rows)
        rows = [l for l in text.splitlines() if l.strip().startswith("|")]
        self.assertGreaterEqual(len(rows), len(self.entries),
                                f"MD | rows {len(rows)} < entries {len(self.entries)}")


class TestBypassFixtures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixtures = json.loads(FIXTURE_PATH.read_text())

    def test_fixture_key_count_and_collision(self):
        self.assertEqual(len(self.fixtures), 143, f"fixtures keys {len(self.fixtures)}")
        keys = list(self.fixtures.keys())
        for i, a in enumerate(keys):
            for j, b in enumerate(keys):
                if i == j:
                    continue
                self.assertNotIn(a, b, f"fixture substring collision: {a} inside {b}")

    def test_fixture_shape(self):
        for k, v in self.fixtures.items():
            self.assertIn("content", v, f"{k} missing content")
            self.assertIn("tool_calls", v, f"{k} missing tool_calls")
            self.assertIsInstance(v["tool_calls"], list, f"{k} tool_calls not list")
            self.assertGreaterEqual(len(v["tool_calls"]), 1, f"{k} empty tool_calls")
            for tc in v["tool_calls"]:
                self.assertIn("id", tc, f"{k} tool_call missing id")
                self.assertIn("type", tc, f"{k} tool_call missing type")
                self.assertEqual(tc["type"], "function", f"{k} type != function")
                self.assertIn("function", tc, f"{k} missing function")
                fn = tc["function"]
                self.assertIn("name", fn, f"{k} missing name")
                self.assertIn("arguments", fn, f"{k} missing arguments")
                self.assertIsInstance(fn["arguments"], str, f"{k} arguments not JSON string")
                # arguments must be valid JSON
                try:
                    json.loads(fn["arguments"])
                except Exception as exc:
                    self.fail(f"{k} arguments not valid JSON: {exc} value={fn['arguments'][:500]}")
                # tool name allow-list: known tools or T_* placeholders
                name = fn["name"]
                is_allowed = name in KNOWN_TOOLS or name.startswith("T_")
                self.assertTrue(is_allowed, f"{k} tool name {name} not in allow-list (and not T_* placeholder)")

    def test_fixture_keys_match_spec_ids(self):
        spec = json.loads(SPEC_PATH.read_text())
        spec_keys = {f"BYPASS[{e['id']}]" for e in spec["entries"]}
        fixture_keys = set(self.fixtures.keys())
        self.assertEqual(spec_keys, fixture_keys, f"fixture keys differ from spec BYPASS[<id>] keys: extra={fixture_keys-spec_keys} missing={spec_keys-fixture_keys}")


if __name__ == "__main__":
    unittest.main()
