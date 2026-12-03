"""Rebuild HTML from an outline captured by the extension on real fab.com (tag, key attributes, own text) so the parser
can be replayed against the real structure offline. Attribute values were cut at 60 chars by the capture."""
import re
from html import escape

VOID = {"img", "input", "br", "hr"}
LINE = re.compile(r"^(\s*)<(\w+)((?:\s+[\w-]+=\"[^\"]*\")*)>\s?(.*)$")


def to_html(text: str, skip_first_line: bool = True) -> str:
    lines = text.splitlines()[1 if skip_first_line else 0:]
    out, stack = [], []                                 # stack of (indent, tag)
    for ln in lines:
        m = LINE.match(ln)
        if not m:
            continue
        ind, tag, attrs, own = len(m.group(1)), m.group(2), m.group(3), m.group(4)
        while stack and stack[-1][0] >= ind:
            out.append(f"</{stack.pop()[1]}>")
        out.append(f"<{tag}{attrs}>{escape(own)}")
        if tag not in VOID:
            stack.append((ind, tag))
    while stack:
        out.append(f"</{stack.pop()[1]}>")
    return "".join(out)
