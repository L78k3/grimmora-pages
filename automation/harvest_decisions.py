#!/usr/bin/env python3
"""
Learn alias decisions from the entries you already linked by hand.
Reads every [[Target|shown text]] where the shown text differs from the page name.
Prints suggestions only - NOTHING is applied until you paste lines into decisions.yaml.

  python automation/harvest_decisions.py "content/Campaigns/Campaign 1/Chronicles"
"""
import collections, json, re, sys
from pathlib import Path

LINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?\|([^\]]+)\]\]")
FM = re.compile(r"\A---\r?\n.*?\r?\n---\r?\n", re.S)
norm = lambda s: s.replace("\u2019", "'").strip()


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    pairs, files = collections.defaultdict(collections.Counter), 0
    for f in sorted(Path(sys.argv[1]).glob("*.md")):
        files += 1
        for m in LINK.finditer(FM.sub("", f.read_text(encoding="utf-8-sig"))):
            t, d = m.group(1).strip(), m.group(2).strip()
            if norm(t) != norm(d):
                pairs[d][t] += 1
    ready, review, conflict = [], [], []
    for d, c in sorted(pairs.items(), key=lambda kv: -sum(kv[1].values())):
        n = sum(c.values())
        if len(c) > 1:
            conflict.append((d, c))
        elif d[0].isupper():
            ready.append((d, next(iter(c)), n))
        else:
            review.append((d, next(iter(c)), n))
    print(f"# {files} entries scanned, {sum(len(c) for c in pairs.values())} distinct (shown text -> page) pairs\n")
    print("aliases:   # capitalised shown text, always the same page: safe to paste")
    for d, t, n in ready:
        print(f"  {json.dumps(d, ensure_ascii=False)}: {json.dumps(t, ensure_ascii=False)}   # {n}x")
    print("\n# REVIEW - lowercase/descriptive references; linking these every time may be wrong:")
    for d, t, n in review:
        print(f"#  {json.dumps(d, ensure_ascii=False)} -> {t}   ({n}x)")
    if conflict:
        print("\n# CONFLICTS - same shown text, different pages in different entries (needs your decision):")
        for d, c in conflict:
            print(f"#  {json.dumps(d, ensure_ascii=False)} -> " + " | ".join(f"{t} ({n}x)" for t, n in c.most_common()))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    main()
