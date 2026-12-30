#!/usr/bin/env python3
"""
Which words differ between Tony's .docx and a finished Entry NN.md?
Links, frontmatter, '# Entry' and '##' markers are removed first, so what is left is TEXT EDITS.

  python automation/compare_entry.py "DnD 44.docx" "content/Campaigns/Campaign 1/Chronicles/Entry 44.md"
"""
import difflib, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import ingest_step1 as m

MDLINK = re.compile(r"\[([^\]]+)\]\((?:[^()\s]|\([^()]*\))*\)")


def q(s):  # quote/dash style only
    return (s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"')
             .replace("\u201d", '"').replace("\u2013", "-").replace("\u2014", "-"))


def load(path):
    try:
        return "\n\n".join(t for t, _ in m.read_docx(path)), ""
    except SystemExit as e:                       # formatting the strict reader refuses (older docs)
        import docx
        d = docx.Document(str(path))
        text = "\n\n".join(p.text for p in d.paragraphs if p.text.strip())
        why = str(e).split(": ", 1)[-1][:60]
        return text, f" [plain-text fallback: {why}]"


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    text, note = load(Path(sys.argv[1]))
    a = text.split()
    txt = Path(sys.argv[2]).read_text(encoding="utf-8-sig")
    txt = re.sub(r"\A---\r?\n.*?\r?\n---\r?\n", "", txt, flags=re.S)
    txt = re.sub(r"^# Entry.*$", "", txt, flags=re.M)
    txt = re.sub(r"^#{1,6} ", "", txt, flags=re.M)
    txt = MDLINK.sub(r"\1", txt)
    txt = m.LINK_RE.sub(lambda x: x.group(2) or x.group(1), txt)
    b = txt.split()
    ops = [o for o in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if o[0] != "equal"]
    style = [o for o in ops if o[0] == "replace" and q(" ".join(a[o[1]:o[2]])) == q(" ".join(b[o[3]:o[4]]))]
    real = [o for o in ops if o not in style]
    nreal = sum(max(o[2] - o[1], o[4] - o[3]) for o in real)       # words touched, not just chunks
    print(f"docx words {len(a)} | entry words {len(b)} ({len(b)*100//max(len(a),1)}%) | "
          f"{len(real)} real edits touching {nreal} words = {nreal*100/max(len(a),1):.1f}% of the text | "
          f"{len(style)} quote/dash only{note}")
    for tag, i1, i2, j1, j2 in real[:40]:
        print(f"\n[{tag}] ...{' '.join(a[max(0,i1-6):i1])} >>> DOCX: {' '.join(a[i1:i2])!r}"
              f" | ENTRY: {' '.join(b[j1:j2])!r} <<< {' '.join(a[i2:i2+6])}...")
    if len(real) > 40:
        print(f"\n... {len(real)-40} more")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    main()
