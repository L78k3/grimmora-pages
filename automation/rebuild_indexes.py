#!/usr/bin/env python3
"""Rebuild Quartz folder index.md hubs, latest-entry links, and (optionally)
refresh the State of the Campaign callout using local Ollama.

Usage:
  python automation/rebuild_indexes.py
  python automation/rebuild_indexes.py --update-state
  python automation/rebuild_indexes.py --update-state --yes
  python automation/rebuild_indexes.py --update-state --entry "Entry 51" --yes
"""

from __future__ import annotations

import argparse
import json
import re
import urllib.error
import urllib.request
from pathlib import Path
import yaml

VAULT = Path(__file__).resolve().parent.parent
CONTENT = VAULT / "content"
CONFIG_PATH = VAULT / "automation" / "config.yaml"


def load_config() -> dict:
    if CONFIG_PATH.exists():
        return yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8-sig")) or {}
    return {}


def read_fm(path: Path) -> dict:
    raw = path.read_text(encoding="utf-8-sig", errors="ignore")
    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) >= 3:
            try:
                return yaml.safe_load(parts[1]) or {}
            except Exception:
                return {}
    return {}


def write_if_changed(path: Path, text: str, dry_run: bool = False) -> bool:
    normalized = text.rstrip() + "\n"
    existing = path.read_text(encoding="utf-8-sig") if path.exists() else None
    if existing is not None and existing.replace("\r\n", "\n") == normalized:
        return False
    if not dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(normalized, encoding="utf-8", newline="\n")
    return True


def collect_entries() -> list[tuple[int, str, str]]:
    chron_dir = CONTENT / "Campaigns/Campaign 1/Chronicles"
    entries: list[tuple[int, str, str]] = []
    for f in sorted(chron_dir.glob("Entry *.md")):
        m = re.search(r"Entry\s+(\d+)", f.stem)
        if not m:
            continue
        num = int(m.group(1))
        fm = read_fm(f)
        title = str(fm.get("title") or "").strip()
        label = f" - {title}" if title and title.lower() != f.stem.lower() else ""
        entries.append((num, f.stem, label))
    entries.sort()
    return entries


