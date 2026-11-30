"""Local reading fields and cost previews. No provider calls or auth access."""

from dataclasses import dataclass
import json
import re
from typing import TYPE_CHECKING

from src.model_capabilities import capability_for

if TYPE_CHECKING:
    from src.sa.article_reader_markdown import ArticleMarkup


# Soft targets for source text, not provider prices or execution limits.
SUMMARY_TARGETS = {"anthropic": 400_000, "openai": 258_000}
SUMMARY_RESERVE = 5_120  # Fixed writer's 4096 output plus instruction/schema headroom.
STANDARD_TRANSLATION_OUTPUT = 16_384
REQUEST_RESERVE = 1024
_SCRIPT_RUN = re.compile(
    r"([a-zA-Z \t\r\n]+)|([0-9]+)|([\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+)|"
    r"([^a-zA-Z0-9 \t\r\n\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+)"
)
_PROSE = {"name", "text", "quote", "reason", "keypoints", "missing_evidence", "gaps"}
_TOKEN = re.compile(r"https?://[^\s<>\"']+|[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)*")
_REFERENCE = re.compile(r"(?:cite-|clm-|tgt-|gap-|p|i)[1-9][0-9]*")


@dataclass(frozen=True)
class Field:
    path: tuple
    # Even positions are translatable; odd positions are literal local references.
    fragments: tuple[str, ...]
    article: "ArticleMarkup | None" = None
    image_offsets: tuple[int, ...] = ()


def reading_fields(raw, *, answer=False, article_translation=False):
    if article_translation:
        from src.sa.article_reader_markdown import ArticleMarkup
        article = ArticleMarkup(raw)
        parts, offsets = article.project()
        if not any(any(map(str.isalnum, s)) for s in parts[::2]):
            raise ValueError("review_reader_no_readable_fields")
        return [Field((), parts, article, offsets)]
    if not answer:
        return [Field((), (raw,))]
    try:
        tree = json.loads(raw)
    except (ValueError, RecursionError):
        if raw.lstrip().startswith(("{", "[", "```")):
            raise ValueError("review_reader_no_readable_fields") from None
        tree = raw
    identified, fields = set(), []
    stack = [((), tree, "text")]
    while stack:
        path, value, key = stack.pop()
        if isinstance(value, dict):
            stack.extend(((*path, k), v, k) for k, v in reversed(value.items()))
        elif isinstance(value, list):
            stack.extend(((*path, n), value[n], key) for n in reversed(range(len(value))))
        elif isinstance(value, str) and value.strip():
            if key in _PROSE:
                fields.append((path, value))
            elif key == "id" or key.endswith(("_id", "_ids", "_ref", "_refs")):
                identified.add(value)
    def fragments(value):
        start = 0
        for m in _TOKEN.finditer(value):
            token = m.group()
            if token in identified or _REFERENCE.fullmatch(token) or token.startswith(("https://", "http://")):
                yield value[start:m.start()]
                yield token
                start = m.end()
        yield value[start:]
    result = [Field(path, tuple(fragments(value))) for path, value in fields]
    if not any(s.strip() for f in result for s in f.fragments[::2]):
        raise ValueError("review_reader_no_readable_fields")
    return result


def readable_text(fields):
    return "\n\n".join("".join(f.fragments[::2]).strip() for f in fields).strip()


def token_estimate(text):
    # Six units per estimated token. Keep punctuation/code and CJK distinct from prose.
    units = 0
    for match in _SCRIPT_RUN.finditer(text):
        s = match.group()
        if match.lastindex == 1:
            units += 2 * len(s)
        elif match.lastindex == 2:
            units += 3 * len(s)
        elif match.lastindex == 3:
            units += 9 * len(s)
        else:
            units += sum(max(6, 3 * len(c.encode())) for c in s)
    return (units + 5) // 6


def translation_model_limits(route):
    cap = capability_for(route.get("model") or "")
    if not cap:
        raise ValueError("review_translation_route_unavailable")
    window, output = cap.context_limit, cap.max_output
    if route.get("auth_mode") in ("claude_code_oauth", "chatgpt_oauth") and cap.subscription_context_limit:
        window = min(window, cap.subscription_context_limit)
    if route.get("auth_mode") == "claude_code_oauth":
        from src.auth_drivers.claude_agent_sdk_runtime import review_request_output_cap
        output = review_request_output_cap(cap.id, output)
    return window, output


