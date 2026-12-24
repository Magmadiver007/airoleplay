"""Round engine: narrative phase, action phase with action points, dice conflicts.

Design rules (see SPEC.md):
- The engine owns AP, costs and dice; models only propose actions.
- Every slot is recorded in `actions` (including waits and rejections), so the
  whole round state lives in the database and survives a restart.
- Turn order is derived, not stored: the character with the fewest actions
  this round goes next, ties broken by a seeded RNG.
- Conflicts (several characters going for the same `use` target or paying to
  start a conversation with the same target) are resolved at the end of the
  round by a d20 roll, atomically with closing the round.
"""
from __future__ import annotations

import difflib
import json
import re
import sqlite3
from dataclasses import dataclass
from random import Random
from typing import Callable

from ..ai.base import BudgetExceeded, ProviderError
from ..db import repo
from ..text import tokens
from .models import (
    DEFAULT_COSTS,
    HELD_TYPES,
    ActionParseError,
    ActionType,
    AgentAction,
    parse_action,
)


class EngineConfigError(RuntimeError):
    """The game is set up wrongly (e.g. an AI character without a decider)."""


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


class Dice:
    """d20 by default. Reproducible: seeded by campaign seed, round, contest, character, attempt."""

    def __init__(self, sides: int = 20):
        self.sides = sides

    def roll(self, *, seed, round_id, kind, key, character_id, attempt) -> int:
        return Random(f"{seed}:{round_id}:{kind}:{key}:{character_id}:{attempt}").randint(1, self.sides)


Decider = Callable[[DecisionRequest], str]
Narrator = Callable[[dict], str]
ModifierFn = Callable[[int, str, str], int]  # (character_id, kind, key) -> bonus to the roll

_WAIT = AgentAction(action_type=ActionType.WAIT)
REPEAT_MSG = "ты повторяешь свою прошлую реплику: придумай другое действие или выбери end_turn"
REPEAT_ACTION_MSG = (
    "ты уже делал это с этой целью в этом раунде: выбери другое действие или закончи ход (end_turn)"
)
_ONCE_PER_TARGET = {ActionType.EXAMINE, ActionType.EXPLORE, ActionType.MOVE, ActionType.USE, ActionType.COMPLEX}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.casefold()).strip()


