"""Conservative visible-quote normalization with original codepoint spans."""

from bisect import bisect_left, bisect_right
from difflib import SequenceMatcher
import re
import unicodedata

from markdown_it import MarkdownIt
from markdown_it.rules_inline import StateInline


_MARKDOWN = MarkdownIt("commonmark")
_BLOCKQUOTE = re.compile(r"(?m)^ {0,3}(?:>[ \t]?)+")
_ASCII = str.maketrans({
    **dict.fromkeys("\u2018\u2019\u201a\u201b", "'"),
    **dict.fromkeys("\u201c\u201d\u201e\u201f", '"'),
    **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-"),
})


def _inline_units(state, units, start, end, *, links=True):
    result = []
    strong = None
    pos = start
    while pos < end:
        if state.src.startswith("**", pos):
            if strong is None:
                strong = (len(result), units[pos][1])
            else:
                index, begin = strong
                if index < len(result):
                    result[index] = (result[index][0], begin, result[index][2])
                    result[-1] = (result[-1][0], result[-1][1], units[pos + 1][2])
                strong = None
            pos += 2
            continue
        if links and state.src[pos] == "[":
            label_end = _MARKDOWN.helpers.parseLinkLabel(state, pos, True)
            if 0 <= label_end < end - 1 and state.src[label_end + 1] == "(":
                destination = _MARKDOWN.helpers.parseLinkDestination(state.src, label_end + 2, end)
                if destination.ok and destination.pos < end and state.src[destination.pos] == ")":
                    label = _inline_units(state, units, pos + 1, label_end, links=False)
                    if label:
                        label[0] = (label[0][0], units[pos][1], label[0][2])
                        label[-1] = (label[-1][0], label[-1][1], units[destination.pos][2])
                    result.extend(label)
                    pos = destination.pos + 1
                    continue
        result.append(units[pos])
        pos += 1
    return result


def _visible_units(text):
    units, start = [], 0
    for marker in _BLOCKQUOTE.finditer(text):
        units.extend((text[i], i, i + 1) for i in range(start, marker.start()))
        start = marker.end()
    units.extend((text[i], i, i + 1) for i in range(start, len(text)))
    visible = "".join(char for char, _, _ in units)
    tokens = _MARKDOWN.parseInline(visible)[0].children or ()
    expected = []
    for token in tokens:
        if token.type == "text":
            expected.append(token.content)
        elif token.type in {"softbreak", "hardbreak"}:
            expected.append("\n")
        elif token.type not in {"strong_open", "strong_close", "link_open", "link_close"}:
            return None
    state = StateInline(visible, _MARKDOWN, {}, [])
    result = _inline_units(state, units, 0, len(units))
    # The parser is authoritative: escapes, titles, entities, code and unsupported
    # nesting must not accidentally become invisible through our offset mapping.
    if "".join(char for char, _, _ in result).split() != "".join(expected).split():
        return None
    return result


def _unicode_units(units):
    cluster = []

    def emit():
        normalized = unicodedata.normalize("NFKC", "".join(char for char, _, _ in cluster))
        return [(char, cluster[0][1], cluster[-1][2]) for char in normalized.translate(_ASCII)]

    for unit in units:
        decomposed = unicodedata.normalize("NFKD", unit[0])
        if cluster and not unicodedata.combining(decomposed[0]):
            previous = unicodedata.normalize("NFKC", "".join(char for char, _, _ in cluster))
            current = unicodedata.normalize("NFKC", unit[0])
            # Zero-combining-class Hangul Jamo can still compose across a boundary.
            if unicodedata.normalize("NFKC", previous + current) == previous + current:
                yield from emit()
                cluster = []
        cluster.append(unit)
    if cluster:
        yield from emit()


def _normalize(text):
    visible = _visible_units(text)
    if visible is None:
        return None
    result = []
    for char, start, end in _unicode_units(visible):
        if char.isspace():
            if not result:
                continue
            if result[-1][0] == " ":
                result[-1] = (" ", result[-1][1], end)
                continue
            char = " "
        result.append((char, start, end))
    if result and result[-1][0] == " ":
        result.pop()
    return "".join(char for char, _, _ in result), [(start, end) for _, start, end in result]


def normalize_quote(text):
    result = _normalize(text)
    return result[0] if result is not None else None


def _unmapped_visible_text(tokens):
    """Prove absence without claiming offsets for unsupported inline markup."""
    pieces = []
    for token in tokens:
        if token.type in {"text", "code_inline"}:
            pieces.append(token.content)
        elif token.type in {"softbreak", "hardbreak"}:
            pieces.append("\n")
        elif token.type == "image":
            label = _unmapped_visible_text(token.children or ())
            if label is None:
                return None
            pieces.append(label)
        elif token.type not in {"strong_open", "strong_close", "em_open", "em_close",
                                "link_open", "link_close"}:
            return None
    return "".join(pieces)


