"""Round engine: narrative phase, action phase with action points.

Design rules (see SPEC.md):
- The engine owns AP and costs; models only propose actions.
- Every slot is recorded in `actions` (including waits and rejections), so the
  whole round state lives in the database and survives a restart.
- Turn order is derived, not stored: the character with the fewest actions
  this round goes next, ties broken by a seeded RNG.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from random import Random
from typing import Callable

from ..ai.base import BudgetExceeded, ProviderError
from ..db import repo
from .models import (
    CONTESTED_TYPES,
    DEFAULT_COSTS,
    ActionParseError,
    ActionType,
    AgentAction,
    parse_action,
)


@dataclass(frozen=True)
class DecisionRequest:
    campaign_id: int
    round_id: int
    round_number: int
    slot: int
    character_id: int
    ap_left: int
    attempt: int = 0
    last_error: str | None = None


@dataclass(frozen=True)
class StepResult:
    status: str  # acted | done | paused | waiting_human
    detail: str = ""


Decider = Callable[[DecisionRequest], str]
Narrator = Callable[[dict], str]

_WAIT = AgentAction(action_type=ActionType.WAIT)


class RoundEngine:
    def __init__(
        self,
        conn: sqlite3.Connection,
        deciders: dict[int, Decider] | None = None,
        narrator: Narrator | None = None,
        costs: dict[ActionType, int] | None = None,
    ):
        self.conn = conn
        self.deciders = dict(deciders or {})  # character_id -> decider; humans have none
        self.narrator = narrator
        self.costs = {**DEFAULT_COSTS, **(costs or {})}

    # ---- rounds -------------------------------------------------------
    def current_round(self, campaign_id: int) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM rounds WHERE campaign_id = ? AND status IN ('narrative','action','paused')"
            " ORDER BY number DESC LIMIT 1",
            (campaign_id,),
        ).fetchone()
        return dict(row) if row else None

    def start_round(self, campaign_id: int) -> int:
        with self.conn:
            last = self.conn.execute(
                "SELECT MAX(number) FROM rounds WHERE campaign_id = ?", (campaign_id,)
            ).fetchone()[0]
            cur = self.conn.execute(
                "INSERT INTO rounds(campaign_id, number) VALUES (?, ?)", (campaign_id, (last or 0) + 1)
            )
        self._begin_action(cur.lastrowid)
        return cur.lastrowid

    def _begin_action(self, round_id: int) -> None:
        """Narrative phase: GM post, then grant AP to every active character."""
        rnd = self._round(round_id)
        cid = rnd["campaign_id"]
        ap = repo.get_campaign(self.conn, cid)["settings"]["ap_per_round"]
        text = (
            self.narrator({"campaign_id": cid, "round_id": round_id, "round_number": rnd["number"]})
            if self.narrator else f"Раунд {rnd['number']}."
        )
        with self.conn:
            post_id = repo.add_post(self.conn, cid, round_id, text, kind="gm")
            self.conn.execute(
                "UPDATE rounds SET status = 'action', narration_post_id = ? WHERE id = ?",
                (post_id, round_id),
            )
            self.conn.execute(
                "UPDATE character_state SET ap = ?, ended = 0 WHERE character_id IN"
                " (SELECT id FROM characters WHERE campaign_id = ? AND active = 1)",
                (ap, cid),
            )
            repo.add_event(self.conn, cid, round_id, "round_started", {"number": rnd["number"], "ap": ap})

    def play_round(self, campaign_id: int) -> tuple[int, str]:
        """Start a new round or resume the unfinished one, then run its action phase."""
        rnd = self.current_round(campaign_id)
        if rnd is None:
            round_id = self.start_round(campaign_id)
        else:
            round_id = rnd["id"]
            if rnd["status"] == "narrative":
                self._begin_action(round_id)
            elif rnd["status"] == "paused":
                self._set_status(round_id, "action")
        return round_id, self.run_action_phase(round_id)

    def run_action_phase(self, round_id: int) -> str:
        while True:
            result = self.step(round_id)
            if result.status != "acted":
                return result.status

    # ---- one slot -----------------------------------------------------
    def step(self, round_id: int) -> StepResult:
        rnd = self._round(round_id)
        if rnd["status"] != "action":
            return StepResult(rnd["status"])
        cid = rnd["campaign_id"]
        settings = repo.get_campaign(self.conn, cid)["settings"]

        slots = self._scalar("SELECT COUNT(*) FROM actions WHERE round_id = ?", round_id)
        if slots >= settings["max_slots_per_round"]:
            self._finish(rnd, "slot_limit")
            return StepResult("done", "slot_limit")

        eligible = self._eligible(cid)
        if not eligible:
            self._finish(rnd, "all_done")
            return StepResult("done", "all_done")

        n = len(eligible)
        recent = self.conn.execute(
            "SELECT action_type, status FROM actions WHERE round_id = ? ORDER BY id DESC LIMIT ?",
            (round_id, n),
        ).fetchall()
        if len(recent) == n and all(r["action_type"] == "wait" or r["status"] == "rejected" for r in recent):
            self._finish(rnd, "stalled")
            return StepResult("done", "stalled")

        counts = {
            r["character_id"]: r["n"]
            for r in self.conn.execute(
                "SELECT character_id, COUNT(*) AS n FROM actions WHERE round_id = ? GROUP BY character_id",
                (round_id,),
            )
        }
        lowest = min(counts.get(c["id"], 0) for c in eligible)
        pool = sorted(c["id"] for c in eligible if counts.get(c["id"], 0) == lowest)
        actor = Random(f"{settings['seed']}:{round_id}:{slots}").choice(pool)

        if actor not in self.deciders:
            return StepResult("waiting_human", str(actor))

        ap_left = next(c["ap"] for c in eligible if c["id"] == actor)
        try:
            action, note = self._decide(rnd, actor, slots, ap_left)
        except BudgetExceeded as e:
            self._set_status(round_id, "paused")
            return StepResult("paused", str(e))
        status = self._apply(rnd, actor, action, slots, note)
        return StepResult("acted", status)

    def submit_action(self, round_id: int, character_id: int, raw: str) -> str:
        """Entry point for a human player. Raises ActionParseError on bad input."""
        rnd = self._round(round_id)
        if rnd["status"] != "action":
            raise ValueError("round is not in the action phase")
        if character_id not in {c["id"] for c in self._eligible(rnd["campaign_id"])}:
            raise ValueError("character cannot act now (no AP or turn ended)")
        action = parse_action(raw)
        slot = self._scalar("SELECT COUNT(*) FROM actions WHERE round_id = ?", round_id)
        return self._apply(rnd, character_id, action, slot)

    # ---- deciding -----------------------------------------------------
    def _decide(self, rnd: dict, char_id: int, slot: int, ap_left: int) -> tuple[AgentAction, str]:
        last_error: str | None = None
        for attempt in (0, 1):
            req = DecisionRequest(
                campaign_id=rnd["campaign_id"], round_id=rnd["id"], round_number=rnd["number"],
                slot=slot, character_id=char_id, ap_left=ap_left, attempt=attempt, last_error=last_error,
            )
            try:
                raw = self.deciders[char_id](req)
            except BudgetExceeded:
                raise
            except ProviderError as e:
                return _WAIT, f"provider_error: {e}"   # one failing provider must not stop the others
            try:
                return parse_action(raw), ""
            except ActionParseError as e:
                last_error = str(e)
        return _WAIT, f"invalid_response: {last_error}"

    # ---- applying -----------------------------------------------------
    def _apply(self, rnd: dict, char_id: int, action: AgentAction, slot: int, note: str = "") -> str:
        cid, rid = rnd["campaign_id"], rnd["id"]
        settings = repo.get_campaign(self.conn, cid)["settings"]
        op_id = f"c{cid}:r{rid}:s{slot}"
        t = action.action_type
        with self.conn:  # one transaction: AP, action row, post, event
            if self.conn.execute("SELECT 1 FROM actions WHERE operation_id = ?", (op_id,)).fetchone():
                return "duplicate"
            ap = repo.get_state(self.conn, char_id)["ap"]
            status, cost = "accepted", 0
            if t == ActionType.END_TURN:
                self.conn.execute(
                    "UPDATE character_state SET ap = 0, ended = 1 WHERE character_id = ?", (char_id,)
                )
            elif t != ActionType.WAIT:
                cost = self._cost(rnd, char_id, action, settings)
                if cost > ap:
                    status, cost, note = "rejected", 0, "not_enough_ap"
                else:
                    self.conn.execute(
                        "UPDATE character_state SET ap = ap - ? WHERE character_id = ?", (cost, char_id)
                    )
                    if self._conflicts(rid, char_id, action):
                        status = "pending_gm"
            cur = self.conn.execute(
                "INSERT INTO actions(round_id, character_id, operation_id, action_type, target,"
                " intent, post, ap_cost, status, note) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (rid, char_id, op_id, t.value, action.target, action.intent, action.post, cost, status, note),
            )
            action_id = cur.lastrowid
            if status != "rejected" and action.post.strip():
                repo.add_post(self.conn, cid, rid, action.post, author_id=char_id,
                              kind="character", action_id=action_id)
            event = {
                "accepted": "action_accepted", "pending_gm": "action_conflict",
            }.get(status)
            if t == ActionType.END_TURN:
                event = "turn_ended"
            if t != ActionType.WAIT and event:
                repo.add_event(self.conn, cid, rid, event, {
                    "action_id": action_id, "character_id": char_id, "action_type": t.value,
                    "target": action.target, "cost": cost, "intent": action.intent,
                })
        return status

    def _cost(self, rnd: dict, char_id: int, action: AgentAction, settings: dict) -> int:
        if action.action_type != ActionType.TALK:
            return self.costs[action.action_type]
        # Talk: the first line of a conversation costs AP, following lines are
        # free up to `free_talk_limit`, then the conversation costs AP again.
        pair = {str(char_id), self._party_key(rnd["campaign_id"], action.target)}
        free_lines: int | None = None
        for r in self.conn.execute(
            "SELECT character_id, target, ap_cost FROM actions WHERE round_id = ?"
            " AND action_type = 'talk' AND status IN ('accepted','pending_gm','resolved') ORDER BY id",
            (rnd["id"],),
        ):
            if {str(r["character_id"]), self._party_key(rnd["campaign_id"], r["target"])} == pair:
                free_lines = 0 if r["ap_cost"] > 0 else (free_lines or 0) + 1
        if free_lines is None or free_lines >= settings["free_talk_limit"]:
            return self.costs[ActionType.TALK]
        return 0

    def _party_key(self, campaign_id: int, target: str) -> str:
        """Character id (as str) if the target names a character, else an NPC key."""
        t = target.strip().casefold()
        for c in repo.list_characters(self.conn, campaign_id, active_only=False):
            if t == str(c["id"]) or t == c["name"].casefold():
                return str(c["id"])
        return f"npc:{t}"

    def _conflicts(self, round_id: int, char_id: int, action: AgentAction) -> bool:
        if action.action_type not in CONTESTED_TYPES or not action.target.strip():
            return False
        wanted = action.target.strip().casefold()
        # casefold in Python: SQLite lower() does not handle Cyrillic
        rows = self.conn.execute(
            "SELECT target FROM actions WHERE round_id = ? AND character_id != ? AND action_type = ?"
            " AND status IN ('accepted','pending_gm')",
            (round_id, char_id, action.action_type.value),
        )
        return any(r["target"].strip().casefold() == wanted for r in rows)

    # ---- GM hooks (used by the game master agent in step 4) ----------
    def pending_conflicts(self, round_id: int) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM actions WHERE round_id = ? AND status = 'pending_gm' ORDER BY id", (round_id,)
        )
        return [dict(r) for r in rows]

    def resolve_conflict(self, action_id: int, outcome: str) -> None:
        act = self.conn.execute("SELECT * FROM actions WHERE id = ?", (action_id,)).fetchone()
        if act is None or act["status"] != "pending_gm":
            raise ValueError("action is not waiting for the game master")
        rnd = self._round(act["round_id"])
        with self.conn:
            self.conn.execute("UPDATE actions SET status = 'resolved' WHERE id = ?", (action_id,))
            repo.add_post(self.conn, rnd["campaign_id"], rnd["id"], outcome, kind="gm")
            repo.add_event(self.conn, rnd["campaign_id"], rnd["id"], "conflict_resolved",
                           {"action_id": action_id, "outcome": outcome})

    # ---- helpers ------------------------------------------------------
    def _round(self, round_id: int) -> dict:
        row = self.conn.execute("SELECT * FROM rounds WHERE id = ?", (round_id,)).fetchone()
        if row is None:
            raise KeyError(f"round {round_id} not found")
        return dict(row)

    def _scalar(self, sql: str, *args):
        return self.conn.execute(sql, args).fetchone()[0]

    def _eligible(self, campaign_id: int) -> list[dict]:
        rows = self.conn.execute(
            "SELECT c.id AS id, s.ap AS ap FROM characters c JOIN character_state s"
            " ON s.character_id = c.id WHERE c.campaign_id = ? AND c.active = 1"
            " AND s.ap > 0 AND s.ended = 0 ORDER BY c.id",
            (campaign_id,),
        )
        return [dict(r) for r in rows]

    def _set_status(self, round_id: int, status: str) -> None:
        with self.conn:
            self.conn.execute("UPDATE rounds SET status = ? WHERE id = ?", (status, round_id))

    def _finish(self, rnd: dict, reason: str) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE rounds SET status = 'done', finished_at = CURRENT_TIMESTAMP WHERE id = ?", (rnd["id"],)
            )
            repo.add_event(self.conn, rnd["campaign_id"], rnd["id"], "round_finished", {"reason": reason})
