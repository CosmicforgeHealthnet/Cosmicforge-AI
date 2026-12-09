"""Single owner of what data may be used for what: ``allowed(data_class, use)``.

Every data movement calls this (AGENTS.md code rule 4). The matrix is in
``policy/matrix.py``; anything not listed there is refused.
"""

from cosmicforge_ai.policy.classes import DataClass
from cosmicforge_ai.policy.matrix import ALLOWED, Use

__all__ = ["DataClass", "Use", "allowed"]


def allowed(data_class: DataClass, use: Use) -> bool:
    return data_class in ALLOWED.get(use, frozenset())
