"""(C19) Which models may teach: their outputs may become training data.

A model's outputs enter a training dataset only when its licence allows it and the
CosmicForge owner has reviewed its terms (PDR C05 and C19). Every other model's
outputs are inference-only and are rejected by dataset building. This list stays
here until the model registry (``models/registry``) carries a training-use flag.

Adding a model is a reviewed change: record the licence, and check the serving
provider's terms as well as the model licence.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Teacher:
    model: str  # the model id a provider reports, e.g. "openai/gpt-oss-120b"
    license: str
    reviewed: str  # date the terms were reviewed, ISO format
    note: str = ""


TEACHERS: dict[str, Teacher] = {
    teacher.model: teacher
    for teacher in (
        Teacher(
            model="openai/gpt-oss-120b",
            license="Apache-2.0",
            reviewed="2026-12-15",
            note="Served by Groq. Confirm Groq's service terms before using real user data.",
        ),
    )
}


def eligible(model: str) -> bool:
    """``model`` as a provider reports it, optionally prefixed with ``route:``."""
    return model.split(":", 1)[-1] in TEACHERS
