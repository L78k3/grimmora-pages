#!/usr/bin/env python3
"""
Step 3 (experiment): one "Campaign History" bullet per page per entry, in past tense:
  - Party characters (pc): vivid, heroic summary of all major actions in chronological order (2-4 sentences).
  - Non-party entities: punchy single-sentence summary of their most significant moment.

Nothing is written into content/: changed pages go to <out>/updated_pages/<same path>.
Used by `ingest_step1.py --history` (or --history-dry to preview).
"""
import json
import re
from pathlib import Path

import discover
import review

SYSTEM = (
    "You are a fantasy chronicler writing punchy, vivid campaign-history entries for a Dungeons & Dragons wiki. "
    "ALWAYS write in PAST TENSE (e.g., 'vaulted', 'shattered', 'detonated', NEVER 'vaults', 'shatters'). "
    "Make the prose feel cool and heroic without ever inventing facts. Reply with JSON only."
)
PC_STYLE = (
    "Weave ALL of {name}'s major actions across the chronicle into 2 to 4 vivid, flowing sentences in chronological order "
    "(PAST TENSE, third person, at most 110 words). Use strong, evocative verbs and combine related beats—do NOT write a "
    "choppy turn-by-turn combat log, and skip minor repositioning or missed attacks so the dramatic moments shine.",
    125,
)
OTHER_STYLE = (
    "Capture ONLY the single most dramatic or significant moment involving {name} in this chronicle. "
    "Write ONE punchy, vivid sentence in PAST TENSE, third person, at most 35 words.",
    45,
)
PROMPT = """CHRONICLE:
{text}

ENTITY: {name}   (a {etype}; also written in the text as: {aliases})

Was {name} significant in this chronicle - did it act, say something important, change, or host a major event -
or only mentioned in passing? If significant, write:
- "title": 2 to 5 evocative words naming this character's arc in the entry, Title Case, with NO character or entity names
  (e.g. "The Clockwork Door", "Storm at Sea"). Invent a fresh title specific to {name}'s role here.
- "summary": {style}
  Stay 100% faithful to the chronicle—only include facts explicitly stated for {name} (never attribute another character's
  actions to {name}, and never invent dialogue or outcomes).
  MUST be in PAST TENSE. Plain text only: no square brackets, no markdown.
  Do not mention any person, place, or thing that is not named in the chronicle.
If only mentioned in passing, set "significant" to false and leave "title" and "summary" empty.
"""
SCHEMA = {
    "type": "object",
    "required": ["significant", "title", "summary"],
    "properties": {
        "significant": {"type": "boolean"},
        "title": {"type": "string"},
        "summary": {"type": "string"},
    },
}
DEFAULT_HEADERS = ["## Campaign History", "## Campaign history", "## History"]
HEADER_KEY = {
    **{t: "location" for t in discover.LOCATION},
    "npc": "npc",
    "pc": "pc",
    "organization": "organization",
    "item": "item",
    "quest": "quest",
}


# ---------------------------------------------------------------- checks
def sentences(text):
    bounds = [0] + [x.end() for x in re.finditer(r"[.!?][\"\u201d\u2019']?\s+|\n+", text)] + [len(text)]
    return [text[a:b].strip() for a, b in zip(bounds, bounds[1:]) if text[a:b].strip()]


def evidence(canonical, forms, n=2):
    pats = [discover.word_re(f) for f in forms]
    hits = [s for s in sentences(canonical) if any(p.search(review.norm(s)) for p in pats)]
    return [(h if len(h) < 230 else h[:227] + "...") for h in hits[:n]]


def _tok_variants(text):
    """Yield lowercase tokens plus apostrophe-stripped stems (so Winter's matches winter and winter's)."""
    out = set()
    for t in re.findall(r"[a-z0-9][a-z0-9'\u2019-]*", review.norm(text).lower()):
        out.add(t)
        cleaned = re.sub(r"(?:'s|\u2019s|'+|\u2019+)$", "", t)
        if cleaned:
            out.add(cleaned)
            out.add(cleaned.split("'")[0].split("\u2019")[0])
    return out


