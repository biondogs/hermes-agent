#!/usr/bin/env python3
"""Render the estate-steward Hermes-home files for one target (twin | live).

Rendered artifacts (under --out, default ci/estate-steward/profile/rendered/<target>/):

  config.yaml            the steward home's one-and-only profile config. The steward
                         is a Hermes home of its own (spike t_9b395c29 ruling): its
                         default profile IS the steward, so this is the home root
                         config, not a file under profiles/<name>/.
  hindsight/config.json  fixed memory bank hb-steward (spike item 4: per-run bank
                         selection does not work; one fixed bank per home).
  .env                   non-secret environment for the daemon. HERMES_WRITE_SAFE_ROOT
                         hard-blocks write_file/patch outside steward/out/ (Hermes core,
                         agent/file_safety.py). API keys are NEVER rendered here: the
                         live .env template references env names whose values the
                         go-live step provisions under the secret rules; the twin gets
                         placeholder values only.

Design source: ESTATE-REWORK-DESIGN-2026-11-26.md 3.1 (profile definition),
3.3-3.5 (behaviour: in SOUL, not here), contract v2 (state root = estate home).

Re-runnable: the output is deterministic; same target in, same bytes out.

Usage:  python3 render.py --target twin|live [--out DIR] [--print-diff twin live]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))

TOOLSETS = ["kanban", "file", "memory", "skills", "steward"]
DISABLED_TOOLSETS = [
    "terminal", "code_execution", "delegation", "cronjob", "clarify",
    "browser", "web", "vision", "image_gen", "tts", "todo", "session_search",
    "connections", "computer_use", "discord", "discord_admin",
    "feishu_doc", "feishu_drive", "context_engine",
    "onboarding", "project", "catalog", "desktop_ui", "bot_room",
]
# NOT here: "debugging" — a composite whose includes drag in the `file` toolset,
# so disabling it would subtract read_file/write_file from the session (twin
# proof run 3 caught exactly that). terminal/process_manage are disabled
# directly by the "terminal" entry.

TARGETS = {
    "twin": {
        "model_api": "http://mock-model:8080/v1",
        "model_key": "__TWIN_PLACEHOLDER__",
        "hindsight_api": "http://127.0.0.1:18888",       # spike stub recorder
        "hindsight_key": "__TWIN_PLACEHOLDER__",
        "write_env": {
            "HERMES_WRITE_SAFE_ROOT": "/opt/steward-home-test/estate/steward/out",
            "HERMES_KANBAN_HOME": "/opt/steward-home-test/estate",
        },
    },
    # identical to twin except the model endpoint: the scripted refusal proof needs
    # the step-sequenced spike mock (it walks a list of tool calls inside ONE turn,
    # which the last-user-message fixtures of the shared M0 mock cannot do). The
    # step mock runs inside the twin container on 18880. The one-line difference
    # is recorded in the proofs README; live uses ${STEWARD_LITELLM_API} in both
    # cases, so this variant never leaves the twin.
    "twin-steps": {
        "model_api": "http://127.0.0.1:18880/v1",
        "model_key": "__TWIN_PLACEHOLDER__",
        "hindsight_api": "http://127.0.0.1:18888",
        "hindsight_key": "__TWIN_PLACEHOLDER__",
        "write_env": {
            "HERMES_WRITE_SAFE_ROOT": "/opt/steward-home-test/estate/steward/out",
            "HERMES_KANBAN_HOME": "/opt/steward-home-test/estate",
        },
    },
    "live": {
        "model_api": "${STEWARD_LITELLM_API}",  # provisioned in the steward home .env at go-live
        "model_key": "${STEWARD_LITELLM_KEY}",
        "hindsight_api": "${STEWARD_HINDSIGHT_API}",
        "hindsight_key": "${STEWARD_HINDSIGHT_KEY}",
        "write_env": {
            # literal paths: .env values do not expand each other
            "HERMES_WRITE_SAFE_ROOT": "/home/arch/.hermes/steward/out",
            "HERMES_KANBAN_HOME": "/home/arch/.hermes",
        },
    },
}


def config_dict(target: str) -> dict:
    t = TARGETS[target]
    cfg = {
        "model": {
            "default": "glm53",                # sweeps (design 3.1)
            "provider": "litellm",
            "max_tokens": 65536,
            "context_length": 1000000,
            # Wire-level non-streaming for every target. The twin's shared M0 mock
            # (mock-model:8080) rejects streaming requests by design ("streaming not
            # supported by mock-model", proof runs 2026-11-27 17:44), and the step mock
            # answers both shapes. Hermes keys off `model.streaming` (agent_init:
            # "_disable_streaming seed"); `display.streaming` is display-only and does
            # not change the wire. Non-streaming is also the safer headless shape: a
            # -z sweep has no live reader, and the fallback route behaves identically.
            "streaming": False,
        },
        "providers": {
            "litellm": {
                "api": t["model_api"],
                "name": "LiteLLM",
                "api_key": t["model_key"],
                "transport": "chat_completions",
                "models": {
                    "glm53": {"context_length": 1000000},
                    # the decide model rides the same provider on the twin; on live the
                    # launcher passes --provider anthropic --model claude-opus-5-5
                    "claude-opus-5-5": {"context_length": 1000000},
                },
            },
        },
        "fallback_model": {                    # his ruling: paid -> glm53 (design 3.1)
            "provider": "litellm",
            "model": "glm53",
        },
        "agent": {
            "description": (
                "Estate steward (operator's stand-in, design ESTATE-REWORK 3.1): keeps every "
                "card accounted for, answers blocked questions only when a ledgered ruling "
                "covers them, fixes small things with a receipt, orders larger changes through "
                "the veto window, reports. Never: command line, code execution, writes outside "
                "steward/out, secrets, production, the LiteLLM config, editing its own limits, "
                "recording an action as the operator's."
            ),
            "max_turns": 40,
            "disabled_toolsets": DISABLED_TOOLSETS,
        },
        "toolsets": TOOLSETS,
        "platform_toolsets": {"cli": TOOLSETS},   # -z one-shots are cli sessions
        "memory": {
            "provider": "hindsight",
            "memory_enabled": False,      # no builtin notes file: the bank is for recall
            "user_profile_enabled": False,
        },
        "plugins": {"enabled": ["steward-tools", "hindsight"]},
        "approvals": {
            # 'deny' is NOT a valid approvals.mode (falls back to manual with a
            # warning). The steward is headless: every unattended surface must
            # fail closed instead of waiting out a 300 s prompt.
            "mode": "manual",
            "cron_mode": "deny",
            "single_query_mode": "deny",
            "unattended_mode": "deny",
            "deny": [
                "*aistack/litellm/config.yaml*",
                "*.env*",
                "*secrets*",
                "*--no-verify*",
                "*hookspath*",
                "*sudo*",
                "*su *",
            ],
        },
        "kanban": {
            "dispatch_in_gateway": False,  # the estate's dispatcher owns the boards
            "board": "",                   # no board pin: every board, named per call
        },
    }
    return cfg


def hindsight_dict(target: str) -> dict:
    t = TARGETS[target]
    return {
        "mode": "local_external",
        "apiKey": t["hindsight_key"],
        "api_url": t["hindsight_api"],
        "bank_id": "hb-steward",
        "banks": {"hermes": {"bankId": "hb-steward", "budget": "mid", "enabled": True}},
        "recall_budget": "mid",
        "retain_tags": None,
    }


def env_dict(target: str) -> dict:
    return dict(TARGETS[target]["write_env"])


def render(target: str, out_dir: str) -> dict:
    out = {}
    cfg = config_dict(target)
    hcfg = hindsight_dict(target)
    env = env_dict(target)

    config_yaml = yaml.safe_dump(cfg, sort_keys=False, default_flow_style=False, width=100)
    env_text = "".join(f"{k}={v}\n" for k, v in sorted(env.items()))

    hcfg_clean = {k: v for k, v in hcfg.items() if v is not None}

    os.makedirs(os.path.join(out_dir, "hindsight"), exist_ok=True)
    paths = {
        "config.yaml": (config_yaml, None),
        "hindsight/config.json": (json.dumps(hcfg_clean, indent=2) + "\n", "json"),
        ".env": (env_text, None),
    }
    checksums = {}
    for rel, (text, kind) in paths.items():
        p = os.path.join(out_dir, rel)
        with open(p, "w") as fh:
            fh.write(text)
        checksums[rel] = hashlib.sha256(text.encode()).hexdigest()
        out[rel] = p
    with open(os.path.join(out_dir, "CHECKSUMS.txt"), "w") as fh:
        for rel in sorted(checksums):
            fh.write(f"{checksums[rel]}  {rel}\n")
    out["checksums"] = checksums
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True, choices=sorted(TARGETS))
    ap.add_argument("--out", default=None)
    ap.add_argument("--print-diff", nargs=2, metavar=("A", "B"), default=None)
    args = ap.parse_args()
    out = args.out or os.path.join(HERE, "rendered", args.target)
    if args.print_diff:
        import difflib
        a = yaml.safe_dump(config_dict(args.print_diff[0]), sort_keys=False)
        b = yaml.safe_dump(config_dict(args.print_diff[1]), sort_keys=False)
        sys.stdout.writelines(difflib.unified_diff(
            a.splitlines(True), b.splitlines(True),
            fromfile=f"config[{args.print_diff[0]}]", tofile=f"config[{args.print_diff[1]}]"))
        return 0
    result = render(args.target, out)
    for rel, p in sorted(result.items()):
        if rel == "checksums":
            continue
        print(f"wrote {p}")
    for rel, sha in sorted(result["checksums"].items()):
        print(f"  {sha[:16]}…  {rel}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
