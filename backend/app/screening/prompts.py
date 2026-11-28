import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self

import yaml

from app.screening.labels import Label

POLICY_PATH = Path(__file__).with_name("prompt-policy.yaml")
INCEST = "incest"
LETTER_SEPARATOR = r"[\s._*·\-]*"
WORD_SEPARATOR = r"[\s\-_.]*"
LEET_BETWEEN_LETTERS = re.compile(r"(?<=[a-z])[^a-z\s]+(?=[a-z])")
AGE_PATTERNS = (
    re.compile(r"(?<!\d)(\d{1,3})\s*[-_ ]?\s*(?:years?|yrs?)\s*[-_ ]?\s*olds?(?![a-z])"),
    re.compile(r"(?<!\d)(\d{1,3})\s*(?:years?|yrs?)\s+of\s+age(?![a-z])"),
    re.compile(r"(?<!\d)(\d{1,3})\s*[-_ ]?\s*y\s*[./-]?\s*o(?![a-z])"),
    re.compile(r"(?<![a-z])aged?\s*[:=]?\s*(\d{1,3})(?!\d)"),
)
UNDER_AGE_PATTERN = re.compile(r"(?<![a-z])under[\s-]*(\d{1,3})(?!\d)")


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
    def __init__(self, policy: Mapping[str, Any], *, adult_age: int) -> None:
        self._adult_age = adult_age
        self._homoglyphs = str.maketrans(policy["homoglyphs"])
        self._leetspeak = str.maketrans(policy["leetspeak"])
        units = {word: int(value) for word, value in policy["numbers"]["units"].items()}
        tens = {word: int(value) for word, value in policy["numbers"]["tens"].items()}
        self._numbers = {**units, **tens}
        self._number_words = re.compile(
            rf"(?<![a-z])({_alternatives(tens)})(?:[\s-]+({_alternatives(units)}))?(?![a-z])"
            rf"|(?<![a-z])({_alternatives(units)})(?![a-z])"
        )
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
            rf"(?<![a-z])(?:{_alternatives(policy['possessives'])})\s+"
            rf"(?:{'|'.join(_term_pattern(term) for term in relations)})(?![a-z])"
        )
        self._likeness = re.compile(
            rf"(?i:{_alternatives(policy['likeness_phrases'])})"
            r"\s+[A-Z][\w'\u2019-]+(?:\s+[A-Z][\w'\u2019-]+)+"
        )

    @classmethod
    def load(cls, *, adult_age: int, path: Path = POLICY_PATH) -> Self:
        return cls(yaml.safe_load(path.read_text(encoding="utf-8")), adult_age=adult_age)

    def check(self, prompt: str) -> PromptVerdict:
        folded = self._fold(prompt)
        text = LEET_BETWEEN_LETTERS.sub(lambda run: run.group(0).translate(self._leetspeak), folded)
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

    def _youngest_age(self, folded: str) -> int | None:
        text = self._number_words.sub(self._number_value, folded)
        ages = [int(match.group(1)) for pattern in AGE_PATTERNS for match in pattern.finditer(text)]
        ages += [int(match.group(1)) - 1 for match in UNDER_AGE_PATTERN.finditer(text)]
        return min(ages, default=None)

    def _number_value(self, match: re.Match[str]) -> str:
        tens, unit, alone = match.groups()
        if alone:
            return str(self._numbers[alone])
        return str(self._numbers[tens] + (self._numbers[unit] if unit else 0))

    def _incest_evidence(self, text: str) -> str | None:
        possessive = self._possessive_relation.search(text)
        if possessive:
            return possessive.group(0)
        if self._family_relation is None:
            return None
        relations = {match.group(0) for match in self._family_relation.finditer(text)}
        return " + ".join(sorted(relations)) if len(relations) > 1 else None


def _alternatives(words: Iterable[str]) -> str:
    return "|".join(sorted(map(re.escape, words), key=len, reverse=True))


def _term_pattern(term: str) -> str:
    words = term.casefold().split()
    return WORD_SEPARATOR.join(_word_pattern(word) for word in words) + "(?:e?s)?"


def _word_pattern(word: str) -> str:
    return LETTER_SEPARATOR.join(f"{re.escape(char)}+" for char in word)


def _compile_terms(terms: Iterable[str]) -> re.Pattern[str] | None:
    patterns = sorted({_term_pattern(term) for term in terms}, key=len, reverse=True)
    if not patterns:
        return None
    return re.compile(rf"(?<![a-z])(?:{'|'.join(patterns)})(?![a-z])")
