#!/usr/bin/env python3
"""Flatten a document into one self-contained .tex file for journal upload.

    latexmk -pdf main.tex && python3 flatten.py main.tex main_single.tex

Every \\input is expanded, the bibliography is replaced by the built .bbl, the plot data
of figdata/*.dat are embedded as pgfplots tables, and only the number macros that the text
uses are kept. Images loaded with \\includegraphics remain separate files."""
import re
import sys
from pathlib import Path

src, dst = Path(sys.argv[1]), Path(sys.argv[2])
here = src.parent
INPUT = re.compile(r"\\(?:input|floatinput|secinput)\{([^}]+)\}")


RAW = src.read_text()
ACM = "\\acmtrue" in RAW            # the conference wrapper: keep its branch and its moved sections
mv = re.search(r"^\\moved\{([^}]*)\}", RAW, re.M)
MOVED = set(mv.group(1).split(",")) if mv else set()


def strip_comments(s):
    out = []
    for line in s.split("\n"):
        if line.lstrip().startswith("%"):
            continue
        out.append(re.sub(r"(?<!\\)%.*$", "%", line) if re.search(r"(?<!\\)%.+$", line) else line)
    return "\n".join(out)


def expand(text):
    def one(m):
        name = m.group(1)
        if not m.group(0).startswith("\\input") and name in MOVED:
            return ""                     # this version shows it in the appendix instead
        if m.group(0).startswith("\\floatinput"):
            name = "float_" + name
        if m.group(0).startswith("\\secinput"):
            name = "sec_" + name
        p = here / (name if name.endswith(".tex") else name + ".tex")
        if name == "numbers":
            return "@@NUMBERS@@"
        if not p.exists():
            raise SystemExit(f"missing {p}")
        body = re.sub(r"\\providecommand\{\\(?:secinput|floatinput|movedsummary)\}[^\n]*\n", "",
                      strip_comments(p.read_text()))
        return expand(body).rstrip("\n")
    return INPUT.sub(one, text)


def drop_acm(s):
    """Keep the journal branch of every \\ifacm ... \\else ... \\fi and drop the switch."""
    s = re.sub(r"\\ifacm(?:(?!\\ifacm|\\fi\b).)*?\\else(.*?)\\fi\b", r"\1", s, flags=re.S)
    s = re.sub(r"\\ifacm(?:(?!\\else\b).)*?\\fi\b", "", s, flags=re.S)
    return s.replace("\\newif\\ifacm\\acmfalse\n", "")


t = strip_comments(RAW)
# the wrapper's switch for moved sections is resolved here, so its macros go
t = re.sub(r"\\newcommand\{\\moved\}[^\n]*\n|\\renewcommand\{\\(?:secinput|floatinput)\}[^\n]*\n|"
           r"^\\moved\{[^}]*\}\n", "", t, flags=re.M)
t = t.replace("\\renewcommand{\\movedsummary}", "\\newcommand{\\movedsummary}")
t = t.replace("\\input{numbers}", "@@NUMBERS@@")
t = expand(t)
# wrappers that only made sense with separate files
t = re.sub(r"\\providecommand\{\\(?:secinput|floatinput)\}\[1\]\{[^\n]*\n", "", t)
t = re.sub(r"\\providecommand\{\\movedsummary\}\{\}\n", "", t)

# plot data -> embedded tables
names = {}
def table(m):
    f = m.group(1)
    if f not in names:
        names[f] = "\\data" + re.sub(r"[^A-Za-z]", "", Path(f).stem.title()) + "".join(
            "ABCDEFGHIJ"[int(c)] for c in re.findall(r"\d", Path(f).stem))
    return "{" + names[f] + "}"
t = re.sub(r"\{(figdata/[^}]+\.dat)\}", table, t)
assert len(set(names.values())) == len(names)
blocks = []
for f, n in names.items():
    rows = (here / f).read_text().strip().split("\n")
    body = [rows[0]]
    for r in rows[1:]:
        body.append(" ".join(f"{float(x):.5g}" if re.fullmatch(r"[-+0-9.eE]+", x) else x for x in r.split()))
    blocks.append("\\pgfplotstableread{\n" + "\n".join(body) + "\n}" + n)
t = t.replace("\\begin{document}", "% ---- plot data (generated from the result files) ----\n"
              + "\n".join(blocks) + "\n\n\\begin{document}", 1)
if "\\usepackage{pgfplotstable}" not in t:
    t = t.replace("\\usepackage{pgfplots}", "\\usepackage{pgfplots}\n\\usepackage{pgfplotstable}", 1)

# number macros actually used
nums = []
for line in (here / "numbers.tex").read_text().split("\n"):
    m = re.match(r"\\newcommand\{(\\[A-Za-z]+)\}", line)
    if m and re.search(re.escape(m.group(1)) + r"(?![A-Za-z])", t):
        nums.append(line)
t = t.replace("@@NUMBERS@@", "% ---- measured numbers (generated from the result files) ----\n" + "\n".join(nums))

# bibliography
bbl = src.with_suffix(".bbl").read_text()
t = re.sub(r"\\bibliographystyle\{[^}]*\}\s*\\bibliography\{[^}]*\}", lambda m: bbl.rstrip("\n"), t)
if not ACM:
    t = drop_acm(t).replace("\\movedsummary\n", "")
dst.write_text(t)
left = INPUT.findall(t)
print(f"wrote {dst.name}: {len(t.splitlines())} lines, {len(nums)} number macros, "
      f"{len(names)} data tables, unresolved inputs: {left}")