def rebuild_folder_hubs(entries: list[tuple[int, str, str]], dry_run: bool = False) -> list[str]:
    changed: list[str] = []

    def save(rel: str, text: str) -> None:
        if write_if_changed(CONTENT / rel, text, dry_run=dry_run):
            changed.append(f"content/{rel}")

    # 1. Chronicles/index.md
    movements = [
        ("Movement I: The Vanishing at Durvish (Entries 01?09)", 1, 9),
        ("Movement II: The Frost & The Trial (Entries 10?19)", 10, 19),
        ("Movement III: Roads to Avalon & Midward (Entries 20?31)", 20, 31),
        ("Movement IV: The Encoded Letters & The Sea (Entries 32?41)", 32, 41),
        ("Movement V: Adalens & The Sanctum (Entries 42+)", 42, 9999),
    ]
    chron_lines = [
        "---",
        "title: The Chronicles",
        "---",
        "",
        "# The Chronicles",
        "",
        f"Complete chronological record of Campaign 1 (**{len(entries)} entries**). Return to [[Campaigns/Campaign 1/index|Campaign 1 Hub]] or [[index|Home]].",
        "",
    ]
    for heading, lo, hi in movements:
        group = [e for e in entries if lo <= e[0] <= hi]
        if not group:
            continue
        chron_lines.append(f"## {heading}")
        for _, stem, label in group:
            chron_lines.append(f"* [[{stem}]]{label}")
        chron_lines.append("")
    save("Campaigns/Campaign 1/Chronicles/index.md", "\n".join(chron_lines))

    # 2. NPCs/index.md
    npc_dir = CONTENT / "Campaigns/Campaign 1/NPCs"
    buckets: dict[str, list[str]] = {
        "Deities & Celestials": [],
        "Companions & Familiars": [],
        "Antagonists": [],
        "Key Allies & Other Figures": [],
    }
    for f in sorted(npc_dir.glob("*.md")):
        if f.name.lower() == "index.md":
            continue
        fm = read_fm(f)
        tags = [str(t).lower() for t in (fm.get("tags") or [])]
        etype = str(fm.get("type") or "").lower()
        if etype == "deity" or "deity" in tags or "celestial" in tags:
            buckets["Deities & Celestials"].append(f.stem)
        elif "familiar" in tags or "animal-companion" in tags or "companion" in tags:
            buckets["Companions & Familiars"].append(f.stem)
        elif "antagonist" in tags or "villain" in tags:
            buckets["Antagonists"].append(f.stem)
        else:
            buckets["Key Allies & Other Figures"].append(f.stem)

    npc_lines = [
        "---",
        "title: Key Figures & NPCs",
        "---",
        "",
        "# Key Figures & NPCs",
        "",
        "Directory of deities, allies, antagonists, and companions encountered in Campaign 1. Return to [[Campaigns/Campaign 1/index|Campaign 1 Hub]].",
        "",
    ]
    for bname, items in buckets.items():
        if not items:
            continue
        npc_lines.append(f"## {bname} ({len(items)})")
        for stem in sorted(items):
            npc_lines.append(f"* [[{stem}]]")
        npc_lines.append("")
    save("Campaigns/Campaign 1/NPCs/index.md", "\n".join(npc_lines))

    # 3. Events, Quests, Sessions
    for folder, title, desc in [
        ("Campaigns/Campaign 1/Events", "Major Confrontations & Events", "Key battles, trials, and turning points from Campaign 1."),
        ("Campaigns/Campaign 1/Quests", "Active Missions & Quests", "Tracked contracts, objectives, and ongoing story threads."),
        ("Campaigns/Campaign 1/Sessions", "Session Logs", "Chronological out-of-character session logs."),
    ]:
        d = CONTENT / folder
        if not d.exists():
            continue
        items = sorted(f.stem for f in d.glob("*.md") if f.name.lower() != "index.md")
        lines = [
            "---",
            f"title: {title}",
            "---",
            "",
            f"# {title}",
            "",
            f"{desc} Return to [[Campaigns/Campaign 1/index|Campaign 1 Hub]].",
            "",
        ]
        for stem in items:
            lines.append(f"* [[{stem}]]")
        save(f"{folder}/index.md", "\n".join(lines))

    # 4. World/Grimmora/Locations/index.md
    loc_root = CONTENT / "World/Grimmora/Locations"
    subfolders = [
        ("Cities", "Cities"),
        ("Towns", "Towns"),
        ("Villages", "Villages"),
        ("Districts", "Districts"),
        ("Dungeons-and-Lairs", "Dungeons & Lairs"),
        ("Landmarks", "Landmarks"),
        ("Buildings", "Buildings, Taverns & Ships"),
    ]
    loc_lines = [
        "---",
        "title: Locations of Grimmora",
        "---",
        "",
        "# Locations of Grimmora",
        "",
        "Atlas of every city, town, village, dungeon, landmark, and notable building across [[World/Grimmora/index|Grimmora]]. See also [[World/Grimmora/Regions/index|Regions]].",
        "",
    ]
    for sub, heading in subfolders:
        d = loc_root / sub
        if not d.exists():
            continue
        items = sorted(f.stem for f in d.glob("*.md") if f.name.lower() != "index.md")
        if not items:
            continue
        loc_lines.append(f"## {heading} ({len(items)})")
        for stem in items:
            loc_lines.append(f"* [[{stem}]]")
        loc_lines.append("")
    save("World/Grimmora/Locations/index.md", "\n".join(loc_lines))

    # 5. World/Grimmora/{Regions,Items,Organizations,Concepts}/index.md
    for folder, title, desc in [
        ("World/Grimmora/Regions", "Regions of Grimmora", "Major kingdoms, territories, and geographic regions of [[World/Grimmora/index|Grimmora]]."),
        ("World/Grimmora/Items", "Items & Artifacts", "Notable magic items, clues, relics, and artifacts recovered or sought during the campaign."),
        ("World/Grimmora/Organizations", "Organizations & Houses", "Noble houses, guilds, orders, and factions operating across [[World/Grimmora/index|Grimmora]]."),
        ("World/Grimmora/Concepts", "Lore & Concepts", "Deities, curses, magical phenomena, and worldbuilding notes."),
    ]:
        d = CONTENT / folder
        if not d.exists():
            continue
        items = sorted(f.stem for f in d.glob("*.md") if f.name.lower() != "index.md")
        lines = [
            "---",
            f"title: {title}",
            "---",
            "",
            f"# {title}",
            "",
            f"{desc} Return to [[World/Grimmora/index|Grimmora Hub]].",
            "",
        ]
        for stem in items:
            lines.append(f"* [[{stem}]]")
        save(f"{folder}/index.md", "\n".join(lines))

    return changed


def refresh_latest_links(entries: list[tuple[int, str, str]], dry_run: bool = False) -> list[str]:
    if not entries:
        return []
    changed: list[str] = []
    latest_stem = entries[-1][1]

    # content/index.md
    root_idx = CONTENT / "index.md"
    if root_idx.exists():
        rt = root_idx.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
        rt = re.sub(r"\*\*Latest Entry:\*\*\s*\[\[Entry \d+\]\]", f"**Latest Entry:** [[{latest_stem}]]", rt)

        recent_lines = ["> [!example]- Recent Chronicle Archive"]
        for _, stem, label in reversed(entries[-5:]):
            recent_lines.append(f"> * [[{stem}]]{label}")
        recent_lines.append(f"> * **[[Campaigns/Campaign 1/Chronicles/index|Browse all {len(entries)} Chronicles ?]]**")
        recent_block = "\n".join(recent_lines)
        rt = re.sub(
            r"> \[!example\]- Recent Chronicle Archive\n(?:> .*\n?)+",
            recent_block + "\n",
            rt,
            count=1,
        )
        if write_if_changed(root_idx, rt, dry_run=dry_run):
            changed.append("content/index.md")

    # content/World/Grimmora/index.md
    gi = CONTENT / "World/Grimmora/index.md"
    if gi.exists():
        gt = gi.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
        gt = re.sub(r"\[\[Entry \d+\|Most Recent Chronicle Entry\]\]", f"[[{latest_stem}|Most Recent Chronicle Entry]]", gt)
        gt = re.sub(r"Last updated:\s*\[\[Entry \d+\]\]", f"Last updated: [[{latest_stem}]]", gt)
        if write_if_changed(gi, gt, dry_run=dry_run):
            changed.append("content/World/Grimmora/index.md")

    return changed


