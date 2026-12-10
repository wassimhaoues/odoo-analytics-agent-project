#!/usr/bin/env python3
"""Check that every number in the report chapters is backed by evidence.

Adapted from the claim-evidence-audit idea of PaperOrchestra (MIT,
github.com/Ar9av/PaperOrchestra): numbers in the text must come from somewhere. Standard
library only, our own code.

A number in a chapter is SUPPORTED when either
  - its sentence (or table row) carries a \\cite{...}, or
  - it appears in report/evidence.md, our evidence log: one line per measured or sourced
    value, with where it comes from (command, test output, file path).
Otherwise it is reported as UNSUPPORTED with file and line.

Ignored: numbers inside \\cite/\\ref/\\label/\\todo/\\gls/\\url/\\texttt/\\path, LaTeX lengths (3cm, 0.4\\textwidth),
numbers glued to letters (GA4, p99, Recall@20, H2), enumerators (1), years 1900-2099,
0/1, section references (§5) and TikZ drawings (coordinates).

Fix an UNSUPPORTED number by citing its source, adding it to evidence.md WITH its real source,
or softening the sentence. Never add a value to evidence.md to make this pass.

Exit 0 = all numbers supported, 1 = unsupported numbers found.
Usage:  python3 scripts/report/claim_audit.py [chapter.tex ...]
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "report"
STRIP = re.compile(r"\\(cite[a-z]*|ref|pageref|label|todo|gls[a-z]*|url|input|include"
                   r"|addcontentsline|caption\[|texttt|path)\s*(\[[^\]]*\])?\{[^{}]*\}")
NUMBER = re.compile(r"(?<![\w@.\-$])\$?(\d+(?:[.,]\d+)?)(?![\w@]|\.\d)")
LENGTH = re.compile(r"\d+(?:\.\d+)?\s*(cm|mm|pt|em|ex)\b|\d*\.?\d+\\(text|line)width")


def evidence_values():
    path = ROOT / "evidence.md"
    if not path.exists():
        return set()
    values = set()
    for line in path.read_text().splitlines():
        if line.lstrip().startswith(("-", "|")):
            values.update(n.replace(",", "") for n in re.findall(r"\d+(?:[.,]\d+)?", line))
    return values


def units(text):
    """Yield (line number, unit): each table row, and each sentence or \\item of a paragraph."""
    lines = text.splitlines()
    para, para_start = [], 0
    in_tikz = False
    for lineno, line in enumerate(lines + [""], 1):
        code = "" if line.lstrip().startswith("%") else re.sub(r"(?<!\\)%.*", "", line)
        if "\\begin{tikzpicture}" in code:
            in_tikz = True
        if in_tikz:
            in_tikz = "\\end{tikzpicture}" not in code
            code = ""  # drawing coordinates, not claims
        if re.match(r"\s*\\(begin|end)\{tabular", code):
            code = ""  # column spec, not prose
        if "&" in code:
            yield lineno, code
            continue
        if code.strip():
            if not para:
                para_start = lineno
            para.append((lineno, code))
            continue
        if para:
            joined = ""
            offsets = []
            for ln, c in para:
                offsets.append((len(joined), ln))
                joined += c + " "
            for m in re.finditer(r"(?:\\item|^|(?<=[.;:!?])\s+)(.+?)(?=(?<=[.;:!?])\s+[A-Z\\]|\\item|$)",
                                 joined):
                pos = m.start(1)
                ln = max(o[1] for o in offsets if o[0] <= pos) if offsets else para_start
                yield ln, m.group(1)
            para = []


def audit(path, evidence):
    problems = []
    for lineno, unit in units(path.read_text()):
        cited = "\\cite" in unit
        clean = LENGTH.sub(" ", STRIP.sub(" ", unit))
        clean = re.sub(r"\(\d\)", " ", clean)  # enumerators (1) (2)
        clean = re.sub(r"§~?\d+(\.\d+)*", " ", clean)  # section references
        for raw in NUMBER.findall(clean):
            value = raw.replace(",", "")
            if value in {"0", "1"} or (len(value) == 4 and value.isdigit()
                                       and 1900 <= int(value) <= 2099):
                continue
            if cited or value in evidence:
                continue
            problems.append((lineno, raw, " ".join(unit.split())[:90]))
    return problems


def main(argv):
    files = [Path(a) for a in argv] or sorted(ROOT.glob("chapters/*.tex"))
    evidence = evidence_values()
    total = 0
    for path in files:
        for lineno, raw, ctx in audit(path, evidence):
            total += 1
            print(f"UNSUPPORTED {path.relative_to(ROOT.parent)}:{lineno}  {raw}  | {ctx}")
    print(f"{total} unsupported number(s)" if total else "all numbers supported")
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
