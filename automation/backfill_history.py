#!/usr/bin/env python3
"""
Gap-only Campaign History backfill runner for Entries 01-50.

Scans existing chronicle markdown files, detects entities that appear in an entry
but do NOT yet have a bullet for that entry in their history section, and invokes
`history.run()` only for those missing pairs.

Nothing is ever written into content/: approved updates go to <out>/updated_pages/.

Examples:
  python automation/backfill_history.py --audit
  python automation/backfill_history.py --types pc --dry
  python automation/backfill_history.py --entities Gage,Lavender,Mary-Ann --from 45 --to 50
  python automation/backfill_history.py --types npc --min-mentions 5 --dry
"""
import argparse
import re
import sys
from collections import defaultdict
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import discover
import history
import ingest_step1

FRONTMATTER_RE = re.compile(r"\A---\r?\n.*?\r?\n---\r?\n*", re.DOTALL)
MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")


def strip_chronicle(raw: str) -> tuple[str, list[str], str]:
    """Return (plain_canonical_text, explicit_wikilink_targets, grounding_context) for a chronicle .md file."""
    fm_m = FRONTMATTER_RE.match(raw)
    fm_text = fm_m.group(0) if fm_m else ""
    body = FRONTMATTER_RE.sub("", raw).strip()
    explicit = [m.group(1).strip() for m in ingest_step1.LINK_RE.finditer(body)]
    fm_links = [m.group(1).strip() for m in ingest_step1.LINK_RE.finditer(fm_text)]
    plain = ingest_step1.strip_markup(body)
    plain = MD_LINK_RE.sub(r"\1", plain)
    extra_ctx = " ".join([fm_text] + explicit + fm_links)
    return plain, explicit, extra_ctx


def entry_number(stem: str) -> int | None:
    m = re.match(r"^Entry\s+(\d+)$", stem, re.IGNORECASE)
    return int(m.group(1)) if m else None


def page_variants(etype: str, cfg: dict) -> list[str]:
    hc = (cfg.get("target_headers") or {}).get(history.HEADER_KEY.get(etype, ""), {})
    return list(
        dict.fromkeys(
            v.strip().lower()
            for v in history.DEFAULT_HEADERS + [hc.get("primary", "")] + list(hc.get("alternates", []))
            if v
        )
    )


def resolve_explicit(target: str, ents: dict, auto: dict, dec: dict) -> str | None:
    if target in ents:
        return target
    low = {s.lower(): s for s in ents}
    if target.lower() in low:
        return low[target.lower()]
    if target in auto:
        return auto[target]
    aliases = dec.get("aliases") or {}
    if target in aliases and aliases[target] in ents:
        return aliases[target]
    return None


