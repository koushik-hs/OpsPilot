"""Deterministic tool-calling turns for tests and local rehearsals."""

from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from .model import ModelError, ModelTurn, TokenUsage, ToolCall, ToolReply, ToolSpec


@dataclass(frozen=True)
class ScriptedTurn:
    calls: Tuple[ToolCall, ...] = ()
    text: str = ""


class ScriptedAdapter:
    """Replay a fixed sequence and record replies without contacting a model."""

    def __init__(self, turns: Sequence[ScriptedTurn]):
        self._turns = tuple(turns)
        self._next = 0
        self._current: Optional[ModelTurn] = None
        self.replies: List[Tuple[ToolReply, ...]] = []

    def start(self, prompt: str, tool_specs: Sequence[ToolSpec]) -> ModelTurn:
        if self._current is not None:
            raise ModelError("The scripted conversation has already started")
        return self._next_turn()

    def resume(self, turn: ModelTurn, replies: Sequence[ToolReply]) -> ModelTurn:
        if turn is not self._current or not turn.calls:
            raise ModelError("The current scripted turn has no pending calls")
        if sorted(reply.call_id for reply in replies) != sorted(call.id for call in turn.calls):
            raise ModelError("Provide exactly one reply for every call in this scripted turn")
        self.replies.append(tuple(replies))
        return self._next_turn()

    def _next_turn(self) -> ModelTurn:
        if self._next >= len(self._turns):
            raise ModelError("The scripted conversation ran out of turns")
        entry = self._turns[self._next]
        self._next += 1
        if len({call.id for call in entry.calls}) != len(entry.calls):
            raise ModelError("A scripted turn has duplicate call IDs")
        self._current = ModelTurn(entry.text, entry.calls, TokenUsage(0, 0, 0, 0, 0), "STOP", (), ())
        return self._current

    def restore_turn(self, step: int, turn: ModelTurn) -> None:
        if not 1 <= step <= len(self._turns):
            raise ModelError("The saved step is outside the scripted conversation")
        self._next = step
        self._current = turn
