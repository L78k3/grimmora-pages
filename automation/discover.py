#!/usr/bin/env python3
"""
Step 2a: find named things in a chronicle that have NO vault page yet, ask the human, write STUBS.

  model (Ollama, localhost)  ->  proposes {name, full_name, type}           (only the model part)
  code                       ->  drops anything not literally in the text, anything that already has a
                                 page/alias, party members, and things you rejected before
  you (terminal)             ->  approve / change type / rename / alias-of-existing / reject
  code                       ->  writes a stub from the vault's own template into <out>/new_pages/...
                                 (title, type, aliases + empty sections + the FIRST sentence that
                                 mentions it, copied verbatim - nothing the model wrote reaches a page)

Used by `ingest_step1.py --discover`; not meant to be run on its own.
"""
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml

import review

TYPES = ["npc", "organization", "item", "building", "city", "town", "village", "district",
         "landmark", "dungeon", "region", "quest", "concept", "deity", "creature"]
LOCATION = {"building", "city", "town", "village", "district", "landmark", "dungeon", "region"}
# type -> (template file in content/System/Templates or None, folder under content/)
TYPE_MAP = {
    "npc": ("NPC", "Campaigns/{c}/NPCs"),
    "organization": ("Organization", "World/{w}/Organizations"),
    "item": ("Item", "World/{w}/Items"),
    "building": ("Location - Building", "World/{w}/Locations/Buildings"),
    "city": ("Location - City", "World/{w}/Locations/Cities"),
    "town": ("Location - Town", "World/{w}/Locations/Towns"),
    "village": ("Location - Village", "World/{w}/Locations/Villages"),
    "district": ("Location - District", "World/{w}/Locations/Districts"),
    "landmark": ("Location - Landmark", "World/{w}/Locations/Landmarks"),
    "dungeon": ("Location - Dungeon", "World/{w}/Locations/Dungeons-and-Lairs"),
    "region": ("Location - Region", "World/{w}/Regions"),
    "quest": ("Quest", "Campaigns/{c}/Quests"),
    "concept": (None, "World/{w}/Concepts"),
    "deity": (None, "World/{w}/Concepts"),
    "creature": (None, "World/{w}/Concepts"),
}
HEADER_KEY = {"npc": "npc", "organization": "organization", "item": "item", "quest": "quest",
              **{t: "location" for t in LOCATION}}
NOT_NAMES = set("The He She They It As There This Some Then When After Before And But His Her "
                "Their A An In On At With From To Of For Not No Yes If So Day".split())

SYSTEM = "You extract named entities from a Dungeons & Dragons session chronicle. Reply with JSON only."
PROMPT = """Read the chronicle below and list every NAMED person, creature, organisation, place, building, item, deity or quest in it.

Rules:
- "name" must be copied EXACTLY as written in the text (same spelling and capital letters), using the shortest form the text uses.
- "full_name": a longer form of the same name if the text gives one (copied exactly), otherwise "".
- "type" must be one of: {types}.
- Only things with a proper name. Skip unnamed people ("the high priest"), common nouns, spells, game rules, days, and these player characters: {party}.
- Do not invent anything that is not in the text.

CHRONICLE:
{text}
"""


def schema():
    return {"type": "object", "required": ["entities"], "properties": {"entities": {
        "type": "array", "items": {"type": "object", "required": ["name", "type"], "properties": {
            "name": {"type": "string"}, "full_name": {"type": "string"},
            "type": {"type": "string", "enum": TYPES}}}}}}


