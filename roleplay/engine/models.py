"""Action schema, costs and parsing of model replies."""
from __future__ import annotations

import json
import re
from enum import Enum

from pydantic import BaseModel, ConfigDict, ValidationError, model_validator


class ActionType(str, Enum):
    TALK = "talk"
    EXAMINE = "examine"
    EXPLORE = "explore"
    MOVE = "move"
    USE = "use"
    COMPLEX = "complex"
    WAIT = "wait"
    END_TURN = "end_turn"


# Costs are decided by the engine only. Anything the model claims is ignored.
DEFAULT_COSTS: dict[ActionType, int] = {
    ActionType.TALK: 1,       # starting a conversation; free lines handled by the engine
    ActionType.EXAMINE: 1,
    ActionType.EXPLORE: 2,
    ActionType.MOVE: 1,
    ActionType.USE: 1,
    ActionType.COMPLEX: 2,
    ActionType.WAIT: 0,
    ActionType.END_TURN: 0,
}

# Different characters going for the same target in one round is a conflict that is
# resolved by a d20 roll at the end of the round:
#   use  - the winner's action succeeds, the others fail (posts are held until then);
#   talk - only a paid conversation start with an NPC counts; the winner gets the NPC's attention.
CONTESTED_TYPES = {ActionType.USE, ActionType.TALK}
HELD_TYPES = {ActionType.USE}   # published only when the round's conflicts are resolved

_TARGET_REQUIRED = {ActionType.TALK, ActionType.USE, ActionType.EXAMINE}


class ActionParseError(ValueError):
    pass


class AgentAction(BaseModel):
    model_config = ConfigDict(extra="ignore")  # e.g. a made-up "ap_cost" is dropped

    action_type: ActionType
    target: str = ""
    post: str = ""
    intent: str = ""
    private: bool = False   # whisper: only for a "talk" to a character; seen by the addressee and the GM

    @model_validator(mode="after")
    def _check_target(self):
        if self.action_type in _TARGET_REQUIRED and not self.target.strip():
            raise ValueError(f"action '{self.action_type.value}' requires a target")
        return self


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def parse_action(raw: str) -> AgentAction:
    text = _FENCE.sub("", raw.strip()).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            raise ActionParseError("reply is not JSON")
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError as e:
            raise ActionParseError(f"invalid JSON: {e}") from e
    if not isinstance(data, dict):
        raise ActionParseError("JSON must be an object")
    try:
        return AgentAction.model_validate(data)
    except ValidationError as e:
        raise ActionParseError(str(e)) from e
