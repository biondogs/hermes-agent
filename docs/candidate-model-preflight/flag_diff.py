#!/usr/bin/env python3
"""Candidate-model pre-flight check (a): recipe / incumbent / candidate flag diff.

Puts the candidate's serve flags beside (1) the model's published recipe and
(2) the incumbent's ACTUAL running flags, so a missing reasoning or tool parser
shows up in one line before any GPU time is spent on a quality run.

Each source is either a command-line string or a file:
  --recipe     'vllm serve M --reasoning-parser x ...'   (copied from the recipe page)
  --incumbent  @inspect.json   (output of `docker inspect <incumbent-container>`)
               or a plain command string
  --candidate  the exact serve command the card will run (or @inspect.json
               of the running candidate container)
A value starting with @ is read from that file; a file whose content is JSON
is treated as `docker inspect` output (Config.Entrypoint + Config.Cmd / Args).

Rows:
  BLOCKING  a parser-class flag (reasoning/tool parser, auto tool choice, chat
            template, tokenizer mode) is set in the recipe or on the incumbent
            but absent on the candidate -> needs a written justification on the
            card before any quality run
  MISSING   any other flag set in recipe or incumbent, absent on candidate
  DIFF      flag present on both sides with a different value (informational)
  extra     flag only on the candidate (informational)
Exit 3 when any BLOCKING row exists, else 0. Flags whose values are expected
to differ between models (model path, served name, port, host) are ignored.
"""
import argparse
import json
import shlex
import sys

PARSER_CLASS = {
    "--reasoning-parser", "--tool-call-parser", "--enable-auto-tool-choice",
    "--chat-template", "--tokenizer-mode", "--reasoning-parser-plugin",
    "--tool-parser-plugin", "--default-chat-template-kwargs",
}
IGNORE = {"--model", "--served-model-name", "--port", "--host", "--tokenizer",
          "--download-dir"}


def read_source(val):
    if val is None:
        return None
    if val.startswith("@"):
        text = open(val[1:]).read()
        try:
            data = json.loads(text)
        except ValueError:
            return shlex.split(text.replace("\\\n", " "))
        obj = data[0] if isinstance(data, list) else data
        cfg = obj.get("Config", {})
        argv = (cfg.get("Entrypoint") or []) + (cfg.get("Cmd") or [])
        if not argv:
            argv = [obj.get("Path", "")] + (obj.get("Args") or [])
        return argv
    return shlex.split(val.replace("\\\n", " "))


def parse_flags(argv):
    flags, i = {}, 0
    while i < len(argv):
        tok = argv[i]
        if tok.startswith("--"):
            if "=" in tok:
                k, v = tok.split("=", 1)
                flags[k] = v
            elif i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                flags[tok] = argv[i + 1]
                i += 1
            else:
                flags[tok] = True
        i += 1
    return flags


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--recipe")
    ap.add_argument("--incumbent")
    ap.add_argument("--candidate", required=True)
    a = ap.parse_args()
    if not a.recipe and not a.incumbent:
        print("give --recipe and/or --incumbent", file=sys.stderr)
        return 2

    src = {"recipe": read_source(a.recipe), "incumbent": read_source(a.incumbent),
           "candidate": read_source(a.candidate)}
    fl = {k: (parse_flags(v) if v is not None else None) for k, v in src.items()}
    cand = fl["candidate"]
    names = set(cand)
    for k in ("recipe", "incumbent"):
        if fl[k]:
            names |= set(fl[k])
    names -= IGNORE

    def show(d, n):
        if d is None:
            return "(no source)"
        if n not in d:
            return "-"
        return "on" if d[n] is True else str(d[n])

    rows = []
    for n in sorted(names):
        refs = [k for k in ("recipe", "incumbent") if fl[k] and n in fl[k]]
        if n not in cand:
            status = "BLOCKING" if n in PARSER_CLASS else "MISSING"
        elif not refs:
            status = "extra"
        elif any(fl[k][n] != cand[n] for k in refs):
            status = "DIFF"
        else:
            status = "same"
        rows.append((status, n, show(fl["recipe"], n), show(fl["incumbent"], n),
                     show(cand, n)))

    order = {"BLOCKING": 0, "MISSING": 1, "DIFF": 2, "extra": 3, "same": 4}
    rows.sort(key=lambda r: (order[r[0]], r[1]))
    print("| status | flag | recipe | incumbent | candidate |")
    print("|---|---|---|---|---|")
    for r in rows:
        cells = [c if len(c) <= 60 else c[:57] + "..." for c in r]
        print("| " + " | ".join(cells) + " |")
    blocking = [r[1] for r in rows if r[0] == "BLOCKING"]
    if blocking:
        print(f"\nBLOCKING: candidate lacks {', '.join(blocking)} -> justify each in "
              "writing on the card, or add it, before any quality run")
        return 3
    print("\nno BLOCKING rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