# ---------------------------------------------------------------- the model (only part that is not deterministic)
def _stream_ollama(host, body):
    req = urllib.request.Request(host.rstrip("/") + "/api/generate", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # local call: never via a proxy
    chunks, tok, t0, last = [], 0, time.monotonic(), {}
    try:
        with opener.open(req, timeout=900) as r:
            for raw in r:
                if not raw.strip():
                    continue
                obj = json.loads(raw.decode("utf-8"))
                piece = obj.get("response", "")
                if piece:
                    chunks.append(piece)
                    tok += 1
                    dt = max(time.monotonic() - t0, 0.001)
                    if tok == 1 or tok % 5 == 0 or obj.get("done"):
                        sys.stderr.write(f"\r    [{body['model']}] {tok} tok | {dt:.1f}s | {tok/dt:.1f} tok/s   ")
                        sys.stderr.flush()
                if obj.get("done"):
                    last = obj
                    break
    except (urllib.error.URLError, OSError) as e:
        sys.stderr.write("\n")
        sys.exit(f"Cannot reach Ollama at {host} ({e}). Is it running? Start it from the tray or `ollama serve`.")
    dt = max(time.monotonic() - t0, 0.001)
    ec, ed = last.get("eval_count") or tok, (last.get("eval_duration") or 0) / 1e9
    rate = ec / ed if ed > 0 else tok / dt
    sys.stderr.write(f"\r    [{body['model']}] done: {ec} tok in {dt:.1f}s ({rate:.1f} tok/s)          \n")
    sys.stderr.flush()
    return "".join(chunks), last


def ask_model(host, model, text, party):
    body = {"model": model, "system": SYSTEM, "stream": True, "format": schema(),
            "prompt": PROMPT.format(types=", ".join(TYPES), party=", ".join(party) or "(none)", text=text),
            "options": {"temperature": 0, "repeat_penalty": 1.15, "num_ctx": min(16384, max(2048, len(text) // 3 + 1200)), "num_predict": 1536}}
    resp, _ = _stream_ollama(host, body)
    try:
        return json.loads(resp).get("entities", [])
    except (ValueError, KeyError, AttributeError):
        objs = [json.loads(m.group(0)) for m in re.finditer(r"\{[^{}]*\}", resp) if '"name"' in m.group(0)]
        if objs:
            print(f"  note: model hit token cap; salvaged {len(objs)} complete entity records", file=sys.stderr)
            return objs
        sys.exit("The model did not return valid JSON; raw start: " + resp[:300]
                 + "\nRe-run (or try --model).")


def read_json(path):
    """Read a saved model answer: tolerates a UTF-8 BOM and a pasted ```json code fence."""
    text = Path(path).read_text(encoding="utf-8-sig").strip()
    text = re.sub(r"\A```[A-Za-z]*\s*|\s*```\Z", "", text)
    try:
        return json.loads(text)
    except ValueError as e:
        sys.exit(f"{path}: not valid JSON ({e}). Paste only the JSON code block Claude gave you.")


def ollama_json(host, model, system, prompt, schema, num_ctx):
    """One structured-output call to a local Ollama; returns the parsed JSON object."""
    body = {"model": model, "system": system, "prompt": prompt, "stream": True, "format": schema,
            "options": {"temperature": 0, "num_ctx": num_ctx, "num_predict": 256}}
    resp, _ = _stream_ollama(host, body)
    try:
        return json.loads(resp)
    except (ValueError, KeyError):
        return None


# ---------------------------------------------------------------- deterministic checks
def word_re(s):
    return re.compile(r"(?<![\w-])" + re.escape(s) + r"(?![\w-])")


def tokens(s):
    return {t.lower() for t in re.findall(r"[\w'-]+", review.norm(s)) if len(t) > 2 and t.lower() not in ("the", "and")}


def squash(s):
    return re.sub(r"[^a-z0-9]", "", review.norm(s).lower())


def near_matches(names, ents, limit=5):
    """Existing pages this name might really be (same letters, or one name inside the other)."""
    scored = {}
    for name in names:
        tk, key = tokens(name), squash(name)
        for stem, e in ents.items():
            for form in [stem] + list(e["aliases"]):
                ft = tokens(form)
                if squash(form) == key:
                    sc = (3, 9)
                elif tk and tk <= ft:
                    sc = (2, len(tk))
                elif ft and ft <= tk:
                    sc = (1, len(ft))                      # more shared words = better match
                else:
                    continue
                scored[stem] = max(scored.get(stem, (0, 0)), sc)
    return [s for s, _ in sorted(scored.items(), key=lambda kv: (-kv[1][0], -kv[1][1], kv[0]))][:limit]


def first_sentence(text, name):
    """First sentence mentioning `name` (skipping title abbreviations, expanding short snippets for context)."""
    nt = review.norm(text)
    m = word_re(review.norm(name)).search(nt)
    if not m:
        return ""
    abbr = r"(?<!\bMr)(?<!\bMrs)(?<!\bMs)(?<!\bDr)(?<!\bSt)(?<!\bSgt)(?<!\bCapt)(?<!\bLt)(?<!\bGen)(?<!\bRev)"
    pat = abbr + r"[.!?][\"\u201d\u2019']?\s+|\n+"
    raw_bounds = [x.end() for x in re.finditer(pat, text) if not (m.start() < x.end() < m.end())]
    bounds = [0] + raw_bounds + [len(text)]
    k = max(i for i in range(len(bounds) - 1) if bounds[i] <= m.start())
    lo, hi = k, k + 1
    # Expand within the same paragraph if the single sentence is too short for context
    while (bounds[hi] - bounds[lo]) < 140:
        expanded = False
        if hi + 1 < len(bounds) and "\n" not in text[bounds[hi] - 2:bounds[hi]] and (bounds[hi + 1] - bounds[lo]) <= 320:
            hi += 1
            expanded = True
        elif lo > 0 and "\n" not in text[bounds[lo] - 2:bounds[lo]] and (bounds[hi] - bounds[lo - 1]) <= 320:
            lo -= 1
            expanded = True
        if not expanded:
            break
    s, e = bounds[lo], bounds[hi]
    if e - s > 320:
        s2 = max(s, m.start() - 140)
        e2 = min(e, m.end() + 140)
        s = text.rfind(" ", s, s2) + 1 if s2 > s and text.rfind(" ", s, s2) >= 0 else s2
        e = text.find(" ", e2, e) if text.find(" ", e2, e) >= 0 else e
    return text[s:e].strip()


def clean(raw, canonical, ents, known, dec):
    """Model output -> (candidates worth asking about, [(name, why dropped)])."""
    nt = review.norm(canonical)
    party = {review.norm(p).lower() for p in dec.get("party", [])}
    never = {review.norm(x).lower() for x in (dec.get("never_create") or [])}
    lower_stems = {s.lower() for s in ents}
    out, dropped, seen = [], [], set()
    for r in raw:
        name = str(r.get("name", "")).strip()
        full = str(r.get("full_name") or "").strip()
        typ = str(r.get("type", "")).strip().lower()
        why = None
        if typ not in TYPES:
            why = f"unknown type {typ!r}"
        elif len(name) < 3 or not name[0].isupper() or name in NOT_NAMES:
            why = "not a proper name"
        elif not word_re(review.norm(name)).search(nt):
            why = "not in the text (the model made it up)"
        elif review.norm(name).lower() in party or review.norm(name).lower() in never:
            why = "party member / rejected before"
        elif review.norm(name) in known or name.lower() in lower_stems or (full and full.lower() in lower_stems):
            why = "already has a page or alias"
        elif review.norm(name).lower() in seen:
            continue
        if why:
            dropped.append((name, why))
            continue
        seen.add(review.norm(name).lower())
        if full and not word_re(review.norm(full)).search(nt):
            full = ""                                              # long form not in the text: ignore it
        pos = word_re(review.norm(name)).search(nt).start()
        out.append({"name": name, "full": full, "type": typ, "first": pos,
                    "count": len(word_re(review.norm(name)).findall(nt)),
                    "quote": first_sentence(canonical, name),
                    "near": near_matches([name] + ([full] if full else []), ents)})
    return sorted(out, key=lambda c: c["first"]), dropped


# ---------------------------------------------------------------- stubs
def ys(s):
    return review.yaml_scalar(s)


def _dedupe(xs):
    return list(dict.fromkeys(x for x in xs if x))


def skeleton(tpl, name, etype, aliases):
    """Frontmatter + headings of the vault's own template, values blanked; nothing else survives."""
    m = re.match(r"---\r?\n(.*?)\r?\n---\r?\n?(.*)\Z", tpl, re.S)
    fm_lines, body = (m.group(1).split("\n"), m.group(2)) if m else ([], tpl)
    entries, cur = [], None
    for line in fm_lines:
        line = line.rstrip("\r")
        mm = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if mm and not line.startswith(" "):
            cur = {"key": mm.group(1), "val": mm.group(2).strip(), "items": []}
            entries.append(cur)
        elif cur is not None and re.match(r"^\s+- ", line):
            cur["items"].append(line.strip()[2:].strip())
    keys = [e["key"] for e in entries]
    fm = []
    if "title" not in keys:
        fm.append(f"title: {ys(name)}")
    extra_alias_block = (["aliases:"] + [f"  - {ys(a)}" for a in aliases]) if aliases and "aliases" not in keys else []
    if "title" not in keys:
        fm += extra_alias_block
    for e in entries:
        k = e["key"]
        if k == "title":
            fm.append(f"title: {ys(name)}")
            fm += extra_alias_block
        elif k == "type":
            fm.append(f"type: {etype}")
        elif k == "aliases":
            fm += ["aliases:"] + [f"  - {ys(a)}" for a in _dedupe([name] + aliases)]
        elif k == "tags":
            tags = [t for t in e["items"] if "{{" not in t and "[[" not in t]
            fm += ["tags:"] + [f"  - {t}" for t in _dedupe(tags + ["stub"])]
        elif k == "draft":
            fm.append(f"draft: {e['val']}")
        else:
            fm.append(f"{k}:")
    if "tags" not in keys:
        fm += ["tags:", f"  - {etype}", "  - stub"]

    out, prev, in_comment = [], None, False

    def add(line, kind):
        nonlocal prev
        if out and (kind != prev or kind in ("h1", "h2")):
            out.append("")
        out.append(line)
        prev = kind

    for raw in body.split("\n"):
        s = raw.strip()
        if in_comment:
            in_comment = "-->" not in s
            continue
        if s.startswith("<!--"):
            in_comment = "-->" not in s
            continue
        if s.startswith("# ") and not any(l.startswith("# ") for l in out):
            add(f"# {name}", "h1")
        elif s.startswith(">"):
            lab = re.match(r"^>\s*(\*\*[^*]+:\*\*)", s)
            if re.match(r"^>\s*\[!", s) or s == ">":
                add(s, "callout")
            elif lab:
                add(f"> {lab.group(1)}", "callout")
            elif "[[" not in s and "{{" not in s:
                add(s, "callout")
        elif re.match(r"^#{2,6} ", s):
            add(s, "h2")
    if not any(l.startswith("# ") for l in out):
        out[:0] = [f"# {name}", ""]
    return fm, out


def build_stub(vault, etype, stem, aliases, entry, quote, cfg):
    tname, _ = TYPE_MAP[etype]
    tpath = Path(vault) / "content" / "System" / "Templates" / f"{tname}.md" if tname else None
    if tpath and tpath.exists():
        fm, body = skeleton(tpath.read_text(encoding="utf-8-sig"), stem, etype, aliases)
    else:
        if tname:
            print(f"  note: template '{tname}.md' not found - using a plain skeleton", file=sys.stderr)
        fm = [f"title: {ys(stem)}", f"type: {etype}"] + (["aliases:"] + [f"  - {ys(a)}" for a in aliases] if aliases else []) \
            + ["tags:", f"  - {etype}", "  - stub"]
        body = [f"# {stem}", "", "## Description", "", "## Campaign History"]
    hc = (cfg.get("target_headers") or {}).get(HEADER_KEY.get(etype, ""), {})
    variants = [v.strip().lower() for v in [hc.get("primary", "## Campaign History")] + list(hc.get("alternates", []))]
    bullet = [f"* **[[{entry}]] (First appearance):**", f"  > {quote}"]
    at = next((i for v in variants for i, l in enumerate(body) if l.strip().lower() == v), None)
    if at is None:
        body += ["", "## Campaign History"]
        at = len(body) - 1
    body[at + 1:at + 1] = [""] + bullet
    text = "---\n" + "\n".join(fm) + "\n---\n\n" + "\n".join(body).rstrip() + "\n"
    # checks: valid YAML, no template placeholders left, no links except the entry reference
    yaml.safe_load("\n".join(fm))
    if "{{" in text or re.search(r"\[\[(?!Entry \d+\]\])", text):
        raise SystemExit(f"stub for {stem!r} still contains template placeholders - not written")
    return text


def safe_name(s):
    return re.sub(r'[<>:"/\\|?*]', "-", s).strip(" .")


def load_pending_stubs(out_dir):
    """Stubs written by an earlier run but not yet copied into content/ still count as pages."""
    found = {}
    root = Path(out_dir) / "new_pages"
    for f in sorted(root.rglob("*.md")) if root.exists() else []:
        m = re.match(r"---\r?\n(.*?)\r?\n---", f.read_text(encoding="utf-8"), re.S)
        fm = (yaml.safe_load(m.group(1)) or {}) if m else {}
        al = fm.get("aliases") or []
        found[f.stem] = {"stem": f.stem, "path": f.relative_to(root).as_posix(), "type": str(fm.get("type") or "unknown"),
                         "aliases": [str(a) for a in al], "pending": True}
    return found


# ---------------------------------------------------------------- one entry
def run(entry, canonical, ents, dec, dpath, args, out_dir, known, input_fn=input):
    out_dir = Path(out_dir)
    cfg_path = Path(args.vault) / "automation" / "config.yaml"
    cfg = (yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}) if cfg_path.exists() else {}
    cache = out_dir / f"{entry}.discovery.json"
    if args.discover_json:
        data = read_json(args.discover_json)
        raw = data.get(entry, data.get("entities", [])) if isinstance(data, dict) else data
    elif cache.exists() and not args.rediscover:
        raw = json.loads(cache.read_text(encoding="utf-8"))["entities"]
        print(f"  discovery: reusing {cache.name} (use --rediscover to ask the model again)")
    else:
        oc = cfg.get("ollama") or {}
        model = args.model or oc.get("model", "llama3.1")
        print(f"  discovery: asking {model} ...")
        raw = ask_model(oc.get("host", "http://localhost:11434"), model, canonical, dec.get("party", []))
        review.write_text(cache, json.dumps({"model": model, "entities": raw}, indent=2, ensure_ascii=False))
    cands, dropped = clean(raw, canonical, ents, known, dec)
    made = review.review_new(entry, cands, set(ents), ents, dpath, dec, types=TYPES, input_fn=input_fn)
    created = []
    for acc in made:
        stem, etype = safe_name(acc["stem"]), acc["type"]
        if not stem or stem.lower() in {s.lower() for s in ents}:
            print(f"  skipped {acc['stem']!r}: a page with that name already exists")
            continue
        folder = TYPE_MAP[etype][1].format(c=args.campaign, w=getattr(args, "world", "Grimmora"))
        text = build_stub(args.vault, etype, stem, acc["aliases"], entry, acc["quote"], cfg)
        rel = f"{folder}/{stem}.md"
        review.write_text(out_dir / "new_pages" / rel, text)
        ents[stem] = {"stem": stem, "path": rel, "type": etype, "aliases": acc["aliases"], "pending": True}
        created.append({"stem": stem, "type": etype, "path": rel})
    return {"candidates": len(cands), "created": created, "dropped": [{"name": n, "why": w} for n, w in dropped]}