def find_quote_spans(text, needle):
    """Return up to two spans; None means uniqueness/mapping is unprovable."""
    normalized = _normalize(text)
    if not needle:
        return []
    if normalized is None:
        tokens = _MARKDOWN.parseInline(_BLOCKQUOTE.sub("", text))[0].children or ()
        visible = _unmapped_visible_text(tokens)
        if visible is not None:
            visible = unicodedata.normalize("NFKC", visible).translate(_ASCII)
            if needle not in " ".join(visible.split()):
                return []
        return [None]
    haystack, spans = normalized
    start = haystack.find(needle)
    if start < 0:
        return []
    end = start + len(needle)
    source_span = (spans[start][0], spans[end - 1][1])
    another = haystack.find(needle, start + 1)
    if another >= 0:
        return [source_span, (spans[another][0], spans[another + len(needle) - 1][1])]
    # A substring of an expansion (e.g. one f in a ligature), or of a reordered
    # combining sequence, cannot be mapped to an independent source quote.
    if (start and spans[start - 1][1] > source_span[0]
            or end < len(spans) and spans[end][0] < source_span[1]):
        return [None]
    if normalize_quote(text[source_span[0]:source_span[1]]) != needle:
        return [None]
    return [source_span]


_APPROXIMATE_SOURCE_LIMIT = 32768
_APPROXIMATE_QUOTE_LIMIT = 512
_SOFT_HYPHEN = re.compile(r"(?<=[A-Za-z])\u00ad(?=[A-Za-z])")
_ASCII_WORDS = re.compile(r"([A-Za-z]+)")
_NUMBER_WORDS = frozenset("""
    zero one two three four five six seven eight nine ten eleven twelve thirteen
    fourteen fifteen sixteen seventeen eighteen nineteen twenty thirty forty fifty
    sixty seventy eighty ninety hundred hundreds thousand thousands million millions
    billion billions trillion trillions quadrillion quadrillions quintillion
    quintillions first second third fourth fifth sixth seventh eighth ninth tenth
    half halves quarter quarters double doubled triple tripled twice thrice
""".split())
_MEASURE_WORDS = frozenset("""
    percent percents percentage percentages percentile percentiles basispoint
    basispoints dollar dollars cent cents euro euros pound pounds sterling yen yuan
    renminbi rupee rupees franc francs dinar dinars peso pesos currency currencies
    inch inches foot feet yard yards mile miles acre acres ounce ounces ton tons
    tonne tonnes gallon gallons pint pints quart quarts celsius fahrenheit centigrade
""".split())
_PROTECTED_WORDS = _NUMBER_WORDS | _MEASURE_WORDS | frozenset("""
    no not never neither nor none nobody nothing nowhere without cannot absent absence
    positive positively negative negatively affirmative true false favorable unfavorable
    beneficial adverse profitable unprofitable profitability loss losses gain gains
    increase increases increased increasing decrease decreases decreased decreasing
    growth growing decline declines declined declining rise rises rising rose fall falls
    falling fell improve improves improved improving improvement improvements worsen
    worsens worsened worsening deteriorate deteriorates deteriorated deteriorating
    deterioration appreciate appreciation depreciate depreciation outperform
    outperforms outperformed outperforming underperform underperforms underperformed
    underperforming underperformance successful unsuccessful success failure failures
    effective ineffective active inactive secure insecure sufficient insufficient
    significant insignificant material immaterial relevant irrelevant dependent
    independent reversible irreversible certain uncertain certainty uncertainty
    can could may might must shall should will would possible impossible possibly
    impossibly probable improbable probably improbably probability improbability
    likely unlikely potential potentially hypothetical hypothetically conditional
    unconditional conditionally unconditionally contingent contingently necessary
    necessarily unnecessary required requirement requirements mandatory optionally
    optional permitted permissible permission prohibited prohibition forbidden
    allowed allowable disallowed approved approval disapproved rejected rejection
    approximately approximate nearly almost atmost atleast maximum minimum
    january february march april may june july august september october november december
    monday tuesday wednesday thursday friday saturday sunday day days week weeks month
    months year years decade decades century centuries millennium millennia daily
    weekly monthly quarterly annually annual yearly biennial triennial fiscal calendar
    yesterday today tomorrow before after earlier later previous subsequent current
""".split())
_UNIT_WORD = re.compile(
    r"(?:(?:yocto|zepto|atto|femto|pico|nano|micro|milli|centi|deci|deca|deka|hecto|"
    r"kilo|mega|giga|tera|peta|exa|zetta|yotta)?(?:metre|meter|gram|litre|liter|watt|"
    r"watthour|joule|volt|amp|ampere|ohm|hertz|pascal|newton|kelvin|second|byte|bit|"
    r"calorie)|minute|hour|mole|candela|radian|steradian)s?")
_MEASURE_SYMBOLS = frozenset("$%\u00a3\u00a5\u20ac\u2030\u00b0")


