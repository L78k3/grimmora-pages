#!/usr/bin/env python3
"""
Terminal review: ask a human about each queued item and save the answer.
Used by `ingest_step1.py --review`; the Step 2 (new entities) review will reuse it.

decisions.yaml is hand-curated and has comments, so it is edited as TEXT (one line at a
time, then re-parsed to prove it is still valid YAML - if not, nothing is written).
Answers that only apply to one entry go to entry_decisions.yaml (machine-written).
"""
import json
import re
from pathlib import Path

import yaml

RESERVED = {"y", "n", "yes", "no", "on", "off", "true", "false", "null", "~"}


def norm(s):
    return s.replace("\u2019", "'")


def yaml_scalar(s):
    """Plain when obviously safe, otherwise a double-quoted (JSON-style) YAML string."""
    if (re.fullmatch(r"[A-Za-z][A-Za-z0-9 '\u2019().&+-]*", s)
            and s.lower() not in RESERVED and not s.endswith(" ")):
        return s
    return json.dumps(s, ensure_ascii=False)


def _read(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return f.read()


def _write(path, text):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def write_text(path, text):
    """New files (stubs, caches): create folders, always LF."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _split(raw):
    nl = "\r\n" if "\r\n" in raw else "\n"
    return nl, raw.replace("\r\n", "\n").split("\n")


def add_alias_line(path, key, stem):
    nl, lines = _split(_read(path))
    start = next((i for i, l in enumerate(lines) if re.match(r"^aliases:\s*(#.*)?$", l)), None)
    if start is None:
        raise SystemExit(f"{path}: no block-style 'aliases:' section - add the alias by hand")
    last, i = start, start + 1
    while i < len(lines):                       # the block ends at the first unindented line
        l = lines[i]
        if l.strip() == "":
            i += 1
        elif l[0] in " \t":
            last, i = i, i + 1
        else:
            break
    k = yaml_scalar(key)
    new = f"  {k}: {yaml_scalar(stem)}   # added by --review"
    for j in range(start + 1, last + 1):        # same key already there: replace that line
        if lines[j].lstrip().startswith(k + ":"):
            lines[j] = new
            break
    else:
        lines.insert(last + 1, new)
    out = nl.join(lines)
    if (yaml.safe_load(out).get("aliases") or {}).get(key) != stem:
        raise SystemExit(f"{path}: edit would not parse back correctly - nothing written")
    _write(path, out)
    return new.strip()


def edit_flow_list(path, key, add=(), remove=()):
    """Edit a one-line list such as  queue_forms: [A, B]  (keeps any trailing comment)."""
    nl, lines = _split(_read(path))
    pat = re.compile(rf"^{key}:\s*\[(.*)\]\s*(#.*)?$")
    idx = next((i for i, l in enumerate(lines) if pat.match(l)), None)
    if idx is None and any(l.startswith(key + ":") for l in lines):
        raise SystemExit(f"{path}: '{key}' is not a one-line [list] - edit it by hand")
    m = pat.match(lines[idx]) if idx is not None else None
    items = [str(x) for x in (yaml.safe_load("[" + m.group(1) + "]") or [])] if m else []
    before = list(items)
    drop = {norm(x) for x in remove}
    items = [x for x in items if norm(x) not in drop]
    for x in add:
        if norm(x) not in {norm(y) for y in items}:
            items.append(x)
    if items == before:
        return False
    line = f"{key}: [" + ", ".join(yaml_scalar(x) for x in items) + "]"
    if m and m.group(2):
        line += "  " + m.group(2)
    if idx is not None:
        lines[idx] = line
    else:
        lines.insert(len(lines) - 1 if lines and lines[-1] == "" else len(lines), line)
    out = nl.join(lines)
    if [str(x) for x in (yaml.safe_load(out).get(key) or [])] != items:
        raise SystemExit(f"{path}: edit would not parse back correctly - nothing written")
    _write(path, out)
    return True


def save_once(epath, once_all):
    head = "# machine-written by ingest_step1.py --review: approvals that apply to ONE entry only\n"
    _write(epath, head + yaml.safe_dump(once_all, allow_unicode=True, sort_keys=True,
                                        default_flow_style=False))


def help_text(n):
    if n == 0:
        pick = "(no candidate page found - type a page name below)"
    elif n == 1:
        pick = "1 = link once to that page   a1 = link it always (adds an alias)"
    else:
        pick = f"1-{n} = link once to that candidate   a1-a{n} = always (adds an alias)"
    return (f"   {pick}\n   s = skip   x = never link to a vault page   q = quit\n"
            "   or type a page name: it links once; +Name makes it permanent")


def review(entry, pending, stems, dpath, dec, once_all, epath, input_fn=input):
    """Walk through `pending`, persist every answer, return a log of what was decided."""
    by_lower = {s.lower(): s for s in stems}
    log = []

    def drop_from_queue(text):
        if edit_flow_list(dpath, "queue_forms", remove=[text]):
            dec["queue_forms"] = [x for x in dec.get("queue_forms") or [] if norm(x) != norm(text)]

    for n, d in enumerate(pending, 1):
        kind, text, c = d["kind"], d["text"], d["candidates"]
        cands = [] if c.startswith("(") else (c.split("|") if kind == "ambiguous" else [c])
        print(f"\n[{n}/{len(pending)}] {entry}  {text!r}  ({kind})\n   ...{d['context']}...")
        for i, s in enumerate(cands, 1):
            print(f"   {i}) {s}")
        print(help_text(len(cands)))
        while True:
            try:
                ans = input_fn("   > ").strip()
            except EOFError:
                ans = "q"
            if ans in ("", "s"):
                log.append(f"skipped {text!r}")
                break
            if ans == "q":
                log.append("quit")
                return log
            if ans == "x":
                edit_flow_list(dpath, "never_link", add=[text])
                dec["never_link"] = list(dec.get("never_link") or []) + [text]
                drop_from_queue(text)
                log.append(f"never link {text!r}")
                break
            m = re.fullmatch(r"(a?)(\d+)", ans)
            if m:
                if not 1 <= int(m.group(2)) <= len(cands):
                    print("   no such number")
                    continue
                always, stem = bool(m.group(1)), cands[int(m.group(2)) - 1]
            else:
                always = ans.startswith("+")
                stem = by_lower.get((ans[1:] if always else ans).strip().lower())
                if not stem:
                    print("   no page with that name (type it exactly as the filename, no .md)")
                    continue
            if always:
                line = add_alias_line(dpath, text, stem)
                dec.setdefault("aliases", {})[text] = stem
                drop_from_queue(text)
                log.append(f"always {text!r} -> {stem}   [decisions.yaml: {line}]")
            else:
                once_all.setdefault(entry, {})[text] = stem
                save_once(epath, once_all)
                log.append(f"once {text!r} -> {stem}   [entry_decisions.yaml]")
            break
    return log


def review_new(entry, cands, stems, ents, dpath, dec, types=(), input_fn=input):
    """Ask about each NEW-entity candidate. Returns the accepted ones (nothing is written here)."""
    accepted = []
    if cands:
        print(f"\n{len(cands)} possible new page(s) in {entry}.  types: {', '.join(types)}")
    for n, c in enumerate(cands, 1):
        name, etype = c["name"], c["type"]
        stem = c["full"] or name
        print(f"\n[{n}/{len(cands)}] {entry}  NEW?  {name!r} as {etype}   ({c['count']} mention{'s' if c['count'] != 1 else ''})")
        print(f"   > {c['quote']}")
        for i, st in enumerate(c["near"], 1):
            print(f"   similar page {i}) {st}  [{ents[st]['type']}]")
        print(f"   y = create '{stem}'   TYPE = create as that type   =Name or TYPE=Name = use another file name\n"
              "   aN = it is an alias of similar page N   r = reject for good   s = skip   q = quit")
        while True:
            try:
                ans = input_fn("   > ").strip()
            except EOFError:
                ans = "q"
            low = ans.lower()
            if low == "s":
                break
            if low == "q":
                return accepted
            if low == "r":
                edit_flow_list(dpath, "never_create", add=[name])
                dec["never_create"] = list(dec.get("never_create") or []) + [name]
                break
            m = re.fullmatch(r"a(\d+)", low)
            if m:
                if not 1 <= int(m.group(1)) <= len(c["near"]):
                    print("   no such similar page")
                    continue
                target = c["near"][int(m.group(1)) - 1]
                add_alias_line(dpath, name, target)
                dec.setdefault("aliases", {})[name] = target
                break
            new_stem, new_type = stem, etype
            if "=" in ans:
                left, right = ans.split("=", 1)
                if left.strip() and left.strip().lower() not in types:
                    print("   unknown type")
                    continue
                new_type = left.strip().lower() or etype
                new_stem = right.strip() or stem
            elif low in types:
                new_type = low
            elif low not in ("", "y"):
                print("   ?  (y, a type, =Name, aN, r, s or q)")
                continue
            aliases = [name] if new_stem != name else []
            if c["full"] and c["full"] not in (new_stem, name):
                aliases.append(c["full"])
            accepted.append({"stem": new_stem, "type": new_type, "aliases": aliases,
                             "quote": c["quote"], "name": name})
            break
    return accepted
