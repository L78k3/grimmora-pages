#!/usr/bin/env python3
"""
Step 1 of the chronicle ingest: Tony's .docx -> Entry NN.md   (no LLM in this step)

  1. read the docx as plain paragraphs; refuse anything fancier than the Day heading
  2. '## ' on Day headings
  3. deterministic first-mention [[wikilinks]] against the vault
  4. round-trip check: strip the markup again and compare to the original text

Never writes into the vault. Output goes to --out; you copy/commit it yourself.

  python automation/ingest_step1.py DnD_46.docx DnD_47.docx --vault . --out _inbox/out
  python automation/ingest_step1.py ... --review     # answer the queue in the terminal, saved for you
"""
import argparse, collections, difflib, json, re, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import review     # automation/review.py
import discover   # automation/discover.py (Step 2a)
import history    # automation/history.py (Step 3 experiment)
import docx   # pip install python-docx
import yaml   # PyYAML

DAY_RE = re.compile(r"^Day \d+( \(continued\))?$")
LINK_RE = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]")
INCLUDE_RE = re.compile(r"^(Campaigns/[^/]+/(NPCs|Events|Quests|Characters)/|World/)")
SKIP_STEMS = {"index", "grimmora-index", "Combat", "Maps"}
LOC_TYPES = {"city", "town", "village", "district", "building", "landmark",
             "dungeon", "lair", "region", "location"}
FOLDER_TYPE = {"Cities": "city", "Towns": "town", "Villages": "village",
               "Districts": "district", "Buildings": "building", "Landmarks": "landmark",
               "Dungeons-and-Lairs": "dungeon", "Regions": "region",
               "Organizations": "organization", "Items": "item", "Concepts": "concept",
               "Abilities": "ability", "NPCs": "npc", "Events": "event", "Quests": "quest"}
_WARNED = set()
STOP = set("The He She They It As There This Some Something Then When After Before And But "
           "His Her Their A An In On At With From To Of For Not No Yes If So Day".split())


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def norm(s):                      # apostrophe normalisation, 1 char -> 1 char (offsets stay valid)
    return s.replace("\u2019", "'")


