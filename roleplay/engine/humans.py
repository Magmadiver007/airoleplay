"""Plays 'human' characters through the same entry point a real player uses.

A human character has no decider: the round stops with `waiting_human` and waits for
`submit_action`. `HumanDriver` lets a stand-in (for example an AI that emulates a
player, or a script in tests) answer when the round waits for such a character.
Characters without a stand-in stay waiting for a real person.
"""
from __future__ import annotations

import json

from ..ai.base import BudgetExceeded, ProviderError
from .engine import Decider, RoundEngine
from .models import ActionParseError

_END_TURN = json.dumps({"action_type": "end_turn"})
_WAIT = json.dumps({"action_type": "wait"})


class HumanDriver:
    def __init__(self, engine: RoundEngine, players: dict[int, Decider]):
        self.engine = engine
        self.players = dict(players)   # character_id -> stand-in producing the raw JSON action

    def play_round(self, campaign_id: int) -> tuple[int | None, str]:
        round_id, status = self.engine.play_round(campaign_id)
        while status == "waiting_human":
            who = self.engine.waiting_for
            if who not in self.players:
                return round_id, status          # a real person has to act
            status = self._act(round_id, who) or self.engine.run_action_phase(round_id)
        return round_id, status

    def _act(self, round_id: int, char_id: int) -> str | None:
        """One action of a stand-in. Returns 'paused' on budget trouble, otherwise None."""
        error = None
        for attempt in (0, 1):
            req = self.engine.decision_request(round_id, char_id, attempt, error)
            try:
                raw = self.players[char_id](req)
            except BudgetExceeded as e:
                self.engine.last_error = str(e)
                self.engine._set_status(round_id, "paused")
                return "paused"
            except ProviderError as e:
                self.engine.last_error = str(e)
                raw = _WAIT                           # a player who could not answer just waits
            try:
                self.engine.submit_action(round_id, char_id, raw)
                return None
            except ActionParseError as e:
                error = str(e)
        self.engine.submit_action(round_id, char_id, _END_TURN)   # a player who keeps failing passes
        return None
