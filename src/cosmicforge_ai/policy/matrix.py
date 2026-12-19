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
    # Stored in the knowledge base (knowledge/) for retrieval.
    KNOWLEDGE_INDEX = "knowledge_index"
    # Retrieved and shown to anyone, signed in or not (the public brain).
    ANSWER_ANYONE = "answer_anyone"
    # Retrieved and shown to a signed-in product user.
    ANSWER_PRODUCT_USER = "answer_product_user"
    # A user's earlier conversations in one product, recalled to answer them in a new one.
    CHAT_RECALL = "chat_recall"


ALLOWED: dict[Use, frozenset[DataClass]] = {
    Use.KNOWLEDGE_INDEX: frozenset(
        {
            DataClass.PUBLIC,
            DataClass.PUBLIC_PRODUCT,
            DataClass.INTERNAL,
            DataClass.TENANT_CONFIDENTIAL,
        }
    ),
    Use.ANSWER_ANYONE: frozenset({DataClass.PUBLIC, DataClass.PUBLIC_PRODUCT}),
    Use.ANSWER_PRODUCT_USER: frozenset({DataClass.PUBLIC, DataClass.PUBLIC_PRODUCT}),
    Use.CHAT_RECALL: frozenset({DataClass.PERSONAL_OPERATIONAL, DataClass.FINANCIAL}),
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
