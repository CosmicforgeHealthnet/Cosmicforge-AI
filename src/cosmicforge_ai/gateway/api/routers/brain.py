"""/v1/brain: ask the CosmicForge brain anything. No sign-in.

No business logic here: the route calls ``gateway/brain``.
"""

from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from cosmicforge_ai.core.intelligence.grounding import SourceRef
from cosmicforge_ai.gateway import brain
from cosmicforge_ai.gateway.api.errors import COMMON_ERRORS
from cosmicforge_ai.models.gateway import Message
from cosmicforge_ai.shared.errors import ErrorResponse

router = APIRouter(prefix="/v1/brain", tags=["brain"])


class BrainTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4_000)


class BrainQuestion(BaseModel):
    message: str = Field(
        min_length=1, max_length=4_000, examples=["How long does it take to boil an egg?"]
    )
    history: list[BrainTurn] = Field(
        default_factory=list,
        max_length=20,
        description="The conversation so far, oldest first, so follow-up questions work. "
        "Nothing is stored on the server: send it again with each message.",
    )


class BrainReply(BaseModel):
    reply: str = Field(
        description="The answer, ready to show. It may cite sources like [k1].",
        examples=[
            "Refunds for cancelled trips reach your Karryam wallet within 7 working days [k1]."
        ],
    )
    route: str = Field(
        description="Which model answered: `cpu` (our own model), `groq` or `openrouter` "
        "(hosted fallbacks).",
        examples=["cpu"],
    )
    sources: list[SourceRef] = Field(
        description="What was looked up in our public knowledge base and cited in `reply`. "
        "Empty when nothing matched (general questions)."
    )


@router.post(
    "/messages",
    summary="Ask the brain anything (no sign-in)",
    operation_id="ask_brain",
    response_model=BrainReply,
    responses={
        422: COMMON_ERRORS[422],
        429: {
            "model": ErrorResponse,
            "description": "`RATE_LIMITED`: too many messages from this address; "
            "`data.retry_after_seconds` says when to try again.",
        },
        503: {
            "model": ErrorResponse,
            "description": "`ASSISTANT_NOT_CONFIGURED` or `ASSISTANT_UNAVAILABLE`.",
        },
    },
)
async def ask(request: Request, body: BrainQuestion) -> BrainReply:
    """Ask anything in plain language: English, Pidgin, Yoruba, Hausa or Igbo. No sign-in.

    - **Looks up first:** CosmicForge's public knowledge is searched before the model
      answers; what it used is listed in `sources`. If nothing covers a question about
      CosmicForge or its products, it says it doesn't know rather than guessing.
    - **Stateless:** nothing you send is stored. For follow-up questions, send the recent
      conversation in `history` (oldest first, at most 20 turns).
    - **Limits:** per caller, 10 messages a minute and 300 a day by default
      (`429 RATE_LIMITED` with `data.retry_after_seconds`).
    - **No account access:** it can't see anyone's data or act in any app. For that, use
      the app's assistant (`/v1/sessions`) with the user's login.

    Example follow-up:
    `{"message": "And for a cancelled one?", "history": [{"role": "user", "content":
    "How do refunds work?"}, {"role": "assistant", "content": "…"}]}`"""
    client = request.client.host if request.client else "unknown"
    history = [Message(role=turn.role, content=turn.content) for turn in body.history]
    result = await brain.ask(
        request.app.state.brain, request.app.state.brain_limiter, client, history, body.message
    )
    return BrainReply(reply=result.reply, route=result.route, sources=result.sources)