def _discretionary_text(text):
    # Layout markers are handled separately from the lexical typo guard.
    result = _SOFT_HYPHEN.sub("", text)
    return None if "\u00ad" in result or "..." in result else result


def _near_verbatim_equivalent(quote, source):
    """Conservative transcription heuristic, not proof of semantic equivalence."""
    quote, source = _discretionary_text(quote), _discretionary_text(source)
    if quote is None or source is None:
        return False
    if quote == source:
        return True
    supplied, original = _ASCII_WORDS.split(quote), _ASCII_WORDS.split(source)
    if len(supplied) != len(original):
        return False
    changed = [i for i, (left, right) in enumerate(zip(supplied, original)) if left != right]
    if len(changed) != 1 or changed[0] % 2 != 1:
        return False
    i = changed[0]
    left, right = supplied[i], original[i]
    if (min(len(left), len(right)) < 8 or abs(len(left) - len(right)) != 1
            or left[:2] != right[:2] or left[-2:] != right[-2:]):
        return False
    if any(word.lower() in _PROTECTED_WORDS or _UNIT_WORD.fullmatch(word.lower())
           for word in (left, right)):
        return False
    before, after = original[i - 1], original[i + 1]
    # Do not edit fragments of identifiers/non-ASCII words or measurement labels.
    if (any(char.isalnum() or char == "_" or unicodedata.category(char)[0] in {"M", "C"}
            for char in before[-1:] + after[:1])
            or any(char.isnumeric() or char in _MEASURE_SYMBOLS for char in before + after)):
        return False
    neighbors = original[max(1, i - 2):i:2] + original[i + 2:i + 3]
    if any(word.lower() in _NUMBER_WORDS | _MEASURE_WORDS or _UNIT_WORD.fullmatch(word.lower())
           for word in neighbors):
        return False
    short, long = sorted((left, right), key=len)
    position = 0
    while position < len(short) and short[position] == long[position]:
        position += 1
    return short[position:] == long[position + 1:]


class ApproximateQuoteMatcher:
    """Shared per-decode budget; incomplete uniqueness proofs return [None]."""

    def __init__(self):
        self._work = 4_000_000
        self._candidates = 4096

    def find_spans(self, text, needle, *, breaks=()):
        """Search complete visible token windows, never across source breaks.

        All windows at similarity >=0.90 count BEFORE the semantic guard. Two
        matches, unsupported mapping, or exhausted work can never yield evidence.
        """
        if not needle:
            return []
        if (len(text) > _APPROXIMATE_SOURCE_LIMIT or len(needle) > _APPROXIMATE_QUOTE_LIMIT
                or len(breaks) > 512):
            return [None]
        self._work -= len(text) + len(needle)
        if self._work < 0:
            return [None]
        boundaries = sorted({0, len(text), *breaks})
        if boundaries[0] != 0 or boundaries[-1] != len(text):
            return [None]
        # 2*min(n,m)/(n+m) >= .90 bounds candidate lengths, even for a perfect
        # alignment. Bisect avoids enumerating all O(tokens**2) windows.
        minimum = (9 * len(needle) + 10) // 11
        maximum = 11 * len(needle) // 9
        matcher = SequenceMatcher(None, needle, autojunk=False)
        matches, normalized_size = [], 0
        for left, right in zip(boundaries, boundaries[1:]):
            normalized = _normalize(text[left:right])
            if normalized is None:
                return [None]
            haystack, mapping = normalized
            normalized_size += len(haystack)
            self._work -= len(haystack)
            if normalized_size > _APPROXIMATE_SOURCE_LIMIT or self._work < 0:
                return [None]
            tokens = list(re.finditer(r"\S+", haystack))
            ends = [token.end() for token in tokens]
            for i, token in enumerate(tokens):
                start = token.start()
                low = bisect_left(ends, start + minimum, lo=i)
                high = bisect_right(ends, start + maximum, lo=low)
                for j in range(low, high):
                    end = ends[j]
                    self._candidates -= 1
                    self._work -= len(needle) * (end - start)
                    if self._candidates < 0 or self._work < 0:
                        return [None]
                    candidate = haystack[start:end]
                    matcher.set_seq2(candidate)
                    matching = sum(block.size for block in matcher.get_matching_blocks())
                    if 20 * matching < 9 * (len(needle) + len(candidate)):
                        continue
                    begin, finish = mapping[start][0], mapping[end - 1][1]
                    independent = not (start and mapping[start - 1][1] > begin
                                       or end < len(mapping) and mapping[end][0] < finish)
                    matches.append(((left + begin, left + finish), candidate, independent))
                    if len(matches) > 1:
                        return [match[0] for match in matches]
        if not matches:
            return []
        (start, end), candidate, independent = matches[0]
        if (not independent or candidate == needle
                or not _near_verbatim_equivalent(needle, candidate)
                or normalize_quote(text[start:end]) != candidate):
            return [None]
        return [(start, end)]
