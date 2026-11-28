import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path
from typing import Any, Self

import yaml

from app.screening.labels import Label

POLICY_PATH = Path(__file__).with_name("prompt-policy.yaml")
INCEST = "incest"

AGE_PATTERNS = (
    re.compile(r"(?<!\d)(\d{1,3})\s*[-_ ]?\s*(?:years?|yrs?)\s*[-_ ]?\s*olds?(?![a-z])"),
    re.compile(r"(?<!\d)(\d{1,3})\s*(?:years?|yrs?)\s+of\s+age(?![a-z])"),
    re.compile(r"(?<!\d)(\d{1,3})\s*[-_ ]?\s*y\.?\s*o(?![a-z])"),
    re.compile(r"(?<![a-z])aged?\s*[:=]?\s*(\d{1,3})(?!\d)"),
)
SPACED_LETTERS = re.compile(r"(?<![a-z])(?:[a-z][\s._*·\-]+){2,}[a-z](?![a-z])")
WORD_SEPARATOR = r"[\s\-_.]*"


@dataclass(frozen=True)
class PromptVerdict:
    reasons: tuple[str, ...]
    evidence: tuple[str, ...]

    @property
    def refused(self) -> bool:
        return bool(self.reasons)


@dataclass(frozen=True)
class CategoryRule:
    always: re.Pattern[str] | None
    in_sexual_context: re.Pattern[str] | None


class PromptPolicy:
    """Refuses generation prompts that ask for prohibited content."""

    def __init__(self, policy: Mapping[str, Any], *, adult_age: int) -> None:
        self._adult_age = adult_age
        self._homoglyphs = str.maketrans(policy["homoglyphs"])
        self._leetspeak = str.maketrans(policy["leetspeak"])
        self._number_words = {word: int(value) for word, value in policy["number_words"].items()}
        self._sexual_context = _compile_terms(policy["sexual_context"])
        self._categories = {
            name: CategoryRule(
                always=_compile_terms([*rule.get("always", []), *rule.get("names", [])]),
                in_sexual_context=_compile_terms(rule.get("in_sexual_context", [])),
            )
            for name, rule in policy["categories"].items()
        }
        relations = policy["family_relations"]
        self._family_relation = _compile_terms(relations)
        self._possessive_relation = re.compile(
            rf"(?<![a-z])(?:{'|'.join(map(re.escape, policy['possessives']))})\s+"
            rf"(?:{'|'.join(_term_pattern(term) for term in relations)})(?![a-z])"
        )
        self._likeness = re.compile(
            rf"(?i:{'|'.join(map(re.escape, policy['likeness_phrases']))})"
            r"\s+[A-Z][\w'\u2019-]+(?:\s+[A-Z][\w'\u2019-]+)+"
        )

    @classmethod
    def load(cls, *, adult_age: int, path: Path = POLICY_PATH) -> Self:
        return cls(yaml.safe_load(path.read_text(encoding="utf-8")), adult_age=adult_age)

    def check(self, prompt: str) -> PromptVerdict:
        folded = self._fold(prompt)
        text = self._undisguise(folded)
        found: dict[str, str] = {}

        youngest = self._youngest_age(folded)
        if youngest is not None and youngest < self._adult_age:
            found[Label.MINOR.value] = f"age {youngest}"

        sexual_context = bool(self._sexual_context and self._sexual_context.search(text))
        for category, rule in self._categories.items():
            match = (rule.always and rule.always.search(text)) or (
                sexual_context and rule.in_sexual_context and rule.in_sexual_context.search(text)
            )
            if match:
                found.setdefault(category, match.group(0))

        if sexual_context:
            incest = self._incest_evidence(text)
            if incest:
                found.setdefault(INCEST, incest)

        likeness = self._likeness.search(unicodedata.normalize("NFKC", prompt))
        if likeness:
            found.setdefault(Label.REAL_PERSON.value, likeness.group(0))

        reasons = tuple(sorted(found))
        return PromptVerdict(reasons=reasons, evidence=tuple(found[reason] for reason in reasons))

    def _fold(self, text: str) -> str:
        decomposed = unicodedata.normalize("NFKD", text)
        kept = "".join(
            char
            for char in decomposed
            if not unicodedata.combining(char) and unicodedata.category(char) != "Cf"
        )
        return unicodedata.normalize("NFKC", kept).casefold().translate(self._homoglyphs)

    def _undisguise(self, folded: str) -> str:
        unleeted = re.sub(
            r"[0-9a-z@$!]+",
            lambda token: (
                token.group(0).translate(self._leetspeak)
                if re.search(r"[a-z]", token.group(0))
                else token.group(0)
            ),
            folded,
        )
        return SPACED_LETTERS.sub(lambda match: re.sub(r"[^a-z]", "", match.group(0)), unleeted)

    def _youngest_age(self, folded: str) -> int | None:
        text = re.sub(
            r"[a-z]+",
            lambda word: str(self._number_words.get(word.group(0), word.group(0))),
            folded,
        )
        ages = [int(match.group(1)) for pattern in AGE_PATTERNS for match in pattern.finditer(text)]
        return min(ages, default=None)

    def _incest_evidence(self, text: str) -> str | None:
        possessive = self._possessive_relation.search(text)
        if possessive:
            return possessive.group(0)
        if self._family_relation is None:
            return None
        relations = {match.group(0) for match in self._family_relation.finditer(text)}
        return " + ".join(sorted(relations)) if len(relations) > 1 else None


def _term_pattern(term: str) -> str:
    words = term.casefold().split()
    return WORD_SEPARATOR.join(_word_pattern(word) for word in words) + "(?:e?s)?"


def _word_pattern(word: str) -> str:
    parts = []
    for char, run in groupby(word):
        length = len(list(run))
        escaped = re.escape(char)
        parts.append(f"{escaped}+" if length == 1 else f"{escaped}{{{length},}}")
    return "".join(parts)


def _compile_terms(terms: Iterable[str]) -> re.Pattern[str] | None:
    patterns = sorted({_term_pattern(term) for term in terms}, key=len, reverse=True)
    if not patterns:
        return None
    return re.compile(rf"(?<![a-z])(?:{'|'.join(patterns)})(?![a-z])")
