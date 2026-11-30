"""Project the stored article to translation passages; never fetch a destination."""

from bisect import bisect_right
from dataclasses import dataclass
import re

from markdown_it import MarkdownIt
from markdown_it.rules_inline import autolink, image, link


_MD = MarkdownIt("commonmark")
_MD.validateLink = lambda _: True  # Even data images must be recognized and removed.
_EXTRA = re.compile(
    r"(?P<marker>\[Image reference unavailable: (?:\\.|[^\]\\])*\]|\[Embedded visual or media not captured\])"
    r"""|</?(?:img|a)\b(?:[^>"']|"[^"]*"|'[^']*')*>|data:image/[^\s<>"'\[\]]+""", re.I)
_ANCHOR = "![]()"  # Local Markdown only. Its original image is identified by offset, never by URL.


@dataclass(frozen=True)
class Edit:
    start: int
    end: int
    image: bool = False


def _capture(rule):
    def record(state, silent):
        start = state.pos
        if not rule(state, silent):
            return False
        if not silent and state.src is state.env["raw"]:
            edits, end = state.env["edits"], state.pos
            if rule is image:
                edits.append(Edit(start, end, True))
            else:
                # Keep the visible label (including nested formatting), or the
                # visible URL of an autolink. Only the enclosing syntax is local.
                close = state.md.helpers.parseLinkLabel(state, start, True) if rule is link else end-1
                edits.extend((Edit(start, start+1), Edit(close, end)))
        return True
    return record


for _name, _rule in (("image", image), ("link", link), ("autolink", autolink)):
    _MD.inline.ruler.at(_name, _capture(_rule))


def _edits_and_paragraphs(text):
    if not any(key in text for key in ("[", "<")) and "data:image/" not in text.lower():
        return [], []
    env, blocks = {"raw": text, "edits": []}, []
    lines = [0, *(m.end() for m in re.finditer(r"\r\n?|\n", text)), len(text)]
    _MD.block.parse(text.replace("\r\n", "\n").replace("\r", "\n"), _MD, env, blocks)
    spans = env["edits"]
    for definition in (*env.get("references", {}).values(), *env.get("duplicate_refs", ())):
        a, b = definition["map"]
        spans.append(Edit(lines[a], lines[b]))
    _MD.inline.parse(text, _MD, env, [])
    # Definitions can contain other apparent markup. Keep only the outer span;
    # scan actual gaps, not image alt text or the contents of a link destination.
    edits, last = [], 0
    def extras(a, b):
        return (Edit(m.start(), m.end(), m.lastgroup == "marker") for m in _EXTRA.finditer(text, a, b))
    for edit in sorted(spans, key=lambda e:(e.start, -e.end)):
        if edit.start < last:
            continue
        edits.extend(extras(last, edit.start))
        edits.append(edit)
        last = edit.end
    edits.extend(extras(last, len(text)))
    paragraphs = [(lines[t.map[0]], lines[t.map[1]]) for i, t in enumerate(blocks)
                  if t.type == "inline" and blocks[i-1].type == "paragraph_open"]
    return edits, paragraphs


class ArticleMarkup:
    def __init__(self, text):
        self.raw = text
        self.edits, paragraphs = _edits_and_paragraphs(text)
        self.ends = [e.end for e in self.edits]
        self.figures = {}
        previous = offset = 0
        for a, b in paragraphs:
            images, last = [], a
            i = bisect_right(self.ends, a)
            while i < len(self.edits) and self.edits[i].start < b:
                e = self.edits[i]
                if e.start < a or e.end > b or text[last:e.start].strip():
                    break
                if e.image:
                    images.append(e.start)
                last, i = e.end, i+1
            if text[last:b].strip():
                continue
            for pos in images:
                offset += len(text[previous:pos].encode("utf-16-le")) // 2
                self.figures[pos] = offset
                previous = pos

    def project(self, start=0, end=None, *, legacy=False):
        """Slice the original offsets before projection when resuming a paid checkpoint."""
        text = self.raw
        end = len(text) if end is None else end
        last, i = start, bisect_right(self.ends, start)
        fragments, prose, offsets = [], [], []
        join_after_image = False
        def append_prose(value):
            nonlocal join_after_image
            if value:
                if join_after_image and prose and prose[-1][-1].isalnum() and value[0].isalnum():
                    prose.append(" ")
                prose.append(value)
                join_after_image = False
        while i < len(self.edits) and self.edits[i].start < end:
            e = self.edits[i]
            append_prose(text[last:e.start])
            if e.start in self.figures and start <= e.start and e.end <= end:
                fragments.extend(("".join(prose), text[e.start:e.end] if legacy else _ANCHOR))
                offsets.append(self.figures[e.start])
                prose.clear()
                join_after_image = False
            elif e.image:
                join_after_image = True
            last, i = min(e.end, end), i+1
        append_prose(text[last:end])
        fragments.append("".join(prose))
        return tuple(fragments), tuple(offsets)
