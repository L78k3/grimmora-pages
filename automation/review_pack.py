#!/usr/bin/env python3
"""
Build ONE readable file to review a run before anything is copied into content/.

  python automation/review_pack.py --vault . --out _inbox/out        ->  _inbox/out/REVIEW.md

It reads what the other scripts already wrote (Entry NN.md, Entry NN.report.json, new_pages/) and checks:
  - new pages that look like duplicates of existing pages ("Silk and Spindle" vs "Silken and Spindle")
  - new pages whose name Tony writes longer in the text ("Elise" vs "Elise Stillwater")
  - [[links]] that point at nothing
  - links where Tony's wording differs from the page name (the ones an alias decision created)
  - items still waiting for a decision, and capitalised words that were not linked
Read-only: changes nothing.
"""
import argparse
import difflib
import json
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).parent))
import discover
import ingest_step1 as core

LINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]+))?\]\]")
FM = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n", re.S)


def squash(s):
    return re.sub(r"[^a-z0-9]", "", core.norm(s).lower())


def ctx(body, m, n=45):
    return body[max(0, m.start() - n):m.end() + n].replace("\n", " ").replace("|", "\u00a6")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--vault", default=".")
    ap.add_argument("--out", default="_inbox/out")
    a = ap.parse_args()
    out = Path(a.out)
    ents = core.build_manifest(a.vault)
    stubs = discover.load_pending_stubs(out)
    content = Path(a.vault) / "content"
    resolvable = {p.stem.lower() for p in content.rglob("*.md")}
    for e in list(ents.values()) + list(stubs.values()):
        resolvable.add(e["stem"].lower())
        resolvable |= {core.norm(x).lower() for x in e["aliases"]}
    entries = sorted(out.glob("Entry *.md"))
    resolvable |= {p.stem.lower() for p in entries}
    lines = [f"# Review pack - {len(entries)} entr{'y' if len(entries) == 1 else 'ies'}, {len(stubs)} new page(s)", ""]
    todo = 0

    # ---- new pages
    plain = {}
    for p in entries:
        raw = p.read_text(encoding="utf-8")
        body = FM.sub("", raw, 1)
        plain[p.stem] = core.strip_markup(re.sub(r"^# Entry.*\n", "", body, flags=re.M))
    lines += ["## New pages (stubs)", ""]
    for stem, s in sorted(stubs.items()):
        f = out / "new_pages" / s["path"]
        text = f.read_text(encoding="utf-8")
        quote = next((l.strip()[2:] for l in text.splitlines() if l.startswith("  > ")), "")
        lines.append(f"- **{stem}** [{s['type']}] -> `{s['path']}`  aliases: {', '.join(s['aliases']) or '-'}")
        flags = []
        for other, e in ents.items():
            for form in [other] + list(e["aliases"]):
                r = difflib.SequenceMatcher(None, squash(stem), squash(form)).ratio()
                if len(squash(stem)) >= 5 and r >= 0.8 and form.lower() != stem.lower():
                    flags.append(f"looks like existing page **{other}** (as '{form}', {r:.0%} similar) - alias it instead?")
        text_all = "\n".join(plain.values())
        longer = {}
        for m in re.finditer(r"(?<![\w-])" + re.escape(stem) + r"((?:[ \t]+[A-Z][\w'\u2019-]+){1,2})", text_all):
            words = [w for w in m.group(1).split() if w not in core.STOP]
            if words and len(words) == len(m.group(1).split()):
                full = f"{stem} {' '.join(words)}"
                longer[full] = longer.get(full, 0) + 1
        for full, n in sorted(longer.items(), key=lambda kv: -kv[1])[:2]:
            flags.append(f"Tony also writes **{full}** ({n}x) - consider the file name '{full}' (alias '{stem}')")
        for fl in flags:
            lines.append(f"  - CHECK: {fl}")
            todo += 1
        if quote:
            lines.append(f"  - first seen: \"{quote}\"")
    if not stubs:
        lines.append("(none)")

    # ---- per entry
    for p in entries:
        entry = p.stem
        body = FM.sub("", p.read_text(encoding="utf-8"), 1)
        rep = out / f"{entry}.report.json"
        r = json.loads(rep.read_text(encoding="utf-8")) if rep.exists() else {}
        links = list(LINK.finditer(body))
        lines += ["", f"## {entry}", f"{len(links)} links; text round-trip OK" if r.get("round_trip") == "OK" else "report missing", ""]
        bad = [m for m in links if m.group(1).strip().lower() not in resolvable]
        for m in bad:
            lines.append(f"- CHECK broken link: [[{m.group(1)}]]   ...{ctx(body, m)}...")
            todo += 1
        pend = r.get("needs_decision") or []
        for d in pend:
            lines.append(f"- CHECK still queued [{d['kind']}] '{d['text']}' -> {d['candidates']}")
            todo += 1
        seen, rows = set(), []
        for m in links:
            tgt, shown = m.group(1).strip(), (m.group(2) or "").strip()
            if shown and core.norm(shown) != core.norm(tgt) and (tgt, shown) not in seen:
                seen.add((tgt, shown))
                rows.append(f"- '{shown}' -> **{tgt}**   ...{ctx(body, m, 35)}...")
        lines += ["", "Tony's wording differs from the page name (read these):"] + (rows or ["- (none)"])
        hints = [f"{w}:{n}" for w, n in (r.get("unmatched_capitalised_hint") or [])]
        lines += ["", "Capitalised words left unlinked (first mention only is by design): " + (", ".join(hints) or "-")]
    lines += ["", f"---\n{todo} item(s) marked CHECK."]
    with open(out / "REVIEW.md", "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    print(f"review pack: {out / 'REVIEW.md'}  ({todo} CHECK item(s))")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    main()