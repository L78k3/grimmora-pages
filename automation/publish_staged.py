#!/usr/bin/env python3
"""Publish staged chronicle entries, entity stubs, and updated pages from
_inbox/out/ into content/, refresh automation/manifest.json, rebuild all
Quartz index.md hubs (with optional Ollama State of the Campaign update),
and clear _inbox/out/.

Usage:
  python automation/publish_staged.py --dry-run
  python automation/publish_staged.py --update-state --yes
  python automation/publish_staged.py --update-state --yes --push
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

VAULT = Path(__file__).resolve().parent.parent
CONTENT = VAULT / "content"
AUTOMATION = VAULT / "automation"

sys.path.insert(0, str(AUTOMATION))
import ingest_step1


def collect_staged_files(staged_dir: Path, campaign: str) -> list[tuple[Path, Path, str]]:
    """Return list of (src, dest, category) for everything staged in _inbox/out/."""
    plan: list[tuple[Path, Path, str]] = []
    if not staged_dir.exists():
        return plan

    # 1. Top-level Entry NN.md chronicles
    chron_dest = CONTENT / "Campaigns" / campaign / "Chronicles"
    for f in sorted(staged_dir.glob("Entry *.md")):
        plan.append((f, chron_dest / f.name, "chronicle"))

    # 2. New entity stubs (mirrored under new_pages/ or stubs/)
    for sub in ("new_pages", "stubs"):
        sub_dir = staged_dir / sub
        if sub_dir.exists():
            for f in sorted(sub_dir.rglob("*.md")):
                rel = f.relative_to(sub_dir)
                plan.append((f, CONTENT / rel, "stub"))

    # 3. Updated pages (mirrored under updated_pages/)
    upd_dir = staged_dir / "updated_pages"
    if upd_dir.exists():
        for f in sorted(upd_dir.rglob("*.md")):
            rel = f.relative_to(upd_dir)
            plan.append((f, CONTENT / rel, "updated_page"))

    return plan


def clear_staged(staged_dir: Path) -> None:
    if not staged_dir.exists():
        return
    for item in staged_dir.iterdir():
        if item.is_dir():
            shutil.rmtree(item)
        else:
            item.unlink()


def run_cmd(cmd: list[str], cwd: Path = VAULT) -> None:
    print(f"$ {' '.join(cmd)}")
    res = subprocess.run(cmd, cwd=cwd)
    if res.returncode != 0:
        sys.exit(res.returncode)


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Publish staged files from _inbox/out/ into content/ and rebuild indexes."
    )
    ap.add_argument("--staged", default="_inbox/out", help="Staged output directory (default: _inbox/out).")
    ap.add_argument("--campaign", default="Campaign 1", help="Campaign folder for chronicles (default: Campaign 1).")
    ap.add_argument("--dry-run", action="store_true", help="Preview actions without copying, clearing, or committing.")
    ap.add_argument("--update-state", action="store_true", help="Ask local Ollama to update State of the Campaign.")
    ap.add_argument("--yes", action="store_true", help="Write Ollama's proposed State of the Campaign to content/index.md.")
    ap.add_argument("--keep-staged", action="store_true", help="Keep files in _inbox/out/ after publishing.")
    ap.add_argument("--commit", action="store_true", help="Git add and commit content/ + automation/manifest.json.")
    ap.add_argument("--push", action="store_true", help="Implies --commit, then git push origin v4.")
    ap.add_argument("--message", default=None, help="Custom git commit message.")
    args = ap.parse_args()

    staged_dir = (VAULT / args.staged).resolve()
    plan = collect_staged_files(staged_dir, args.campaign)

    if not plan:
        print(f"Nothing staged in {args.staged} (no Entry *.md, stubs, or updated_pages found).")
        return

    entries_published = [src.stem for src, _, cat in plan if cat == "chronicle"]
    verb = "Would copy" if args.dry_run else "Copying"
    print(f"{verb} {len(plan)} staged file(s) into content/:")
    for src, dest, cat in plan:
        rel_dest = dest.relative_to(VAULT)
        print(f"  [{cat:<12}] {src.name} -> {rel_dest}")
        if not args.dry_run:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)

    # Refresh automation/manifest.json
    if args.dry_run:
        print("[dry-run] Would refresh automation/manifest.json")
    else:
        ents = ingest_step1.build_manifest(VAULT)
        mp = AUTOMATION / "manifest.json"
        mp.write_text(json.dumps(ents, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        print(f"Refreshed automation/manifest.json ({len(ents)} entities)")

    # Rebuild Quartz index.md hubs (Campaign 1 / Grimmora only for now)
    if args.campaign == "Campaign 1":
        rebuild_cmd = [sys.executable, str(AUTOMATION / "rebuild_indexes.py")]
        if args.dry_run:
            rebuild_cmd.append("--dry-run")
        if args.update_state:
            rebuild_cmd.append("--update-state")
            if args.yes and not args.dry_run:
                rebuild_cmd.append("--yes")
        run_cmd(rebuild_cmd)
    else:
        print(f"Skipping Campaign 1 index rebuild for {args.campaign}.")

    # Clear _inbox/out/
    if args.dry_run:
        print(f"[dry-run] Would clear {args.staged}")
    elif args.keep_staged:
        print(f"Kept staged files in {args.staged} (--keep-staged)")
    else:
        clear_staged(staged_dir)
        print(f"Cleared {args.staged}")

    # Optional git commit / push
    if (args.commit or args.push) and not args.dry_run:
        if args.message:
            msg = args.message
        elif entries_published:
            label = ", ".join(entries_published)
            msg = f"Publish {label} and rebuild campaign indexes"
        else:
            msg = "Publish staged wiki updates and rebuild campaign indexes"
        run_cmd(["git", "add", "content/", "automation/manifest.json"])
        run_cmd(["git", "commit", "-m", msg])
        if args.push:
            run_cmd(["git", "push", "origin", "v4"])


if __name__ == "__main__":
    main()
