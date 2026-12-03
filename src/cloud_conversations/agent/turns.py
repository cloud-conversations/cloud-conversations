"""The rounds of a conversation with the model, and the loop that runs them."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Generic, Self, TypeVar

from pydantic import BaseModel, TypeAdapter, ValidationError

from cloud_conversations import bundle
from cloud_conversations.agent.contract import loads
from cloud_conversations.llm.client import LLMError, Model, Reply

S = TypeVar("S")
T = TypeVar("T")
T_co = TypeVar("T_co", covariant=True)
R = TypeVar("R", bound="Round")


class Round(BaseModel):
    round: int
    action: str
    text: str
    usage: dict[str, int]
    finish_reason: str
    reasons: list[str]
    # The messages sent since the previous reply.
    sent: list[dict[str, str]]
    model: str
    served_model: str
    temperature: float | None
    bundle_hash: str

    @classmethod
    def of(
        cls,
        number: int,
        action: str,
        reply: Reply,
        reasons: list[str],
        sent: list[dict[str, str]],
        **fields: Any,
    ) -> Self:
        return cls(
            round=number,
            action=action,
            text=reply.text,
            usage=reply.usage,
            finish_reason=reply.finish_reason,
            reasons=reasons,
            sent=sent,
            model=reply.model,
            served_model=reply.served_model,
            temperature=reply.temperature,
            bundle_hash=bundle.default().digest(),
            **fields,
        )

    @classmethod
    def failed(cls, number: int, exc: LLMError, sent: list[dict[str, str]]) -> Self:
        return cls(
            round=number, action="error", text="", usage={}, finish_reason="",
            reasons=[str(exc)], sent=sent, model="", served_model="", temperature=None,
            bundle_hash=bundle.default().digest(),
        )


@dataclass(frozen=True)
class Turn(Generic[T_co]):
    """An agent's verdict on one parsed reply."""

    action: str
    reasons: list[str]
    # Set if the conversation ends here.
    answer: T_co | None = None
    # What the model is told next. None tells it the reasons.
    told: str | None = None
    # Further fields of the round.
    fields: dict[str, Any] = field(default_factory=dict)


def faults(exc: ValueError) -> list[str]:
    """What is wrong with a reply, one line for each fault."""
    if isinstance(exc, json.JSONDecodeError) and exc.msg == "Extra data":
        sent = _actions(exc.doc)
        if len(sent) == 1:
            extra = exc.doc[exc.pos:].strip()
            return [f"the reply has text after its JSON object: {extra!r}; remove it"]
        return [f"the reply holds more than one JSON object ({', '.join(sent)}); send one"]
    if not isinstance(exc, ValidationError):
        return [str(exc)]
    lines = []
    for error in exc.errors():
        where = ".".join(str(part) for part in error["loc"])
        said = error["msg"].removeprefix("Value error, ")
        lines.append(f"{where}: {said}" if where else said)
    return lines


def _actions(text: str) -> list[str]:
    """The action of each JSON object in a reply."""
    decoder = json.JSONDecoder()
    actions = []
    rest = text.strip()
    while rest:
        try:
            value, end = decoder.raw_decode(rest)
        except json.JSONDecodeError:
            break
        actions.append(str(value.get("action")) if isinstance(value, dict) else "?")
        rest = rest[end:].lstrip()
    return actions


def in_context(message: str, history: list[tuple[str, str]]) -> str:
    """The message, after the conversation before it."""
    if not history:
        return f"The message:\n\n{message}"
    said = "\n\n".join(f"{who}: {what}" for who, what in history)
    return f"The conversation so far:\n\n{said}\n\nThe message:\n\n{message}"


def retry(reasons: list[str]) -> str:
    joined = "\n".join(f"- {reason}" for reason in reasons)
    return f"That will not do:\n{joined}\n\nReply with one corrected JSON object."


def converse(
    client: Model,
    messages: list[dict[str, str]],
    steps: TypeAdapter[S],
    rounds_allowed: int,
    act: Callable[[S], Turn[T]],
    round_type: type[R],
) -> tuple[T | None, list[R]]:
    """Ask the model until act returns an answer, or repeats a reply it was just refused."""
    rounds: list[R] = []
    # Each reply refused since the last one act took, and why.
    refused: dict[str, list[str]] = {}
    replied = 0
    for number in range(1, rounds_allowed + 1):
        sent = messages[replied:]
        try:
            reply = client.complete(messages)
        except LLMError as exc:
            rounds.append(round_type.failed(number, exc, sent))
            return None, rounds
        messages.append({"role": "assistant", "content": reply.text})
        replied = len(messages)
        said = reply.text.strip()
        if said in refused:
            why = ["the reply repeats one already refused", *refused[said]]
            rounds.append(round_type.of(number, "repeated", reply, why, sent))
            return None, rounds

        try:
            step = steps.validate_python(loads(reply.text))
        except (ValueError, ValidationError) as exc:
            rounds.append(round_type.of(number, "unparsed", reply, faults(exc), sent))
            messages.append({"role": "user", "content": retry(faults(exc))})
            refused[said] = faults(exc)
            continue

        turn = act(step)
        rounds.append(
            round_type.of(number, turn.action, reply, turn.reasons, sent, **turn.fields)
        )
        if turn.answer is not None:
            return turn.answer, rounds
        if turn.reasons:
            refused[said] = turn.reasons
        else:
            refused.clear()
        told = turn.told if turn.told is not None else retry(turn.reasons)
        messages.append({"role": "user", "content": told})

    return None, rounds
