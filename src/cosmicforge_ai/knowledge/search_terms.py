"""Keyword side of hybrid search: a question becomes an OR query of its content words.

Questions are full sentences ("how do I get my refund?"). An AND query would need
every word in one passage, so the content words are OR-ed and ranking does the rest.
"""

import re

MAX_TERMS = 24
WORD = re.compile(r"[^\W_]+", re.UNICODE)

# Function words in English and Nigerian Pidgin. Content words are what matter.
STOP_WORDS = frozenset(
    """
    a an and are as at be been but by can could did do does doing for from had has have
    how i if in into is it its me my of on or our please should so than that the their
    them then there these they this to was we were what when where which who why will
    with would you your yours about tell know give want need just also any some
    abeg wetin wey dey una don na no go come make una dem im am di abi oya sef sha o
    """.split()
)


def query_terms(text: str) -> list[str]:
    seen: list[str] = []
    for word in WORD.findall(text.lower()):
        if len(word) < 2 or word in STOP_WORDS or word in seen:
            continue
        seen.append(word)
        if len(seen) == MAX_TERMS:
            break
    return seen


def tsquery(text: str) -> str | None:
    """For ``to_tsquery('simple', ...)``. Words are letters and digits only, so nothing
    in them can be read as query syntax."""
    terms = query_terms(text)
    return " | ".join(terms) if terms else None