# ---------------------------------------------------------------- docx -> canonical text
def read_rtf(path):
    """Minimal stdlib RTF -> [(paragraph_text, is_heading)] matching read_docx()."""
    raw = Path(path).read_bytes().decode("latin-1", errors="ignore")
    out, buf, skip_depth, depth = [], [], None, 0
    skip_dests = {"fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "header", "footer"}
    i, n = 0, len(raw)
    while i < n:
        ch = raw[i]
        if ch == "{":
            depth += 1
            i += 1
        elif ch == "}":
            if skip_depth is not None and depth <= skip_depth:
                skip_depth = None
            depth = max(0, depth - 1)
            i += 1
        elif ch == "\\":
            i += 1
            if i >= n:
                break
            nxt = raw[i]
            if nxt in "\\{}":
                if skip_depth is None:
                    buf.append(nxt)
                i += 1
            elif nxt == "'":
                hx = raw[i + 1:i + 3]
                if skip_depth is None and len(hx) == 2:
                    try:
                        buf.append(bytes.fromhex(hx).decode("cp1252", errors="replace"))
                    except ValueError:
                        pass
                i += 3
            elif nxt == "~":
                if skip_depth is None:
                    buf.append(" ")
                i += 1
            elif nxt == "*":
                if skip_depth is None:
                    skip_depth = depth
                i += 1
            elif nxt in "\r\n":
                if skip_depth is None:
                    buf.append("\n")
                i += 1
            else:
                j = i
                while j < n and raw[j].isalpha():
                    j += 1
                word = raw[i:j]
                k = j
                if k < n and raw[k] == "-":
                    k += 1
                while k < n and raw[k].isdigit():
                    k += 1
                if k < n and raw[k] == " ":
                    k += 1
                i = k
                if word in skip_dests and skip_depth is None:
                    skip_depth = depth
                elif skip_depth is None:
                    if word in ("par", "line"):
                        buf.append("\n")
                    elif word == "tab":
                        buf.append(" ")
                    elif word == "emdash":
                        buf.append("?")
                    elif word == "endash":
                        buf.append("?")
                    elif word in ("lquote", "rquote"):
                        buf.append("'")
                    elif word in ("ldblquote", "rdblquote"):
                        buf.append('"')
        elif ch in "\r\n":
            i += 1
        else:
            if skip_depth is None:
                buf.append(ch)
            i += 1

    text = "".join(buf)
    for line in text.splitlines():
        clean = re.sub(r"\s+", " ", line).strip()
        if clean:
            out.append((clean, False))
    return out


def read_doc(path):
    return read_rtf(path) if Path(path).suffix.lower() == ".rtf" else read_docx(path)


def read_docx(path):
    d = docx.Document(str(path))
    if d.tables or d.inline_shapes:
        sys.exit(f"FAIL {path.name}: tables/images present - not plain prose")
    paras = []
    for i, p in enumerate(d.paragraphs):
        t = p.text
        if not t.strip():
            continue                                   # empty paragraphs dropped (documented transform)
        runs = [r for r in p.runs if r.text.strip()]
        heading = bool(DAY_RE.match(t.strip())) and all(r.bold for r in runs)
        if any(r.bold or r.italic or r.underline for r in runs) and not heading:
            sys.exit(f"FAIL {path.name}: paragraph {i} has bold/italic/underline: {ascii(t[:50])}")
        if "\t" in t or "\n" in t.rstrip("\n"):
            sys.exit(f"FAIL {path.name}: paragraph {i} has a tab/inner line break")
        if t.startswith("## ") or "[[" in t:
            sys.exit(f"FAIL {path.name}: paragraph {i} already contains markdown/wikilink syntax")
        paras.append((t, heading))
    return paras


# ---------------------------------------------------------------- vault manifest
def read_fm(f):
    text = f.read_text(encoding="utf-8-sig", errors="replace")
    m = re.match(r"---\r?\n(.*?)\r?\n---", text, re.S)
    if not m:
        return {}
    try:
        d = yaml.safe_load(m.group(1))
    except Exception:
        return {}
    return d if isinstance(d, dict) else {}


def build_manifest(vault, campaign=None, world=None):
    content = Path(vault) / "content"
    ents = {}
    allowed_prefixes = None
    if campaign or world:
        allowed_prefixes = tuple(
            p for p in (
                f"Campaigns/{campaign}/" if campaign else None,
                f"World/{world}/" if world else None,
            ) if p
        )
    for f in sorted(content.rglob("*.md")):
        rel = f.relative_to(content).as_posix()
        if not INCLUDE_RE.match(rel) or f.stem in SKIP_STEMS:
            continue
        if allowed_prefixes and not rel.startswith(allowed_prefixes):
            continue
        parts = rel.split("/")
        if "Characters" in parts:                      # only <Name>/<Name>.md, or Characters/NPCs/*
            rest = parts[parts.index("Characters") + 1:]
            if rest[0] != "NPCs" and not (len(rest) == 2 and f.stem == rest[0]):
                continue
        fm = read_fm(f)
        etype = str(fm.get("type") or next((FOLDER_TYPE[p] for p in reversed(parts[:-1])
                                            if p in FOLDER_TYPE), "unknown"))
        al = fm.get("aliases") or []
        al = [al] if isinstance(al, str) else [str(a) for a in al if a]
        ents.setdefault(f.stem, {"stem": f.stem, "path": rel, "type": etype, "aliases": al})
    return ents


def build_forms(ents, dec):
    """-> auto forms {form: stem}, weak forms {form: stem}, ambiguous {form: [stems]}"""
    never = set(map(norm, dec.get("never_link", [])))
    by_lower = collections.defaultdict(list)
    for s in ents:
        by_lower[s.lower()].append(s)
    clash = {s for g in by_lower.values() if len(g) > 1 for s in g}   # necromancers vs Necromancers
    forms, ambiguous = {}, collections.defaultdict(set)
    for s, e in ents.items():
        for form in [s] + e["aliases"]:
            form = norm(form)
            if form in never or len(form) < 3:
                continue
            if s in clash:
                ambiguous[form].update(g for g in by_lower[s.lower()])
            elif form in forms and forms[form] != s:
                ambiguous[form].update({forms[form], s})
            else:
                forms[form] = s
    for form in ambiguous:
        forms.pop(form, None)
    for form, s in (dec.get("aliases") or {}).items():           # your explicit decisions win
        if s not in ents:
            if (form, s) not in _WARNED:
                _WARNED.add((form, s))
                print(f"WARN decisions.yaml: alias target {s!r} has no page", file=sys.stderr)
            continue
        forms[norm(form)] = s
        ambiguous.pop(norm(form), None)
    explicit = {norm(k) for k in (dec.get("aliases") or {})}
    queue = set(dec.get("queue_only") or [])
    weak = {f: s for f, s in forms.items()
            if (s[0].islower() or s in queue) and f not in explicit}
    for f in {norm(x) for x in (dec.get("queue_forms") or [])}:      # form-level "ask me every time"
        if f not in ambiguous:
            weak[f] = forms.get(f, "(listed in queue_forms)")
    auto = {f: s for f, s in forms.items() if f not in weak}
    return auto, weak, {f: sorted(v) for f, v in ambiguous.items()}


# ---------------------------------------------------------------- matching
def scan(text, forms):
    hits = []
    for form, stem in forms.items():
        for m in re.finditer(r"(?<![\w-])" + re.escape(form) + r"(?![\w-])", text):
            hits.append((m.start(), m.end(), stem))
    return hits


def ctx(text, s, e, n=30):
    return text[max(0, s - n):e + n].replace("\n", " ")


def link_paragraphs(paras, auto, weak, ambiguous):
    canonical = "\n\n".join(t for t, _ in paras)
    nt = norm(canonical)
    starts, pos = [], 0
    for t, _ in paras:
        starts.append(pos)
        pos += len(t) + 2
    head = [(s, s + len(t)) for (t, h), s in zip(paras, starts) if h]
    inhead = lambda h: any(a <= h[0] < b for a, b in head)

    # one longest-first contest between auto, weak and ambiguous forms: a queued phrase such as
    # "Temple of Sol" must beat (and block) the shorter auto-link "Sol" inside it
    hits = [(s, e, stem, "auto") for s, e, stem in scan(nt, auto)]
    hits += [(s, e, stem, "weak") for s, e, stem in scan(nt, weak)]
    hits += [(s, e, "|".join(v), "ambiguous") for s, e, v in
             scan(nt, {f: v for f, v in ambiguous.items()})]
    taken, acc, pending, seen = bytearray(len(nt)), [], [], set()
    for s, e, who, kind in sorted((h for h in hits if not inhead(h)),
                                  key=lambda h: (-(h[1] - h[0]), h[0])):
        if any(taken[s:e]):
            continue
        taken[s:e] = b"\x01" * (e - s)
        if kind == "auto":
            acc.append((s, e, who))
        elif (nt[s:e], who) not in seen:
            seen.add((nt[s:e], who))
            pending.append({"kind": kind, "text": canonical[s:e], "candidates": who,
                            "context": ctx(canonical, s, e, 60)})
    first = {}
    for s, e, stem in sorted(acc):
        first.setdefault(stem, (s, e))                                   # first mention only
    links = sorted((s, e, stem) for stem, (s, e) in first.items())
    pending.sort(key=lambda d: canonical.find(d["text"]))

    out = []
    for (t, h), st in zip(paras, starts):
        for s, e, stem in sorted(((s - st, e - st, k) for s, e, k in links
                                  if st <= s and e <= st + len(t)), reverse=True):
            shown = t[s:e]
            t = t[:s] + (f"[[{stem}]]" if shown == stem else f"[[{stem}|{shown}]]") + t[e:]
        out.append(("## " if h else "") + t)
    return canonical, "\n\n".join(out), links, pending, taken


def effective(auto, weak, amb, once):
    """Permanent forms + approvals that apply to this one entry only."""
    if not once:
        return auto, weak, amb
    o = {norm(k): v for k, v in once.items()}
    return ({**auto, **o}, {f: v for f, v in weak.items() if f not in o},
            {f: v for f, v in amb.items() if f not in o})


def link_snippet(text, forms):
    """Wikilink a short piece of text (a history bullet) with the same deterministic linker."""
    return link_paragraphs([(text, False)], forms, {}, {})[1]


def strip_markup(body):
    lines = [l[3:] if l.startswith("## ") else l for l in body.split("\n")]
    return LINK_RE.sub(lambda m: m.group(2) or m.group(1), "\n".join(lines))


def hints(canonical, taken, known):
    """Capitalised words that are not linked and not in the vault: input for Step 2 (hint only)."""
    mid, total = collections.Counter(), collections.Counter()
    for m in re.finditer(r"\b[A-Z][a-z]+(?:-[A-Z][a-z]+)?\b", canonical):
        w = m.group(0)
        if w in STOP or any(taken[m.start():m.end()]) or norm(w) in known:
            continue
        total[w] += 1
        prev = canonical[:m.start()].rstrip()[-1:]
        if prev and prev not in ".!?:\"\u201c\u201d":
            mid[w] += 1
    return [(w, total[w]) for w in sorted(total, key=lambda w: -total[w]) if mid[w] or total[w] >= 2]


# ---------------------------------------------------------------- main
def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--vault", default=".")
    ap.add_argument("--out", default="_inbox/out")
    ap.add_argument("--decisions", default=None)
    ap.add_argument("--review", action="store_true", help="ask about each queued item in the terminal")
    ap.add_argument("--discover", action="store_true", help="Step 2a: find new entities (local model) and write stubs")
    ap.add_argument("--discover-json", default=None, help="use a saved model answer instead of calling Ollama")
    ap.add_argument("--rediscover", action="store_true", help="ask the model again even if a cached answer exists")
    ap.add_argument("--model", default=None, help="Ollama model (default: automation/config.yaml)")
    ap.add_argument("--campaign", default="Campaign 1")
    ap.add_argument("--world", default=None, help="World folder (default: Vanestra for Campaign 2, else Grimmora)")
    ap.add_argument("--history", action="store_true", help="Step 3: propose Campaign History bullets for mentioned pages")
    ap.add_argument("--history-dry", action="store_true", help="show proposed bullets next to existing ones; write nothing")
    ap.add_argument("--history-types", default="pc,npc,organization,item")
    ap.add_argument("--history-style", choices=["terse", "long"], default="terse")
    ap.add_argument("--history-json", default=None, help="use saved model answers instead of calling Ollama")
    ap.add_argument("--history-force", action="store_true", help="propose even if the page already has a bullet for the entry")
    ap.add_argument("--rehistory", action="store_true", help="ask the model again even if answers are cached")
    a = ap.parse_args()
    if not a.world:
        a.world = "Vanestra" if a.campaign == "Campaign 2" else "Grimmora"
    if a.decisions:
        dpath = Path(a.decisions)
    elif a.campaign != "Campaign 1":
        slug = re.sub(r"[^a-z0-9]+", "", a.campaign.lower())
        dpath = Path(a.vault) / "automation" / f"decisions_{slug}.yaml"
    else:
        dpath = Path(a.vault) / "automation" / "decisions.yaml"
    dec = yaml.safe_load(dpath.read_text(encoding="utf-8")) if dpath.exists() else {}
    dec = dec or {}
    epath = Path(a.vault) / "automation" / "entry_decisions.yaml"
    once_all = (yaml.safe_load(epath.read_text(encoding="utf-8")) or {}) if epath.exists() else {}
    ents = build_manifest(a.vault, campaign=a.campaign, world=a.world)
    for stem, e in discover.load_pending_stubs(a.out).items():      # stubs from earlier runs, not yet in content/
        ents.setdefault(stem, e)
    auto, weak, amb = build_forms(ents, dec)
    Path(a.out).mkdir(parents=True, exist_ok=True)
    print(f"manifest: {len(ents)} linkable pages, {len(auto)} auto forms, "
          f"{len(weak)} weak (report only), {len(amb)} ambiguous (report only)")

    num = lambda f: int((re.search(r"(\d+)", Path(f).stem) or re.search(r"()", "0")).group(1) or 0)
    for fn in sorted(a.files, key=num):                              # oldest entry first: earliest name wins
        path = Path(fn)
        m = re.search(r"(\d+)", path.stem)
        entry = f"Entry {int(m.group(1)):02d}" if m else path.stem
        paras = read_doc(path)

        dreport = None
        if a.discover or a.discover_json:
            k = build_forms(ents, dec)
            dreport = discover.run(entry, "\n\n".join(t for t, _ in paras), ents, dec, dpath, a, a.out,
                                   set(k[0]) | set(k[1]) | set(k[2]))
            print(f"  new pages: {len(dreport['created'])} created from {dreport['candidates']} candidates, "
                  f"{len(dreport['dropped'])} dropped by the checks")

        def run():
            f = effective(*build_forms(ents, dec), once_all.get(entry, {}))
            return f + link_paragraphs(paras, *f)

        A, W, X, canonical, body, links, pending, taken = run()
        rlog = []
        if a.review and pending:
            rlog = review.review(entry, pending, set(ents), dpath, dec, once_all, epath)
            if rlog:
                A, W, X, canonical, body, links, pending, taken = run()
        known = set(A) | set(W) | set(X)

        if strip_markup(body) != canonical:                 # THE safety net
            diff = "\n".join(difflib.unified_diff(canonical.split("\n"),
                             strip_markup(body).split("\n"), lineterm="", n=0))
            sys.exit(f"FAIL {entry}: round-trip mismatch\n{diff[:2000]}")

        locs = [s for _, _, s in links if ents[s]["type"] in LOC_TYPES]
        fm = ["---", "type: chronicle",
              "location:" + ("" if locs else " []")] + [f'  - "[[{s}]]"' for s in locs]
        fm += [f"world: {a.world}", f"campaign: {a.campaign}", "characters:"]
        fm += [f'  - "[[{p}]]"' for p in dec.get("party", [])] + ["---", "", f"# {entry}", ""]
        write(Path(a.out, f"{entry}.md"), "\n".join(fm) + "\n" + body + "\n")
        hreport = None
        if a.history or a.history_dry:
            cp = Path(a.vault) / "automation" / "config.yaml"
            cfg = (yaml.safe_load(cp.read_text(encoding="utf-8")) or {}) if cp.exists() else {}
            hreport = history.run(entry, canonical, ents, A, links, a, a.out, link_snippet, cfg)

        report = {"entry": entry, "round_trip": "OK",
                  "linked": [{"stem": s, "shown": canonical[b:e], "type": ents[s]["type"]}
                             for b, e, s in links],
                  "needs_decision": pending, "review_log": rlog,
                  "discovery": dreport, "history": hreport,
                  "unmatched_capitalised_hint": hints(canonical, taken, known)[:25]}
        write(Path(a.out, f"{entry}.report.json"), json.dumps(report, indent=2, ensure_ascii=False))
        print(f"{entry}: round-trip OK | {len(links)} links | {len(pending)} need a decision")
        print("  linked: " + "; ".join(l["stem"] if l["shown"] == l["stem"]
                                       else f'{l["shown"]}->{l["stem"]}' for l in report["linked"]))
        for d in pending:
            print(f'  DECIDE [{d["kind"]}] {d["text"]!r} -> {d["candidates"]} | {d["context"]}')
        print("  hints: " + ", ".join(f"{w}:{n}" for w, n in report["unmatched_capitalised_hint"][:15]))


if __name__ == "__main__":
    main()
