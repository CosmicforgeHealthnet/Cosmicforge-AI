"""Keep evaluation cases out of training data (PDR C18: drop anything within 0.9).

A model that has seen the test can't be measured by it. Every generated request is
compared with every evaluation case's messages before a teacher is even asked;
anything at or above the threshold is dropped. Requests repeated within the same
dataset are dropped too.

Similarity here is character-level on normalised text (``difflib``). Embedding
similarity replaces it once an embedding model is in place (``knowledge/``).
"""

import re
from collections.abc import Iterable
from difflib import SequenceMatcher

from cosmicforge_ai.learning.evaluation.cases import load_suite, suite_names

THRESHOLD = 0.9


def normalise(text: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", text.casefold()).split())


def evaluation_texts() -> list[str]:
    """Every user message in every evaluation suite."""
    texts: list[str] = []
    for name in suite_names():
        for item in load_suite(name).cases:
            texts.append(item.input)
            texts += [turn.content for turn in item.history if turn.role == "user"]
    return texts


class Guard:
    def __init__(self, protected: Iterable[str], threshold: float = THRESHOLD) -> None:
        self.threshold = threshold
        self._protected = [normalise(t) for t in protected]
        self._seen: set[str] = set()

    def too_close(self, text: str) -> str | None:
        """The protected text it is too similar to, or None."""
        candidate = normalise(text)
        for other in self._protected:
            matcher = SequenceMatcher(None, candidate, other, autojunk=False)
            if matcher.real_quick_ratio() >= self.threshold and matcher.ratio() >= self.threshold:
                return other
        return None

    def seen(self, text: str) -> bool:
        """True when the same request was already used in this dataset."""
        key = normalise(text)
        if key in self._seen:
            return True
        self._seen.add(key)
        return False