class RoundEngine:
    def __init__(
        self,
        conn: sqlite3.Connection,
        deciders: dict[int, Decider] | None = None,
        narrator: Narrator | None = None,
        costs: dict[ActionType, int] | None = None,
        dice: Dice | None = None,
        modifier_for: ModifierFn | None = None,
    ):
        self.conn = conn
        self.deciders = dict(deciders or {})  # character_id -> decider; humans have none
        self.narrator = narrator
        self.costs = {**DEFAULT_COSTS, **(costs or {})}
        self.dice = dice or Dice()
        self.modifier_for = modifier_for or (lambda character_id, kind, key: 0)  # hook for future modifiers
        self.last_error = ""  # why the last play_round/step stopped (budget, provider failure)
        self.waiting_for: int | None = None  # character id the round waits for (a human player)

    # ---- rounds -------------------------------------------------------
    def current_round(self, campaign_id: int) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM rounds WHERE campaign_id = ? AND status IN ('narrative','action','paused')"
            " ORDER BY number DESC LIMIT 1",
            (campaign_id,),
        ).fetchone()
        return dict(row) if row else None

    def _create_round(self, campaign_id: int) -> int:
        with self.conn:
            if self.conn.execute(
                "SELECT 1 FROM actions a JOIN rounds r ON r.id = a.round_id"
                " WHERE r.campaign_id = ? AND r.status = 'done' AND a.status = 'pending_gm' LIMIT 1",
                (campaign_id,),
            ).fetchone():
                raise RuntimeError("в завершённых раундах остались неразрешённые конфликты")
            last = self.conn.execute(
                "SELECT MAX(number) FROM rounds WHERE campaign_id = ?", (campaign_id,)
            ).fetchone()[0]
            cur = self.conn.execute(
                "INSERT INTO rounds(campaign_id, number) VALUES (?, ?)", (campaign_id, (last or 0) + 1)
            )
        return cur.lastrowid

    def start_round(self, campaign_id: int) -> int:
        round_id = self._create_round(campaign_id)
        self._begin_action(round_id)
        return round_id

    def _begin_action(self, round_id: int) -> None:
        """Narrative phase: GM post, then grant AP to every active character."""
        rnd = self._round(round_id)
        cid = rnd["campaign_id"]
        ap = repo.get_campaign(self.conn, cid)["settings"]["ap_per_round"]
        if self.narrator:
            prev = self.conn.execute(
                "SELECT id FROM rounds WHERE campaign_id = ? AND number = ?", (cid, rnd["number"] - 1)
            ).fetchone()
            text = self.narrator({
                "campaign_id": cid, "round_id": round_id, "round_number": rnd["number"],
                "previous_round_id": prev["id"] if prev else None,
            })
        else:
            text = f"Раунд {rnd['number']}."
        with self.conn:
            post_id = repo.add_post(self.conn, cid, round_id, text, kind="gm", is_chapter=True)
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

    def play_round(self, campaign_id: int) -> tuple[int | None, str]:
        """Start a new round or resume the unfinished one, then run its action phase.
        Status 'paused' means budget or provider trouble: see `last_error`, fix it and call again."""
        self.last_error = ""
        rnd = self.current_round(campaign_id)
        round_id = rnd["id"] if rnd else None
        try:
            if rnd is None:
                round_id = self._create_round(campaign_id)
                self._begin_action(round_id)
            elif rnd["status"] == "narrative":
                self._begin_action(round_id)
            elif rnd["status"] == "paused":
                self._set_status(round_id, "action")
        except (BudgetExceeded, ProviderError) as e:   # the game master could not narrate
            self.last_error = str(e)
            return round_id, "paused"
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
            self._close_round(rnd, "slot_limit")
            return StepResult("done", "slot_limit")

        eligible = self._eligible(cid, round_id, settings["max_actions_per_round"])
        if not eligible:
            self._close_round(rnd, "all_done")
            return StepResult("done", "all_done")

        n = len(eligible)
        recent = self.conn.execute(
            "SELECT action_type, status FROM actions WHERE round_id = ? ORDER BY id DESC LIMIT ?",
            (round_id, n),
        ).fetchall()
        if len(recent) == n and all(r["action_type"] == "wait" or r["status"] == "rejected" for r in recent):
            self._close_round(rnd, "stalled")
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
            who = repo.get_character(self.conn, actor)
            if who["is_human"]:
                self.waiting_for = actor
                return StepResult("waiting_human", str(actor))
            raise EngineConfigError(
                f"персонаж «{who['name']}» не отмечен как человек, но для него не настроен decider"
            )

        ap_left = next(c["ap"] for c in eligible if c["id"] == actor)
        try:
            action, note = self._decide(rnd, actor, slots, ap_left)
        except BudgetExceeded as e:
            self.last_error = str(e)
            self._set_status(round_id, "paused")
            return StepResult("paused", str(e))
        status = self._apply(rnd, actor, action, slots, note)
        return StepResult("acted", status)

    def decision_request(self, round_id: int, character_id: int, attempt: int = 0,
                         last_error: str | None = None) -> DecisionRequest:
        rnd = self._round(round_id)
        return DecisionRequest(
            campaign_id=rnd["campaign_id"], round_id=round_id, round_number=rnd["number"],
            slot=self._scalar("SELECT COUNT(*) FROM actions WHERE round_id = ?", round_id),
            character_id=character_id, ap_left=repo.get_state(self.conn, character_id)["ap"],
            attempt=attempt, last_error=last_error,
        )

    def submit_action(self, round_id: int, character_id: int, raw: str) -> str:
        """Entry point for a human player. Raises ActionParseError on bad input."""
        rnd = self._round(round_id)
        if rnd["status"] != "action":
            raise ValueError("round is not in the action phase")
        cap = repo.get_campaign(self.conn, rnd["campaign_id"])["settings"]["max_actions_per_round"]
        if character_id not in {c["id"] for c in self._eligible(rnd["campaign_id"], round_id, cap)}:
            raise ValueError("character cannot act now (no AP, turn ended or action limit reached)")
        action = parse_action(raw)
        slot = self._scalar("SELECT COUNT(*) FROM actions WHERE round_id = ?", round_id)
        return self._apply(rnd, character_id, action, slot)

    # ---- deciding -----------------------------------------------------
    def _decide(self, rnd: dict, char_id: int, slot: int, ap_left: int) -> tuple[AgentAction, str]:
        last_error: str | None = None
        last_note = ""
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
                action = parse_action(raw)
            except ActionParseError as e:
                last_error = str(e)
                continue
            reason = self._repeat_reason(rnd["id"], char_id, action)
            if reason:
                last_note, last_error = reason
                continue
            return action, ""
        if last_error in (REPEAT_MSG, REPEAT_ACTION_MSG):
            return _WAIT, last_note
        return _WAIT, f"invalid_response: {last_error}"

    def _repeat_reason(self, round_id: int, char_id: int, action: AgentAction) -> tuple[str, str] | None:
        """(note, message for the model) if the action only repeats what the character already did."""
        if self._repeats_own_post(char_id, action):
            return "duplicate_post", REPEAT_MSG
        target = action.target.strip().casefold()
        if action.action_type in _ONCE_PER_TARGET and target:
            rows = self.conn.execute(
                "SELECT target FROM actions WHERE round_id = ? AND character_id = ? AND action_type = ?"
                " AND status IN ('accepted','pending_gm')",
                (round_id, char_id, action.action_type.value),
            )
            if any(r["target"].strip().casefold() == target for r in rows):
                return "duplicate_action", REPEAT_ACTION_MSG
        return None

    def _repeats_own_post(self, char_id: int, action: AgentAction) -> bool:
        new = _norm(action.post)
        if not new:
            return False
        rows = self.conn.execute(
            "SELECT post FROM actions WHERE character_id = ? AND post != ''"
            " AND status IN ('accepted','pending_gm') ORDER BY id DESC LIMIT 3",
            (char_id,),
        )
        for r in rows:
            old = _norm(r["post"])
            if new == old:
                return True
            if min(len(new), len(old)) >= 25 and difflib.SequenceMatcher(None, new, old).ratio() >= 0.9:
                return True
        return False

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
                    if t in HELD_TYPES:
                        status = "pending_gm"   # published and applied when the round is closed
            cur = self.conn.execute(
                "INSERT INTO actions(round_id, character_id, operation_id, action_type, target,"
                " intent, post, ap_cost, status, note) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (rid, char_id, op_id, t.value, action.target, action.intent, action.post, cost, status, note),
            )
            action_id = cur.lastrowid
            if status == "accepted":
                if action.post.strip():
                    self._publish(cid, rid, char_id, action, action_id)
                if t == ActionType.END_TURN:
                    self._event(cid, rid, "turn_ended", action_id, char_id, action, cost)
                elif t != ActionType.WAIT:
                    self._event(cid, rid, "action_accepted", action_id, char_id, action, cost)
        return status

    def _event(self, cid, rid, type_, action_id, char_id, action: AgentAction, cost) -> None:
        repo.add_event(self.conn, cid, rid, type_, {
            "action_id": action_id, "character_id": char_id, "action_type": action.action_type.value,
            "target": action.target, "cost": cost, "intent": action.intent,
        })

    def _publish(self, cid: int, rid: int, char_id: int, action: AgentAction, action_id: int) -> None:
        viewers: set[int] = set()
        visibility = "public"
        if action.private and action.action_type == ActionType.TALK:
            visibility = "restricted"
            viewers = {char_id}
            target = self._party_key(cid, action.target)
            if target.isdigit():
                viewers.add(int(target))
        repo.add_post(self.conn, cid, rid, action.post, author_id=char_id, kind="character",
                      action_id=action_id, visibility=visibility, viewers=viewers)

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
        """Who a conversation target is: a player character ('<id>'), a registered NPC ('npc:#<id>',
        found by name or alias) or an unregistered extra ('npc:<text>')."""
        t = target.strip().casefold()
        for c in repo.list_characters(self.conn, campaign_id, active_only=False):
            if t == str(c["id"]) or t == c["name"].casefold():
                return str(c["id"])
        npc = repo.find_npc(self.conn, campaign_id, t)
        if npc:
            return f"npc:#{npc['id']}"
        return f"npc:{t}"

    # ---- conflicts: dice at the end of the round ---------------------------
    def conflicts(self, round_id: int) -> list[dict]:
        return repo.conflicts_for_round(self.conn, round_id)

    def _contest_key(self, cid: int, action: dict) -> str:
        if action["action_type"] == "talk":
            return self._party_key(cid, action["target"])
        return action["target"].strip().casefold()

    def _resolve_conflicts(self, rnd: dict) -> None:
        """Runs inside the transaction that closes the round."""
        cid, rid = rnd["campaign_id"], rnd["id"]
        settings = repo.get_campaign(self.conn, cid)["settings"]
        rows = self.conn.execute(
            "SELECT * FROM actions WHERE round_id = ? AND ((action_type = 'use' AND status = 'pending_gm')"
            " OR (action_type = 'talk' AND ap_cost > 0 AND status = 'accepted')) ORDER BY id",
            (rid,),
        ).fetchall()
        groups: dict[tuple[str, str], list[dict]] = {}
        for r in rows:
            a = dict(r)
            groups.setdefault((a["action_type"], self._contest_key(cid, a)), []).append(a)
        names = {c["id"]: c["name"] for c in repo.list_characters(self.conn, cid, active_only=False)}
        self._merge_loose_npc_groups(groups)

        for (kind, key), acts in groups.items():
            if kind == "talk" and not key.startswith("npc:"):
                continue   # characters do not fight over each other's attention, only over NPCs
            by_char: dict[int, list[dict]] = {}
            for a in acts:
                by_char.setdefault(a["character_id"], []).append(a)
            if len(by_char) < 2:          # nobody competes
                if kind == "use":
                    for a in acts:
                        self._publish_held(cid, rid, a)
                continue

            winner, last_roll, mods, history = self._roll_off(rid, settings, kind, key, by_char)
            label_target = (repo.get_npc(self.conn, int(key.removeprefix("npc:#")))["name"]
                            if key.startswith("npc:#") else acts[0]["target"])
            conflict_id = self.conn.execute(
                "INSERT INTO conflicts(round_id, kind, target, winner_character_id) VALUES (?,?,?,?)",
                (rid, kind, label_target, winner),
            ).lastrowid
            for ch, ch_acts in by_char.items():
                self.conn.execute(
                    "INSERT INTO conflict_entries(conflict_id, character_id, action_id, roll, modifier, rolls)"
                    " VALUES (?,?,?,?,?,?)",
                    (conflict_id, ch, ch_acts[0]["id"], last_roll[ch], mods[ch], json.dumps(history[ch])),
                )
                for a in ch_acts:
                    if ch == winner:
                        if kind == "use":
                            self._publish_held(cid, rid, a)
                    else:
                        self.conn.execute(
                            "UPDATE actions SET status = 'rejected', note = 'lost_conflict' WHERE id = ?",
                            (a["id"],),
                        )
            label = "Спор за" if kind == "use" else "Спор за внимание"
            shown = ", ".join(
                f"{names[ch]} {last_roll[ch]}" + (f"{mods[ch]:+d}={last_roll[ch] + mods[ch]}" if mods[ch] else "")
                for ch in by_char
            )
            repo.add_post(self.conn, cid, rid,
                          f"🎲 {label} «{label_target}»: {shown}. Побеждает {names[winner]}.", kind="gm")
            repo.add_event(self.conn, cid, rid, "conflict_resolved", {
                "conflict_id": conflict_id, "kind": kind, "target": label_target,
                "winner_character_id": winner, "rolls": {str(ch): history[ch] for ch in by_char},
                "modifiers": {str(ch): mods[ch] for ch in by_char},
            })

    @staticmethod
    def _merge_loose_npc_groups(groups: dict) -> None:
        """Unregistered NPC targets that are variants of one name ("незнакомец" / "незнакомец в плаще")
        belong to one contest: the shorter name's words must all occur in the longer one."""
        loose = sorted((k for k in groups if k[0] == "talk" and k[1].startswith("npc:") and not k[1].startswith("npc:#")),
                       key=lambda k: len(tokens(k[1][4:])))
        canonical: list[tuple[str, str]] = []
        for key in loose:
            words = tokens(key[1][4:])
            home = next((c for c in canonical if words and tokens(c[1][4:]) <= words), None)
            if home is None:
                canonical.append(key)
            else:
                groups[home].extend(groups.pop(key))
                groups[home].sort(key=lambda a: a["id"])

    def _roll_off(self, rid, settings, kind, key, by_char):
        chars = sorted(by_char)
        mods = {c: int(self.modifier_for(c, kind, key)) for c in chars}
        history: dict[int, list[int]] = {c: [] for c in chars}
        contenders, attempt = chars, 0
        while True:
            totals = {}
            for c in contenders:
                roll = self.dice.roll(seed=settings["seed"], round_id=rid, kind=kind, key=key,
                                      character_id=c, attempt=attempt)
                history[c].append(roll)
                totals[c] = roll + mods[c]
            top = max(totals.values())
            leaders = [c for c in contenders if totals[c] == top]
            if len(leaders) == 1:
                winner = leaders[0]
                break
            contenders, attempt = leaders, attempt + 1   # tie: only the tied characters roll again
            if attempt >= 20:
                winner = min(leaders)
                break
        return winner, {c: history[c][-1] for c in chars}, mods, history

    def _publish_held(self, cid: int, rid: int, a: dict) -> None:
        self.conn.execute("UPDATE actions SET status = 'accepted' WHERE id = ?", (a["id"],))
        if a["post"].strip():
            repo.add_post(self.conn, cid, rid, a["post"], author_id=a["character_id"],
                          kind="character", action_id=a["id"])
        repo.add_event(self.conn, cid, rid, "action_accepted", {
            "action_id": a["id"], "character_id": a["character_id"], "action_type": a["action_type"],
            "target": a["target"], "cost": a["ap_cost"], "intent": a["intent"],
        })

    # ---- helpers ------------------------------------------------------
    def _round(self, round_id: int) -> dict:
        row = self.conn.execute("SELECT * FROM rounds WHERE id = ?", (round_id,)).fetchone()
        if row is None:
            raise KeyError(f"round {round_id} not found")
        return dict(row)

    def _scalar(self, sql: str, *args):
        return self.conn.execute(sql, args).fetchone()[0]

    def _eligible(self, campaign_id: int, round_id: int, cap: int | None = None) -> list[dict]:
        sql = (
            "SELECT c.id AS id, s.ap AS ap FROM characters c JOIN character_state s"
            " ON s.character_id = c.id WHERE c.campaign_id = ? AND c.active = 1"
            " AND s.ap > 0 AND s.ended = 0"
        )
        args: list = [campaign_id]
        if cap is not None:
            sql += " AND (SELECT COUNT(*) FROM actions a WHERE a.round_id = ? AND a.character_id = c.id) < ?"
            args += [round_id, cap]
        return [dict(r) for r in self.conn.execute(sql + " ORDER BY c.id", args)]

    def _set_status(self, round_id: int, status: str) -> None:
        with self.conn:
            self.conn.execute("UPDATE rounds SET status = ? WHERE id = ?", (status, round_id))

    def _close_round(self, rnd: dict, reason: str) -> None:
        """Resolve conflicts and finish the round in one transaction."""
        with self.conn:
            self._resolve_conflicts(rnd)
            self.conn.execute(
                "UPDATE rounds SET status = 'done', finished_at = CURRENT_TIMESTAMP WHERE id = ?", (rnd["id"],)
            )
            repo.add_event(self.conn, rnd["campaign_id"], rnd["id"], "round_finished", {"reason": reason})