def grounded(summary, title, chronicle, allow, limit, extra_context=""):
    """Reject sentences with names/numbers the chronicle does not contain. Returns a list of problems."""
    src = _tok_variants(chronicle)
    src_ext = set(src) | _tok_variants(extra_context)
    allow_set = set()
    for a in allow:
        allow_set |= _tok_variants(a)
    problems = []
    if not summary.strip():
        return ["empty summary"]
    if re.search(r"[\[\]*_`#|]|\n", summary + title):
        problems.append("contains markup or a line break")
    if len(summary.split()) > limit:
        problems.append(f"longer than {limit} words")
    fm_match = re.match(r"\A---\r?\n(.*?)\r?\n---", chronicle, re.DOTALL)
    if fm_match:
        src_ext |= _tok_variants(fm_match.group(1))

    for sent in sentences(review.norm(summary)):
        for i, w in enumerate(re.findall(r"[A-Za-z][\w'\u2019-]*", sent)):
            cleaned = re.sub(r"(?:'s|\u2019s|'+|\u2019+)$", "", w, flags=re.IGNORECASE)
            base = cleaned.split("'")[0].split("\u2019")[0].lower()
            if not base:
                continue
            if i > 0 and w[0].isupper() and base not in src_ext and base not in allow_set:
                problems.append(f"name not in the chronicle: {w}")
    for num in re.findall(r"\d+", summary):
        if num not in src_ext:
            problems.append(f"number not in the chronicle: {num}")
    return problems


# ---------------------------------------------------------------- page editing (line endings preserved)
def read_raw(p):
    with open(p, encoding="utf-8-sig", newline="") as f:
        return f.read()


def write_raw(p, text):
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(text.lstrip("\ufeff"))


def _section(lines, variants):
    hi = next((i for v in variants for i, l in enumerate(lines) if l.strip().lower() == v), None)
    if hi is None:
        return None, None
    end = next(
        (i for i in range(hi + 1, len(lines)) if re.match(r"^#{1,6}\s", lines[i]) or re.match(r"^---+\s*$", lines[i])),
        len(lines),
    )
    return hi, end


def existing_bullet(raw, variants, entry):
    lines = raw.replace("\r\n", "\n").split("\n")
    hi, end = _section(lines, variants)
    if hi is None:
        return None
    return next((l for l in lines[hi + 1:end] if f"[[{entry}]]" in l), None)


def insert_bullet(raw, variants, bullet, entry):
    nl = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.replace("\r\n", "\n").split("\n")
    hi, end = _section(lines, variants)
    if hi is None:
        return raw, "no history section on this page"
    if any(f"[[{entry}]]" in l for l in lines[hi + 1:end]):
        return raw, "page already has a bullet for this entry"
    m_new = re.match(r"^Entry\s+(\d+)$", entry, re.IGNORECASE)
    target_num = int(m_new.group(1)) if m_new else None
    at = None
    if target_num is not None:
        for i in range(hi + 1, end):
            m_line = re.search(r"\[\[Entry\s+(\d+)\]\]", lines[i], re.IGNORECASE)
            if m_line and int(m_line.group(1)) > target_num:
                at = i
                break
    if at is None:
        at = end
        while at > hi + 1 and lines[at - 1].strip() == "":
            at -= 1
    lines.insert(at, bullet)
    return nl.join(lines), "added"


