#!/usr/bin/env python3
"""One-command wrapper for ingesting a new chronicle .docx from _inbox/.

1. Finds new .docx file(s) in _inbox/ (or uses explicit file paths).
2. Runs automation/ingest_step1.py (--discover --history --review).
3. Previews staged output via automation/publish_staged.py --dry-run.
4. On confirmation, publishes to content/, updates State of the Campaign via
   local Ollama, clears _inbox/out/, and optionally commits + pushes to origin/v4.
5. Archives processed .docx file(s) to _inbox/archive/ (unless --keep-inbox).

Usage:
  python automation/run_entry.py
  python automation/run_entry.py _inbox/Entry51.docx
  python automation/run_entry.py --no-discover --no-review
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

VAULT = Path(__file__).resolve().parent.parent
AUTOMATION = VAULT / "automation"
INBOX = VAULT / "_inbox"


def find_docx_files(explicit: list[str]) -> list[Path]:
    if explicit:
        paths = [Path(p) for p in explicit]
        missing = [str(p) for p in paths if not p.exists()]
        if missing:
            sys.exit(f"File(s) not found: {', '.join(missing)}")
        return paths
    if not INBOX.exists():
        return []
    return sorted(
        p for p in INBOX.iterdir()
        if p.is_file() and p.suffix.lower() in {".docx", ".rtf"} and not p.name.startswith("~$")
    )


def run_cmd(cmd: list[str]) -> int:
    print(f"\n$ {' '.join(cmd)}")
    res = subprocess.run(cmd, cwd=VAULT)
    return res.returncode


def ask_yes_no(prompt: str, default: bool = False) -> bool:
    suffix = " [Y/n]: " if default else " [y/N]: "
    try:
        ans = input(prompt + suffix).strip().lower()
    except EOFError:
        return default
    if not ans:
        return default
    return ans in {"y", "yes"}

def audit_vault(campaign: str = "Campaign 1") -> int:
    """Check content/ for empty files, unclosed YAML, mojibake, and ambiguous Entry links."""
    root = VAULT / "content"
    moj = re.compile(
        r"\ufffd"
        r"|\u00e2\u20ac[\u2013\u2014\u2018\u2019\u201c\u201d\u2022\u2026]"
        r"|\u00c3[\u0080-\u00bf]"
    )
    bare_entry = re.compile(r"\[\[Entry \d+(?:\|[^\]]+)?\]\]")
    bad: list[str] = []
    for f in sorted(root.rglob("*.md")):
        rel = f.relative_to(VAULT).as_posix()
        raw = f.read_text(encoding="utf-8-sig", errors="replace")
        if not raw.strip():
            bad.append(f"EMPTY: {rel}")
        if raw.startswith("---") and raw.count("---") < 2:
            bad.append(f"YAML: {rel}")
        if moj.search(raw):
            bad.append(f"MOJIBAKE: {rel}")
        if campaign == "Campaign 2" and (
            rel.startswith("content/Campaigns/Campaign 2/") or rel.startswith("content/World/Vanestra/")
        ):
            if bare_entry.search(raw):
                bad.append(f"BARE_ENTRY_LINK: {rel}")
    if bad:
        print("\n".join(bad))
        return 1
    print("AUDIT OK: 0 issues")
    return 0

def find_missing_wikilinks(campaign: str = "Campaign 1") -> list[str]:
    """Return missing wikilinks (excl. embeds/assets) for the campaign scope."""
    content = VAULT / "content"
    valid: set[str] = set()
    for asset in content.rglob("*"):
        if asset.is_file() and asset.suffix.lower() != ".md":
            valid.add(asset.relative_to(content).as_posix().lower())
            valid.add(asset.name.lower())

    for md in content.rglob("*.md"):
        rel = md.relative_to(content).as_posix().removesuffix(".md").lower()
        valid.add(rel)
        valid.add(md.stem.lower())
        raw = md.read_text(encoding="utf-8-sig", errors="replace")
        fm = re.match(r"^---\s*\n(.*?)\n---", raw, flags=re.S)
        if fm:
            for m in re.finditer(r"(?m)^title:\s*[\"\']?(.+?)[\"\']?\s*$", fm.group(1)):
                valid.add(m.group(1).strip().lower())
            ab = re.search(r"(?ms)^aliases:\s*\n((?:\s*-\s*.+\n)+)", fm.group(1))
            if ab:
                for line in ab.group(1).splitlines():
                    v = re.sub(r"^\s*-\s*", "", line).strip().strip("\"\'" ).lower()
                    if v:
                        valid.add(v)

    roots = (
        [content / "Campaigns/Campaign 2", content / "World/Vanestra"]
        if campaign == "Campaign 2"
        else [content]
    )
    link_re = re.compile(r"(?<!!)\[\[([^\]|#]+)(?:#[^\]|]+)?(?:\|[^\]]+)?\]\]")
    missing: list[str] = []
    for root in roots:
        if not root.exists():
            continue
        for md in sorted(root.rglob("*.md")):
            raw = md.read_text(encoding="utf-8-sig", errors="replace")
            no_code = re.sub(r"```.*?```", "", raw, flags=re.S)
            for m in link_re.finditer(no_code):
                t = m.group(1).strip()
                t_low = t.lower()
                norm = t_low.removeprefix("content/").removesuffix(".md")
                if t_low not in valid and norm not in valid:
                    missing.append(f"{md.relative_to(VAULT).as_posix()} -> [[{t}]]")
    return missing

def main() -> None:
    ap = argparse.ArgumentParser(
        description="Stage, preview, and publish a new chronicle .docx from _inbox/."
    )
    ap.add_argument("files", nargs="*", help="Optional .docx path(s). Defaults to all *.docx in _inbox/.")
    ap.add_argument("--campaign", default="Campaign 1", help="Target campaign (e.g. 'Campaign 1' or 'Campaign 2').")
    ap.add_argument("--world", default=None, help="Target world (default: Vanestra for Campaign 2, else Grimmora).")
    ap.add_argument("--no-discover", action="store_true", help="Skip --discover on ingest_step1.py.")
    ap.add_argument("--no-history", action="store_true", help="Skip --history on ingest_step1.py.")
    ap.add_argument("--no-review", action="store_true", help="Skip --review on ingest_step1.py.")
    ap.add_argument("--no-state", action="store_true", help="Skip Ollama --update-state on publish.")
    ap.add_argument("--keep-inbox", action="store_true", help="Do not move processed .docx files to _inbox/archive/.")
    ap.add_argument("--push", action="store_true", help="Skip the push prompt and automatically commit + push after publish confirmation.")
    ap.add_argument("--no-audit", action="store_true", help="Skip post-publish UTF-8/YAML/link sanity check.")
    ap.add_argument("--strict-links", action="store_true", help="Fail audit if unresolved wikilinks are found.")
    args = ap.parse_args()

    docx_files = find_docx_files(args.files)
    if not docx_files:
        print("No .docx files found in _inbox/. Drop Entry 51.docx into _inbox/ and re-run.")
        return

    print(f"Found {len(docx_files)} chronicle file(s): {', '.join(p.name for p in docx_files)}")

    # 1. Stage with ingest_step1.py
    world = args.world or ("Vanestra" if args.campaign == "Campaign 2" else "Grimmora")
    ingest_cmd = [sys.executable, str(AUTOMATION / "ingest_step1.py"), "--campaign", args.campaign, "--world", world, *(str(p) for p in docx_files)]
    if not args.no_discover:
        ingest_cmd.append("--discover")
    if not args.no_history:
        ingest_cmd.append("--history")
    if not args.no_review:
        ingest_cmd.append("--review")

    rc = run_cmd(ingest_cmd)
    if rc != 0:
        sys.exit(f"ingest_step1.py exited with code {rc}; aborting before publish.")

    # 2. Preview staged output
    print("\n=== PREVIEW (publish_staged.py --dry-run) ===")
    rc = run_cmd([sys.executable, str(AUTOMATION / "publish_staged.py"), "--campaign", args.campaign, "--dry-run"])
    if rc != 0:
        sys.exit(rc)

    # 3. Confirm publish
    if not ask_yes_no("\nPublish staged files into content/ and rebuild all indexes?", default=False):
        print("Stopped before publish. Staged files remain in _inbox/out/ for manual review.")
        return

    do_push = args.push or ask_yes_no("Commit and push to origin/v4 after publishing?", default=True)

    pub_cmd = [sys.executable, str(AUTOMATION / "publish_staged.py"), "--campaign", args.campaign]
    if not args.no_state:
        pub_cmd += ["--update-state", "--yes"]

    rc = run_cmd(pub_cmd)
    if rc != 0:
        sys.exit(rc)

    if not args.no_audit:
        print("\n=== POST-PUBLISH AUDIT ===")
        if audit_vault(args.campaign) != 0:
            sys.exit("Audit failed; skipping push so you can fix the vault first.")

    if do_push:
        rc = run_cmd(["git", "add", "-A"])
        if rc != 0:
            sys.exit(rc)
        staged = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=VAULT)
        if staged.returncode != 0:
            rc = run_cmd(["git", "commit", "-m", f"Ingest {args.campaign} chronicle"])
            if rc != 0:
                sys.exit(rc)
        else:
            print("No staged changes to commit.")
        rc = run_cmd(["git", "push", "origin", "v4"])
        if rc != 0:
            sys.exit(rc)


    # 4. Archive processed .docx files
    if not args.keep_inbox:
        archive_dir = INBOX / "archive"
        archive_dir.mkdir(parents=True, exist_ok=True)
        for p in docx_files:
            if p.parent.resolve() == INBOX.resolve():
                dest = archive_dir / p.name
                shutil.move(str(p), str(dest))
                print(f"Archived -> _inbox/archive/{p.name}")

    print("\nDone! Vault is updated.")


if __name__ == "__main__":
    main()