def main():
    ap = argparse.ArgumentParser(description="Gap-only Campaign History backfill across Chronicles.")
    ap.add_argument("--vault", default=".", help="Repo root containing content/ and automation/")
    ap.add_argument("--out", default="_inbox/out", help="Staging directory for caches and updated_pages/")
    ap.add_argument("--chronicles", default="content/Campaigns/Campaign 1/Chronicles",
                    help="Chronicles directory relative to --vault")
    ap.add_argument("--types", default="pc,npc", help="Comma-separated entity types (default: pc,npc)")
    ap.add_argument("--entities", default="", help="Optional comma-separated entity stems to include")
    ap.add_argument("--min-mentions", type=int, default=1,
                    help="Only include entities mentioned in at least N entries (useful for core NPCs)")
    ap.add_argument("--from", dest="start", type=int, default=1, help="First entry number (default: 1)")
    ap.add_argument("--to", dest="end", type=int, default=50, help="Last entry number (default: 50)")
    ap.add_argument("--audit", action="store_true", help="Print missing-history report only (no Ollama calls)")
    ap.add_argument("--dry", dest="history_dry", action="store_true", help="Preview proposals without prompting")
    ap.add_argument("-y", "--yes", action="store_true", help="Auto-approve valid proposals without interactive prompts")
    ap.add_argument("--rehistory", action="store_true", help="Ignore cached .history.json and re-query Ollama")
    ap.add_argument("--history-json", default=None, help="Optional JSON file of pre-written proposals")
    ap.add_argument("--model", default=None, help="Override Ollama model from config.yaml")
    ap.add_argument("--links-only", action="store_true",
                    help="Only count explicit [[wikilinks]] in chronicles (skip unlinked auto-form matches)")
    args = ap.parse_args()

    vault = Path(args.vault)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    dpath = vault / "automation" / "decisions.yaml"
    dec = (yaml.safe_load(dpath.read_text(encoding="utf-8-sig")) or {}) if dpath.exists() else {}
    epath = vault / "automation" / "entry_decisions.yaml"
    once_all = (yaml.safe_load(epath.read_text(encoding="utf-8-sig")) or {}) if epath.exists() else {}
    cpath = vault / "automation" / "config.yaml"
    cfg = (yaml.safe_load(cpath.read_text(encoding="utf-8-sig")) or {}) if cpath.exists() else {}

    ents = ingest_step1.build_manifest(vault)
    auto_base, weak_base, amb_base = ingest_step1.build_forms(ents, dec)

    want_types = {t.strip().lower() for t in args.types.split(",") if t.strip()}
    want_ents = {e.strip().lower() for e in args.entities.split(",") if e.strip()}

    chron_dir = vault / args.chronicles
    files = []
    for p in sorted(chron_dir.glob("Entry *.md")):
        num = entry_number(p.stem)
        if num is not None and args.start <= num <= args.end:
            files.append((num, p))
    if not files:
        sys.exit(f"No Entry *.md files found in {chron_dir} for range {args.start}..{args.end}")

    # Pass 1: collect all mentions per entry and count total appearances per entity
    entry_data = []
    mention_counts = defaultdict(int)
    for _, p in files:
        entry = p.stem
        raw = p.read_text(encoding="utf-8-sig", errors="replace")
        canonical, explicit, extra_ctx = strip_chronicle(raw)
        A, W, X = ingest_step1.effective(auto_base, weak_base, amb_base, once_all.get(entry, {}))

        found = []
        seen = set()
        for tgt in explicit:
            stem = resolve_explicit(tgt, ents, A, dec)
            if stem and stem not in seen:
                seen.add(stem)
                found.append(stem)

        if not args.links_only:
            paras = [(para, False) for para in re.split(r"\r?\n\r?\n+", canonical) if para.strip()]
            _, _, auto_links, _, _ = ingest_step1.link_paragraphs(paras, A, {}, {})
            for _, _, stem in auto_links:
                if stem not in seen:
                    seen.add(stem)
                    found.append(stem)

        for stem in found:
            mention_counts[stem] += 1
        entry_data.append((entry, canonical, extra_ctx, A, found))

    # Pass 2: determine gap-only missing bullets per entry
    gaps_by_ent = defaultdict(list)
    no_section = set()
    plan = []  # (entry, canonical, A, [(0, 0, stem), ...])

    for entry, canonical, extra_ctx, A, found in entry_data:
        missing_links = []
        for stem in found:
            e = ents[stem]
            if e["type"] not in want_types:
                continue
            if want_ents and stem.lower() not in want_ents:
                continue
            if mention_counts[stem] < args.min_mentions:
                continue

            src = vault / "content" / e["path"]
            upd = out_dir / "updated_pages" / e["path"]
            base = upd if upd.exists() else src
            if not base.exists():
                continue

            raw_page = history.read_raw(base)
            variants = page_variants(e["type"], cfg)
            lines = raw_page.replace("\r\n", "\n").split("\n")
            hi, _ = history._section(lines, variants)
            if hi is None:
                no_section.add(stem)
                continue

            if history.existing_bullet(raw_page, variants, entry) is None:
                gaps_by_ent[stem].append(entry)
                missing_links.append((0, 0, stem))

        if missing_links:
            plan.append((entry, canonical, extra_ctx, A, missing_links))

    total_missing = sum(len(v) for v in gaps_by_ent.values())
    print(f"Scanned {len(files)} entries ({args.start:02d}-{args.end:02d}) | "
          f"types={','.join(sorted(want_types))} | min_mentions={args.min_mentions}")
    print(f"Found {total_missing} missing bullet(s) across {len(gaps_by_ent)} page(s) "
          f"({len(no_section)} matching page(s) have no history section).\n")

    for etype in ("pc", "npc", "organization", "deity", "item"):
        rows = [(s, gaps_by_ent[s]) for s in gaps_by_ent if ents[s]["type"] == etype]
        if not rows:
            continue
        print(f"=== {etype.upper()} GAPS ({sum(len(m) for _, m in rows)} bullets across {len(rows)} pages) ===")
        for stem, miss in sorted(rows, key=lambda x: (-len(x[1]), x[0])):
            preview = ", ".join(miss[:10]) + (f" ... (+{len(miss) - 10})" if len(miss) > 10 else "")
            print(f"  {stem} ({len(miss)} missing / {mention_counts[stem]} appearances): {preview}")
        print()

    if args.audit or not plan:
        return

    # Pass 3: run history.py strictly on the missing (entry, entity) pairs
    args.history_types = ",".join(sorted(want_types))
    args.history_force = False

    totals = {"added": 0, "passing": 0, "skipped": 0, "no_section": 0, "rejected": []}
    summary_lines = [
        f"Scanned {len(files)} entries ({args.start:02d}-{args.end:02d}) | types={','.join(sorted(want_types))} | min_mentions={args.min_mentions}",
        f"Initial gaps: {total_missing} across {len(gaps_by_ent)} page(s)",
        "",
    ]
    for entry, canonical, extra_ctx, A, missing_links in plan:
        stems = ", ".join(s for _, _, s in missing_links)
        print(f"\n--- {entry} ({len(missing_links)} missing: {stems}) ---")
        rep = history.run(
            entry, canonical, ents, A, missing_links, args, out_dir,
            ingest_step1.link_snippet, cfg, extra_context=extra_ctx,
        )
        totals["added"] += len(rep["added"])
        totals["passing"] += len(rep["passing"])
        totals["skipped"] += len(rep["skipped"])
        totals["no_section"] += len(rep["no_section"])
        for r in rep["rejected"]:
            msg = f"{entry} | {r['page']}: {'; '.join(r['why'])}"
            totals["rejected"].append(msg)
        if rep["added"] or rep["rejected"]:
            summary_lines.append(
                f"{entry}: +{len(rep['added'])} ({', '.join(rep['added']) or '-'}) | "
                f"passing={len(rep['passing'])} | rejected={len(rep['rejected'])}"
            )

    summary_lines.append("")
    summary_lines.append(
        f"TOTAL: +{totals['added']} added | {totals['passing']} passing | "
        f"{totals['skipped']} skipped | {len(totals['rejected'])} rejected"
    )
    if totals["rejected"]:
        summary_lines.append("REJECTED:")
        summary_lines.extend(f"  x {m}" for m in totals["rejected"])
    summary_path = out_dir / "last_run_summary.txt"
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text("\n".join(summary_lines) + "\n", encoding="utf-8", newline="\n")
    print(f"\nSummary written -> {summary_path}")


if __name__ == "__main__":
    main()
