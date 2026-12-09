"""Data class x use matrix (PDR section 9.1). Deny by default.

Health data, end-to-end encrypted content and secrets never go to a model
(AGENTS.md principle 5), so they appear in no row that involves one.
"""

from enum import StrEnum

from cosmicforge_ai.policy.classes import DataClass


class Use(StrEnum):
    # Sent to a model as conversation context (tool results, history), and kept in
    # the user's own conversation history so follow-ups work.
    MODEL_CONTEXT = "model_context"


ALLOWED: dict[Use, frozenset[DataClass]] = {
    Use.MODEL_CONTEXT: frozenset(
        {
            DataClass.PUBLIC,
            DataClass.PUBLIC_PRODUCT,
            DataClass.INTERNAL,
            DataClass.AGGREGATE,
            DataClass.PERSONAL_OPERATIONAL,
            DataClass.FINANCIAL,
        }
    ),
}
