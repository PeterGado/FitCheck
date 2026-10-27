"""Pure helpers for scoring evaluation runs.

Kept free of I/O and provider specifics so they can be unit tested directly.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

_WS_RE = re.compile(r"\s+")
_BLOCK_RE = re.compile(r"\n\s*\n")

# Words that carry no requirement signal; matching on them would inflate scores.
STOPWORDS = frozenset(
    """
    a an the and or but if then than that this these those with without for from
    to of in on at by as is are was were be been being it its their your our we
    you they he she them us i not no nor so such very more most much many any
    all each other some can could should would may might must will shall do does
    did done have has had having about across against between during into over
    under within per via etc eg ie
    experience experiences skill skills knowledge ability abilities strong solid
    advanced proven comfortable confident clear basic working hands hands-on
    exposure familiarity understanding comparable good great excellent plus
    nice have having role position job work working years year team teams
    """.split()
)

_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9+#/.-]*")


def normalise(text: str) -> str:
    """Collapse whitespace, strip, lowercase."""
    return _WS_RE.sub(" ", text.strip()).lower()


def _stem(token: str) -> str:
    """Crude stemmer: enough to align 'building'/'build' and 'APIs'/'api'."""
    for suffix in ("ings", "ing", "ies", "ed", "es", "s"):
        if len(token) > len(suffix) + 2 and token.endswith(suffix):
            stem = token[: -len(suffix)]
            if suffix in ("ies",):
                stem += "y"
            return stem
    return token


def content_tokens(text: str) -> set[str]:
    """Stemmed, stopword-filtered token set.

    Trailing punctuation is stripped first, so "experience." matches the stopword
    and "APIs" stems to "api" rather than "apis.".
    """
    tokens: set[str] = set()
    for raw in _TOKEN_RE.findall(text.lower()):
        token = raw.strip(".,-/")
        if len(token) > 1 and token not in STOPWORDS:
            tokens.add(_stem(token))
    return tokens


REQUIRED_HEADINGS = ("requirements", "must have", "required")
OPTIONAL_HEADINGS = ("nice to have", "preferred", "bonus", "desirable")


def _bullets_under(posting_text: str, headings: tuple[str, ...]) -> list[str]:
    found: list[str] = []
    for block in _BLOCK_RE.split(posting_text):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if lines and lines[0].lower().rstrip(":") in headings:
            found.extend(lines[1:])
    return found


def parse_requirements(posting_text: str) -> list[str]:
    """Every requirement a posting states, including optional ones.

    "Nice to have" bullets count: the schema models them as requirements with
    `mandatory=False`, and a candidate wants to hear about them. Leaving them
    out of the ground truth counted correct output as a false positive.
    """
    return _bullets_under(posting_text, REQUIRED_HEADINGS) + _bullets_under(
        posting_text, OPTIONAL_HEADINGS
    )


def parse_optional_requirements(posting_text: str) -> list[str]:
    """Only the optional ("nice to have") bullets."""
    return _bullets_under(posting_text, OPTIONAL_HEADINGS)


def parse_responsibilities(posting_text: str) -> list[str]:
    """Return the bullet lines under the first `Responsibilities` heading."""
    for block in _BLOCK_RE.split(posting_text):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if lines and lines[0].lower().rstrip(":") == "responsibilities":
            return lines[1:]
    return []


def same_requirement(a: str, b: str) -> bool:
    """Two requirement strings refer to the same bullet (tolerant of rewording)."""
    na, nb = normalise(a).rstrip("."), normalise(b).rstrip(".")
    return na == nb or na in nb or nb in na


@dataclass
class Counts:
    tp: int = 0
    fp: int = 0
    fn: int = 0

    def add(self, other: Counts) -> None:
        self.tp += other.tp
        self.fp += other.fp
        self.fn += other.fn

    @property
    def precision(self) -> float:
        denom = self.tp + self.fp
        return self.tp / denom if denom else 1.0

    @property
    def recall(self) -> float:
        denom = self.tp + self.fn
        return self.tp / denom if denom else 1.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if p + r else 0.0


def score_requirements(expected: list[str], actual: list[str]) -> Counts:
    """Score a predicted requirement list against the labelled one."""
    used: set[int] = set()
    tp = 0
    for want in expected:
        for index, got in enumerate(actual):
            if index in used:
                continue
            if same_requirement(want, got):
                used.add(index)
                tp += 1
                break
    return Counts(tp=tp, fp=len(actual) - len(used), fn=len(expected) - tp)


def expected_gaps(requirements: list[str], matched: list[str]) -> list[str]:
    """Every posting requirement not covered by the labelled matches."""
    return [req for req in requirements if not any(same_requirement(req, m) for m in matched)]


def percentile(values: list[float], fraction: float) -> float:
    """Nearest-rank percentile; returns 0.0 for an empty series."""
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, math.ceil(fraction * len(ordered)) - 1)
    return ordered[index]


def estimate_tokens(chars: int) -> int:
    """Rough token estimate (~4 characters per token)."""
    return math.ceil(chars / 4)


def estimate_cost_usd(
    prompt_tokens: int, output_tokens: int, price_in: float, price_out: float
) -> float:
    """Cost from token counts and per-million-token prices."""
    return (prompt_tokens / 1_000_000) * price_in + (
        output_tokens / 1_000_000
    ) * price_out