def query_ollama_state(entry_stem: str, entry_text: str, current_block: str, model: str, url: str) -> dict:
    prompt = f"""You are updating the "State of the Campaign" callout for a D&D wiki after a new session.
Return ONLY valid JSON with exactly these three string keys:
  "current_location": short location string (may use [[Wikilinks]] from the entry),
  "immediate_goal": one concise sentence describing the party's immediate next objective,
  "day": day number or string (keep the previous day if no new day passed, otherwise increment).

Previous State of the Campaign:
{current_block}

Latest Chronicle ({entry_stem}):
{entry_text[:6000]}
"""
    payload = json.dumps({
        "model": model,
        "prompt": prompt,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.1},
    }).encode("utf-8")

    req = urllib.request.Request(
        f"{url.rstrip('/')}/api/generate",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return json.loads(data["response"])


def update_campaign_state(entries: list[tuple[int, str, str]], entry_override: str | None, apply_yes: bool, model: str, url: str) -> bool:
    root_idx = CONTENT / "index.md"
    if not root_idx.exists() or not entries:
        return False
    raw = root_idx.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    m = re.search(r"(> \[!info\] State of the Campaign\n(?:> .*\n?)+)", raw)
    if not m:
        print("State of the Campaign callout not found in content/index.md")
        return False

    current_block = m.group(1).strip()
    target_stem = entry_override or entries[-1][1]
    entry_path = CONTENT / "Campaigns/Campaign 1/Chronicles" / f"{target_stem}.md"
    if not entry_path.exists():
        print(f"Chronicle not found: {entry_path}")
        return False

    print(f"Querying local Ollama ({model}) using {target_stem}...")
    try:
        proposal = query_ollama_state(target_stem, entry_path.read_text(encoding="utf-8-sig"), current_block, model, url)
    except (urllib.error.URLError, TimeoutError, KeyError, json.JSONDecodeError) as exc:
        print(f"Ollama state update skipped ({exc})")
        return False

    new_block = "\n".join([
        "> [!info] State of the Campaign",
        f"> **Current Location:** {proposal.get('current_location', '').strip()}",
        f"> **Immediate Goal:** {proposal.get('immediate_goal', '').strip()}",
        f"> **Day:** {proposal.get('day', '').strip()}",
    ])

    print("\n--- Proposed State of the Campaign ---")
    print(new_block)
    print("--------------------------------------")

    if not apply_yes:
        print("(Preview only ? re-run with --yes to write this to content/index.md)")
        return False

    updated = raw[:m.start(1)] + new_block + "\n" + raw[m.end(1):]
    return write_if_changed(root_idx, updated, dry_run=False)


def main() -> None:
    cfg = load_config()
    default_model = (cfg.get("ollama") or {}).get("model") or cfg.get("model") or "llama3.1"
    default_url = (cfg.get("ollama") or {}).get("url") or "http://localhost:11434"

    ap = argparse.ArgumentParser(description="Rebuild Quartz index hubs and optionally update State of the Campaign via Ollama.")
    ap.add_argument("--dry-run", action="store_true", help="Report what would change without writing hub files.")
    ap.add_argument("--update-state", action="store_true", help="Use local Ollama to propose a new State of the Campaign block.")
    ap.add_argument("--entry", default=None, help="Specific entry stem for --update-state (default: latest Entry NN).")
    ap.add_argument("--yes", action="store_true", help="Write the Ollama-proposed State of the Campaign to content/index.md.")
    ap.add_argument("--model", default=default_model, help=f"Ollama model name (default: {default_model}).")
    ap.add_argument("--ollama-url", default=default_url, help=f"Ollama base URL (default: {default_url}).")
    args = ap.parse_args()

    entries = collect_entries()
    changed = rebuild_folder_hubs(entries, dry_run=args.dry_run)
    changed += refresh_latest_links(entries, dry_run=args.dry_run)

    if changed:
        verb = "Would update" if args.dry_run else "Updated"
        print(f"{verb} {len(changed)} file(s):")
        for c in changed:
            print(f"  - {c}")
    else:
        print(f"All folder hubs and latest-entry links are already up to date ({len(entries)} entries).")

    if args.update_state:
        if update_campaign_state(entries, args.entry, args.yes, args.model, args.ollama_url):
            print("Applied State of the Campaign update -> content/index.md")


if __name__ == "__main__":
    main()
