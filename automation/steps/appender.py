import re
import json
from pathlib import Path
from automation.ollama_client import load_config


def load_manifest(manifest_path: str = "automation/manifest.json") -> dict:
    path = Path(manifest_path)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"entities": [], "by_name": {}, "by_alias": {}}


def resolve_entity(canonical_name: str, manifest: dict) -> dict | None:
    """Finds an entity's manifest record (path + type) by canonical name."""
    norm_name = canonical_name.strip().lower()

    by_name = manifest.get("by_name", {})
    if norm_name in by_name:
        return by_name[norm_name]

    # Fallback: linear scan over entities (in case by_name index is stale/missing)
    for entity in manifest.get("entities", []):
        if entity.get("canonical_name", "").strip().lower() == norm_name:
            return entity

    by_alias = manifest.get("by_alias", {})
    if norm_name in by_alias:
        target_canonical = by_alias[norm_name]
        return resolve_entity(target_canonical, manifest)

    return None


def find_header_index(lines: list[str], header_variants: list[str]) -> tuple[int | None, str | None]:
    """Returns (line_index, matched_header_text) for the first header variant found in the file."""
    for variant in header_variants:
        target = variant.strip().lower()
        for i, line in enumerate(lines):
            if line.strip().lower() == target:
                return i, variant
    return None, None


def find_section_end(lines: list[str], header_index: int) -> int:
    """Finds the line index where the current section ends (next heading of any level, or EOF)."""
    heading_pattern = re.compile(r'^#{1,6}\s')
    for i in range(header_index + 1, len(lines)):
        if heading_pattern.match(lines[i].strip()):
            return i
    return len(lines)


def insert_summary_bullet(text: str, header_variants: list[str], bullet_text: str) -> tuple[str, bool, str]:
    """
    Inserts bullet_text at the end of the target section (defined by header_variants),
    NOT at the bottom of the file. Returns (new_text, changed, status_message).
    """
    lines = text.replace("\r\n", "\n").split("\n")

    header_index, matched_header = find_header_index(lines, header_variants)
    if header_index is None:
        return text, False, f"none of the target headers {header_variants} were found"

    # Idempotency: skip if this exact bullet is already present anywhere in the file
    if bullet_text.strip() in [line.strip() for line in lines]:
        return text, False, "bullet already present (skipped duplicate)"

    section_end = find_section_end(lines, header_index)

    # Walk backward from the section end, skipping trailing blank lines,
    # so the bullet lands after the last real line of content in the section.
    insert_at = section_end
    while insert_at > header_index + 1 and lines[insert_at - 1].strip() == "":
        insert_at -= 1

    if insert_at == header_index + 1:
        # Section is empty (header directly followed by next section/EOF)
        new_block = ["", bullet_text]
    else:
        new_block = [bullet_text]

    new_lines = lines[:insert_at] + new_block + lines[insert_at:]
    return "\n".join(new_lines), True, f"inserted under '{matched_header}'"


def append_updates(updates: list[dict], config_path: str = "automation/config.yaml") -> dict:
    """
    Takes the 'updates' list produced by classifier.py (each with canonical_name + summary)
    and writes each summary bullet into the correct section of the entity's page.
    """
    config = load_config(config_path)
    manifest_path = config.get("paths", {}).get("manifest_file", "automation/manifest.json")
    manifest = load_manifest(manifest_path)
    target_headers_cfg = config.get("target_headers", {})

    results = {"written": [], "skipped": []}

    for update in updates:
        canonical_name = update.get("canonical_name", "").strip()
        summary = update.get("summary", "").strip()

        if not canonical_name or not summary:
            results["skipped"].append({"canonical_name": canonical_name, "reason": "missing name or summary"})
            continue

        entity = resolve_entity(canonical_name, manifest)
        if not entity:
            print(f"⚠️ Could not resolve '{canonical_name}' in manifest, skipping.")
            results["skipped"].append({"canonical_name": canonical_name, "reason": "not found in manifest"})
            continue

        entity_type = entity.get("type", "unknown")
        header_cfg = target_headers_cfg.get(entity_type)
        if not header_cfg:
            print(f"⚠️ No configured target_headers for type '{entity_type}' ({canonical_name}), skipping.")
            results["skipped"].append({"canonical_name": canonical_name, "reason": f"unmapped type '{entity_type}'"})
            continue

        header_variants = [header_cfg["primary"]] + header_cfg.get("alternates", [])

        file_path = Path(entity["relative_path"])
        if not file_path.exists():
            print(f"⚠️ File not found for '{canonical_name}': {file_path}")
            results["skipped"].append({"canonical_name": canonical_name, "reason": f"file missing: {file_path}"})
            continue

        original_text = file_path.read_text(encoding="utf-8")
        new_text, changed, status = insert_summary_bullet(original_text, header_variants, summary)

        if changed:
            file_path.write_text(new_text, encoding="utf-8")
            print(f"✅ {canonical_name}: {status} ({file_path})")
            results["written"].append({"canonical_name": canonical_name, "file": str(file_path), "status": status})
        else:
            print(f"⚠️ {canonical_name}: {status} ({file_path})")
            results["skipped"].append({"canonical_name": canonical_name, "reason": status})

    return results


if __name__ == "__main__":
    # Sanity unit test using an in-memory sample, mirroring the structure of a real NPC page.
    sample_page = """---
type: npc
aliases: []
---

# Captain Voss

## Overview
A gruff harbormaster in Durvish City.

## History
* **[[Entry 12]] (First Meeting):** The party first encountered Voss at the docks.
* **[[Entry 30]] (Smuggling Ring):** Voss revealed he'd been laundering goods for the Ashen Hand.

## Notes
Some unrelated notes here.
"""

    new_bullet = "* **[[Entry 46]] (Grey Pearl Warning):** Voss warned Gage the Grey Pearl was cursed."

    updated_text, changed, status = insert_summary_bullet(
        sample_page,
        header_variants=["## History", "## Campaign History", "## Biography"],
        bullet_text=new_bullet,
    )

    print("=== APPENDER SANITY TEST ===")
    print(f"Changed: {changed} | Status: {status}\n")
    print(updated_text)

    assert changed, "Expected bullet to be inserted"
    assert new_bullet in updated_text, "Bullet text missing from output"
    assert "## Notes\nSome unrelated notes here." in updated_text, "Bullet leaked into wrong section"
    assert updated_text.index(new_bullet) < updated_text.index("## Notes"), "Bullet inserted after target section"

    # Idempotency check: re-running with the same bullet should be a no-op
    reapplied_text, changed_again, status_again = insert_summary_bullet(
        updated_text,
        header_variants=["## History", "## Campaign History", "## Biography"],
        bullet_text=new_bullet,
    )
    assert not changed_again, "Duplicate bullet should not be inserted twice"

    print("\n✅ All appender sanity tests passed!")