def translation_capacity(route):
    window, output = translation_model_limits(route)
    # Budget two output tokens per estimated source token, plus working room.
    # Leave room for instructions/JSON and never reserve more than the entire window.
    baseline = min(STANDARD_TRANSLATION_OUTPUT, output, (window - REQUEST_RESERVE)//2)
    budget = min((output - REQUEST_RESERVE)//2, (window - 2*REQUEST_RESERVE)//3,
                 window - REQUEST_RESERVE - baseline)
    if budget <= 4:
        raise ValueError("review_translation_route_unavailable")
    return budget, baseline


def group_tokens(group):
    return sum(token_estimate(text) + 4 for text in group)


def translation_limit(group, baseline):
    return max(baseline, 2*group_tokens(group) + REQUEST_RESERVE)


def whole_output_room(tokens, route):
    window, output = translation_model_limits(route)
    return min(output, window - REQUEST_RESERVE - tokens)


def section_target(route):
    cap = capability_for(route.get("model") or "")
    provider = route.get("provider") or (cap.provider if cap else None)
    target = SUMMARY_TARGETS.get(provider, min(SUMMARY_TARGETS.values()))
    if cap is None:
        return target
    window = cap.context_limit
    if route.get("auth_mode") in ("chatgpt_oauth", "claude_code_oauth") and cap.subscription_context_limit:
        window = min(window, cap.subscription_context_limit)
    return min(target, max(1, window - SUMMARY_RESERVE))


def split_text(text, limit, *, utf8=False):
    # Preserve every character; prefer natural boundaries near the end. A
    # byte budget never splits a code point, even in CJK or emoji text.
    start = 0
    while start < len(text):
        end = min(start + limit, len(text))
        if utf8:
            candidate = text[start:end].encode()
            if len(candidate) > limit:
                end = start + max(1, len(candidate[:limit].decode("utf-8", "ignore")))
        if end < len(text):
            for sep in ("\n", "。", ". ", " "):
                i = text.rfind(sep, start+(end-start)//2, end)
                if i >= 0:
                    end = i + len(sep)
                    break
        yield text[start:end]
        start = end


def bisect_part(text):
    if len(text.strip()) < 2:
        raise ValueError("review_reader_cannot_split")
    middle = len(text) // 2
    for sep in ("\n", "。", ". ", " "):
        pos = text.rfind(sep, len(text)//4, middle+1)
        if pos >= 0 and text[:pos+len(sep)].strip() and text[pos+len(sep):].strip():
            return [text[:pos+len(sep)], text[pos+len(sep):]]
    middle = min(max(middle, len(text)-len(text.lstrip())+1), len(text.rstrip())-1)
    return [text[:middle], text[middle:]]


def summary_options(text, route, *, length_rejected=False, legacy=False):
    target, estimated = section_target(route), token_estimate(text)
    if legacy:  # Reconstruct precisely the input boundaries of an already-approved plan.
        size = min(2*target, max(1, len(text.encode())//2)) if length_rejected else 2*target
        sections = list(split_text(text, size, utf8=True))
    else:
        if estimated <= target:
            sections = bisect_part(text) if length_rejected else [text]
            return dict(estimated_tokens=estimated, target_tokens=target, section_count=len(sections)), sections
        sections = list(split_tokens(text, target))
        if length_rejected and len(sections) == 1:
            sections = bisect_part(sections[0])
    return dict(estimated_tokens=estimated, target_tokens=target, section_count=len(sections)), sections


def split_tokens(text, target):
    start = 0
    while start < len(text):
        lo, hi = start+1, min(len(text), start + 3*target)
        if token_estimate(text[start:hi]) <= target:
            lo = hi
        while lo < hi:
            mid = (lo+hi+1)//2
            if token_estimate(text[start:mid]) <= target:
                lo = mid
            else:
                hi = mid-1
        if lo < len(text):
            for sep in ("\n", "。", ". ", " "):
                i = text.rfind(sep, start+3*(lo-start)//4, lo)
                if i >= 0:
                    lo = i+len(sep)
                    break
        yield text[start:lo]
        start = lo


class TranslationPlan:
    """Only the texts travel. Paths, original identifiers and spacing stay local."""

    def __init__(self, fields, limit, *, legacy_chars=False, whole=False):
        self.fields, self.parts, self.locations = fields, [], []
        self.checkpoint_layouts = None
        part, size = [], 0
        for fi, field in enumerate(fields):
            for index in range(0, len(field.fragments), 2):
                pieces = ((field.fragments[index],) if whole else
                          split_text(field.fragments[index], limit) if legacy_chars
                          else split_tokens(field.fragments[index], limit-4))
                for piece in pieces:
                    stripped = piece.strip()
                    if not stripped or field.article and not any(map(str.isalnum, stripped)):
                        self.locations.append((fi, index, piece, "", False))
                        continue
                    weight = len(stripped)+1 if legacy_chars else token_estimate(stripped)+4
                    if not whole and part and size + weight > limit:
                        self.parts.append(part)
                        part, size = [], 0
                    lead = piece[:len(piece)-len(piece.lstrip())]
                    tail = piece[len(piece.rstrip()):]
                    self.locations.append((fi, index, lead, tail, True))
                    part.append(stripped)
                    size += weight
        if part:
            self.parts.append(part)

    def can_split_group(self, group):
        if len(group) != 1:
            return len(group) > 1
        if self.fields[0].article:
            letters = filter(str.isalnum, group[0])
            return next(letters, None) is not None and next(letters, None) is not None
        return len(group[0].strip()) > 1

    def split_part(self, i):
        group = self.parts[i]
        if len(group) > 1:
            mid = len(group)//2
            self.parts[i:i+1] = [group[:mid], group[mid:]]
            return
        text = group[0]
        left, right = bisect_part(text)
        if self.fields[0].article and not (any(map(str.isalnum, left)) and any(map(str.isalnum, right))):
            if not self.can_split_group(group):
                raise ValueError("review_reader_cannot_split")
            first = next(i for i, c in enumerate(text) if c.isalnum())
            last = len(text) - 1 - next(i for i, c in enumerate(reversed(text)) if c.isalnum())
            cut = min(max(len(left), first+1), last)
            left, right = text[:cut], text[cut:]
        item = sum(map(len, self.parts[:i]))
        loc = [j for j, value in enumerate(self.locations) if value[-1]][item]
        fi, index, lead, tail, _ = self.locations[loc]
        self.locations[loc:loc+1] = [
            (fi, index, lead, left[len(left.rstrip()):], True),
            (fi, index, right[:len(right)-len(right.lstrip())], tail, True),
        ]
        self.parts[i:i+1] = [[left.strip()], [right.strip()]]

    def render(self, outputs):
        values = iter(value for group in outputs for value in group)
        rendered = [[s if k % 2 else "" for k, s in enumerate(f.fragments)] for f in self.fields]
        for fi, index, lead, tail, translated in self.locations:
            rendered[fi][index] += lead + (next(values) if translated else "") + tail
        result = []
        for f, pieces in zip(self.fields, rendered):
            row = {"path": list(f.path), "text": "".join(pieces)}
            if f.article:
                target = 0
                positions = []
                for i, piece in enumerate(pieces):
                    if i % 2:
                        positions.append([target, f.image_offsets[i//2]])
                    target += len(piece.encode("utf-16-le")) // 2
                row["image_positions"] = positions
            result.append(row)
        return result

    def protect_old_article(self, article):
        """Keep the old paid checkpoint boundaries, even when one bisects a destination."""
        passages = iter(p for group in self.parts for p in group)
        offset, slices = 0, []
        for _, _, lead, tail, translated in self.locations:
            offset += len(lead)
            if translated:
                passage = next(passages)
                end = offset + len(passage)
                if article.raw[offset:end] != passage:
                    raise ValueError("review_reader_plan_changed")
                parts, offsets = article.project(offset, end, legacy=True)
                slices.append(Field((), parts, article, offsets))
                offset = end
            offset += len(tail)
        if offset != len(article.raw):
            raise ValueError("review_reader_plan_changed")
        self.checkpoint_layouts = []
        pos = 0
        for group in self.parts:
            self.checkpoint_layouts.append(TranslationPlan(slices[pos:pos+len(group)], 0, whole=True))
            pos += len(group)
        return [p.parts[0] if p.parts else [] for p in self.checkpoint_layouts]