# ---------------------------------------------------------------- one entry
def run(entry, canonical, ents, forms, links, args, out_dir, link_fn, cfg, input_fn=input, extra_context=""):
    out_dir = Path(out_dir)
    types = {t.strip() for t in args.history_types.split(",")}
    cache_path = out_dir / f"{entry}.history.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8-sig")) if cache_path.exists() and not args.rehistory else {}
    fixed = discover.read_json(args.history_json) if args.history_json else None
    oc = cfg.get("ollama") or {}
    model = args.model or oc.get("model", "llama3.1")
    host = oc.get("host", "http://localhost:11434")
    num_ctx = min(16384, max(4096, len(canonical) // 3 + 2200))

    todo = []
    for _, _, stem in links:
        e = ents[stem]
        if e["type"] in types and not e.get("pending") and stem not in [t[0] for t in todo]:
            todo.append((stem, e))
    rep = {"added": [], "skipped": [], "rejected": [], "passing": [], "no_section": []}
    print(f"  history: {len(todo)} page(s) of type {', '.join(sorted(types))} are mentioned ({model}, heroic past tense; pc=all, other=top1)")
    for n, (stem, e) in enumerate(todo, 1):
        src = Path(args.vault) / "content" / e["path"]
        upd = out_dir / "updated_pages" / e["path"]
        base = upd if upd.exists() else src
        if not base.exists():
            continue
        raw = read_raw(base)
        hc = (cfg.get("target_headers") or {}).get(HEADER_KEY.get(e["type"], ""), {})
        variants = list(dict.fromkeys(
            v.strip().lower() for v in DEFAULT_HEADERS + [hc.get("primary", "")] + list(hc.get("alternates", [])) if v
        ))
        old = existing_bullet(raw, variants, entry)
        is_pc = e["type"] == "pc"
        style_tpl, limit = PC_STYLE if is_pc else OTHER_STYLE
        style_text = style_tpl.format(name=stem)

        prop = (fixed or {}).get(entry, fixed or {}).get(stem) if fixed else cache.get(stem)
        if prop is None and not fixed:
            aliases = ", ".join(sorted({f for f, s in forms.items() if s == stem} - {stem})) or "-"
            mode = "pc-all" if is_pc else "other-top1"
            print(f"  [{n}/{len(todo)}] asking about {stem} ({mode}) ...")
            prop = discover.ollama_json(
                host,
                model,
                SYSTEM,
                PROMPT.format(text=canonical, name=stem, etype=e["type"], aliases=aliases, style=style_text),
                SCHEMA,
                num_ctx,
            )
            if prop is None:
                print(f"     {stem}: the model returned no usable JSON - skipped")
                continue
            cache[stem] = prop
            review.write_text(cache_path, json.dumps(cache, indent=2, ensure_ascii=False))
        if prop is None:
            continue
        if not prop.get("significant"):
            rep["passing"].append(stem)
            continue
        title, summary = " ".join(str(prop.get("title", "")).split()), " ".join(str(prop.get("summary", "")).split())
        my_forms = [f for f, s in forms.items() if s == stem]
        problems = grounded(summary, title, canonical, my_forms + [stem], limit, extra_context=extra_context) or (["empty title"] if not title else [])
        if problems:
            rep["rejected"].append({"page": stem, "why": problems, "summary": summary})
            print(f"  x {stem}: rejected ({'; '.join(problems)})")
            continue
        others = {f: s for f, s in forms.items() if s != stem}
        bullet = f"* **[[{entry}]] ({title}):** {link_fn(summary, others)}"

        if args.history_dry:
            print(f"\n  {stem}  [{e['type']}]\n     proposed: {bullet}")
            print(f"     existing: {old or '(none for this entry)'}")
            continue
        if old and not args.history_force:
            print(f"  - {stem}: already has a bullet for {entry}, skipped")
            continue
        auto_yes = getattr(args, "yes", False)
        if not auto_yes:
            print(f"\n[{n}/{len(todo)}] {stem}  [{e['type']}]  {e['path']}")
            for ev in evidence(canonical, my_forms or [stem]):
                print(f"   source: {ev}")
        while True:
            if auto_yes:
                ans = "y"
            else:
                print(f"   proposed: {bullet}")
                try:
                    ans = input_fn("   y = add   e = edit the sentence   s = skip   q = quit   > ").strip().lower()
                except EOFError:
                    ans = "q"
            if ans == "q":
                return rep
            if ans in ("s", ""):
                rep["skipped"].append(stem)
                break
            if ans == "e":
                try:
                    summary = " ".join(input_fn("   new sentence (plain text) > ").split()) or summary
                except EOFError:
                    pass
                bullet = f"* **[[{entry}]] ({title}):** {link_fn(summary, others)}"
                continue
            if ans == "y":
                new_raw, status = insert_bullet(raw, variants, bullet, entry)
                if status == "added":
                    write_raw(upd, new_raw)
                    rep["added"].append(stem)
                    print(f"   added -> {upd}")
                else:
                    rep["no_section" if "no history" in status else "skipped"].append(stem)
                    print(f"   not added: {status}")
                break
    cfgmsg = f"{len(rep['added'])} added, {len(rep['passing'])} passing, {len(rep['rejected'])} rejected by the checks"
    print(f"  history: {cfgmsg}")
    return rep




