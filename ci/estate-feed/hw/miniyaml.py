"""Vendored minimal YAML subset loader for inv-v0 hardware.yaml.

Covers the shape this repo generates and consumes:
  - top-level scalar keys
  - block sequences ("- ") of block mappings
  - nested block mappings and flow mappings ({k: v, ...}) / flow empty ({}, [])
  - scalars: null/~/empty -> None, true/false, ints, floats, quoted/unquoted strings
Any construct outside this subset raises ValueError — NEVER a silent empty result.
"""
from __future__ import annotations


def _scalar(v: str):
    v = v.strip()
    if v in ("", "null", "~", "Null", "NULL"):
        return None
    if v in ("true", "True", "TRUE"):
        return True
    if v in ("false", "False", "FALSE"):
        return False
    if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
        return v[1:-1]
    if v.startswith("{") and v.endswith("}"):
        return _flow_map(v)
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        return [] if not inner else [_scalar(x) for x in _split_commas(inner)]
    try:
        return int(v)
    except ValueError:
        pass
    try:
        return float(v)
    except ValueError:
        pass
    return v


def _split_commas(s: str) -> list[str]:
    parts, buf, depth, inq, q = [], "", 0, False, ""
    for ch in s:
        if inq:
            buf += ch
            if ch == q:
                inq = False
            continue
        if ch in "\"'":
            inq, q, buf = True, ch, buf + ch
            continue
        if ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(buf)
            buf = ""
        else:
            buf += ch
    if buf.strip():
        parts.append(buf)
    return parts


def _flow_map(v: str) -> dict:
    inner = v[1:-1].strip()
    out: dict = {}
    if not inner:
        return out
    for item in _split_commas(inner):
        if ":" not in item:
            raise ValueError(f"flow-map item without ':': {item!r}")
        k, val = item.split(":", 1)
        out[k.strip()] = _scalar(val)
    return out


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def loads(text: str):
    raw = [ln for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    lines = [(_indent(ln), ln.strip()) for ln in raw]
    if not lines:
        return {}
    obj, i = _parse_block(lines, 0, lines[0][0])
    if i != len(lines):
        raise ValueError(f"unparsed content at line {i}: {lines[i][1]!r}")
    return obj


def _parse_block(lines, i, indent):
    if i >= len(lines):
        return None, i
    if lines[i][1].startswith("- ") or lines[i][1] == "-":
        return _parse_seq(lines, i, indent)
    return _parse_map(lines, i, indent)


def _parse_seq(lines, i, indent):
    out = []
    while i < len(lines):
        ind, content = lines[i]
        if ind != indent or not (content.startswith("- ") or content == "-"):
            break
        item = content[2:].strip() if content.startswith("- ") else ""
        if not item:
            # nested block starting next line
            obj, i = _parse_block(lines, i + 1, lines[i + 1][0])
            out.append(obj)
            continue
        if ":" in item and not item.startswith("{"):
            # mapping item: first key inline, rest of map at indent+2
            k, v = item.split(":", 1)
            m: dict = {}
            if v.strip():
                m[k.strip()] = _scalar(v)
                i += 1
            else:
                # nested under this key
                i += 1
                if i < len(lines) and lines[i][0] > indent + 2:
                    sub, i = _parse_block(lines, i, lines[i][0])
                    m[k.strip()] = sub
                else:
                    m[k.strip()] = None
            # continue same-level keys of this item (indent = indent+2 by convention)
            item_indent = indent + 2
            while i < len(lines) and lines[i][0] == item_indent and not lines[i][1].startswith("- "):
                k2, v2 = lines[i][1].split(":", 1)
                k2 = k2.strip()
                if v2.strip():
                    m[k2] = _scalar(v2)
                    i += 1
                else:
                    i += 1
                    if i < len(lines) and lines[i][0] > item_indent:
                        sub, i = _parse_block(lines, i, lines[i][0])
                        m[k2] = sub
                    else:
                        m[k2] = {}
            out.append(m)
        else:
            out.append(_scalar(item))
            i += 1
    return out, i


def _parse_map(lines, i, indent):
    out: dict = {}
    while i < len(lines):
        ind, content = lines[i]
        if ind != indent:
            break
        if content.startswith("- "):
            break
        if ":" not in content:
            raise ValueError(f"expected 'key: value', got {content!r}")
        k, v = content.split(":", 1)
        k = k.strip()
        if v.strip():
            out[k] = _scalar(v)
            i += 1
        else:
            i += 1
            if i < len(lines) and lines[i][0] > indent:
                sub, i = _parse_block(lines, i, lines[i][0])
                out[k] = sub
            elif i < len(lines) and lines[i][0] == indent and lines[i][1].startswith("- "):
                # sequence at same indent as key (valid YAML)
                sub, i = _parse_seq(lines, i, indent)
                out[k] = sub
            else:
                out[k] = {}
    return out, i
