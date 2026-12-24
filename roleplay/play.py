"""Play a character yourself in the terminal.

The character is a "human": the engine waits for its actions through `submit_action`, exactly as it
would for a real player in a future web interface. The other characters stay AI.

Commands (one line each):
    talk Грим: Хозяин, что случилось?       talk <кому>: <что говорите>
    examine тело                             examine <что>[: как именно]
    use ключ: беру | хочу открыть сундук     use <что>[: как] [| тайное намерение, его видит только мастер]
    explore подвал   move переулок   complex взломать замок: ...   wait   end
    /w Грим: текст     шёпот (слышит только адресат и мастер)
    /who  /me  /chapter  /help  /quit
"""
from __future__ import annotations

import json
from typing import Callable

from .db import repo
from .watch import format_post

VERBS = {
    "talk": ("talk", "say", "говорить", "сказать", "говорю", "скажу", "поговорить"),
    "examine": ("examine", "look", "осмотреть", "осматриваю", "смотреть", "изучить"),
    "explore": ("explore", "исследовать", "исследую"),
    "move": ("move", "go", "идти", "пойти", "иду", "перейти"),
    "use": ("use", "take", "использовать", "применить", "взять", "беру"),
    "complex": ("complex", "сложное", "попытаться"),
    "wait": ("wait", "ждать", "жду", "ожидать"),
    "end_turn": ("end", "end_turn", "конец", "закончить"),
}
ALIASES = {alias: verb for verb, names in VERBS.items() for alias in names}

HELP = """Как ходить (одна строка = одно действие):
  talk Грим: Хозяин, что случилось?      сказать (первая реплика собеседнику стоит очко, дальше бесплатно)
  examine тело                            осмотреть (1 очко)
  explore подвал                          исследовать (2 очка)
  move переулок                           переместиться (1 очко)
  use ключ: беру | хочу открыть сундук    использовать; после «|» тайное намерение, его видит только мастер
  complex взломать замок: ...             сложное действие (2 очка)
  wait                                    подождать, end  закончить ход
  /w Грим: текст                          шёпот: слышит только адресат и мастер
  /who  кто в сцене     /me  ваша анкета и очки     /chapter  последняя глава
  /help  эта справка    /quit  сохранить и выйти
После «:» можно написать текст от первого лица, он попадёт в ленту. Можно писать и по-русски:
  говорю Грим: ...   осматриваю тело   беру ключ   иду переулок   жду   конец"""


class QuitGame(Exception):
    """The player asked to stop; nothing is lost, the game resumes where it was."""


class ParseError(ValueError):
    pass


def parse_line(line: str) -> tuple[str, object]:
    """('action', {..}) for a move, ('command', (name, argument)) for a slash command."""
    text = line.strip()
    if text.startswith("/"):
        name, _, arg = text[1:].partition(" ")
        name = name.casefold()
        if name == "w":
            target, sep, post = arg.partition(":")
            if not sep or not target.strip() or not post.strip():
                raise ParseError("шёпот пишется так: /w Грим: текст")
            return "action", {"action_type": "talk", "target": target.strip(), "post": post.strip(), "private": True}
        if name in ("who", "me", "chapter", "help", "quit"):
            return "command", (name, arg.strip())
        raise ParseError(f"неизвестная команда /{name}. Напишите /help")

    intent = ""
    if "|" in text:
        text, intent = (part.strip() for part in text.split("|", 1))
    word, _, rest = text.partition(" ")
    verb = ALIASES.get(word.casefold())
    if verb is None:
        raise ParseError(f"неизвестное действие «{word}». Напишите /help")
    if verb in ("wait", "end_turn"):
        return "action", {"action_type": verb}
    target, post = rest.strip(), ""
    if ":" in rest:
        target, post = (part.strip() for part in rest.split(":", 1))
    if verb in ("talk", "examine", "use") and not target:
        raise ParseError(f"{word}: укажите цель, например «{word} Грим: ...»")
    if verb == "talk" and not post:
        raise ParseError("что вы говорите? Пример: talk Грим: Хозяин, что случилось?")
    return "action", {"action_type": verb, "target": target, "post": post, "intent": intent}


class TerminalPlayer:
    """A decider that asks a person. Plug it into HumanDriver for the character the person plays."""

    def __init__(self, conn, character_id: int, input_fn: Callable[[str], str] | None = None,
                 output: Callable[[str], None] = print):
        self.conn, self.cid = conn, character_id
        self._input = input_fn or (lambda prompt: input(prompt))   # looked up when called, not when defined
        self._out = output
        self._seen: int | None = None
        self._first = True

    # -- what the player sees ----------------------------------------------------------
    def _status_line(self) -> str:
        row = self.conn.execute(
            "SELECT action_type, target, status, note FROM actions WHERE character_id = ? ORDER BY id DESC LIMIT 1",
            (self.cid,)).fetchone()
        if not row or row["action_type"] in ("wait", "end_turn"):
            return ""
        result = ("итог станет известен в конце раунда" if row["status"] == "pending_gm" else
                  "ПРОВАЛ: проиграли спор" if row["note"] == "lost_conflict" else
                  "отклонено: не хватило очков" if row["note"] == "not_enough_ap" else
                  "принято" if row["status"] == "accepted" else row["status"])
        return f"Ваше последнее действие: {row['action_type']} «{row['target']}»: {result}"

    def _show(self, req) -> None:
        visible = repo.feed(self.conn, req.campaign_id, viewer_id=self.cid)
        if self._seen is None:
            chapter = repo.chapters(self.conn, req.campaign_id, 1)
            if chapter:
                self._out(f"\n=== Глава {chapter[0]['round_number']} ===\n{chapter[0]['body']}\n")
            fresh = repo.round_posts(self.conn, req.campaign_id, req.round_id, self.cid)
        else:
            fresh = [p for p in visible if p["id"] > self._seen]
        for post in fresh:
            self._out(format_post(post))
        self._seen = visible[-1]["id"] if visible else 0
        status = self._status_line()
        if status:
            self._out(status)
        name = repo.get_character(self.conn, self.cid)["name"]
        self._out(f"── Раунд {req.round_number} · {name} · очки действий: {req.ap_left} ──")
        if self._first:
            self._out("Подсказка: /help покажет команды. Пример: talk Грим: Хозяин, что случилось?")
            self._first = False

    def _who(self, req) -> None:
        for c in repo.list_characters(self.conn, req.campaign_id):
            self._out(f"  {c['name']}{' (это вы)' if c['id'] == self.cid else ''}: {c['personality'][:70]}")
        for n in repo.list_npcs(self.conn, req.campaign_id, statuses=("active",)):
            self._out(f"  {n['name']} [NPC]: {n['role']}. {n['description']}")

    def _me(self, req) -> None:
        c = repo.get_character(self.conn, self.cid)
        self._out(f"{c['name']}. {c['bio']}\n  Характер: {c['personality']}\n  Манера речи: {c['speech_style']}\n"
                  f"  Цели: {c['goals']}\n  Секреты: {c['secrets']}\n  Очки действий: {req.ap_left}")

    # -- the decider ----------------------------------------------------------------------
    def __call__(self, req) -> str:
        self._show(req)
        while True:
            try:
                line = self._input("> ")
            except (EOFError, KeyboardInterrupt):
                raise QuitGame
            if not line.strip():
                continue
            try:
                kind, payload = parse_line(line)
            except ParseError as e:
                self._out(f"Не понял: {e}")
                continue
            if kind == "action":
                self._out("… ходят остальные")
                return json.dumps(payload, ensure_ascii=False)
            name, _arg = payload
            if name == "quit":
                raise QuitGame
            if name == "help":
                self._out(HELP)
            elif name == "who":
                self._who(req)
            elif name == "me":
                self._me(req)
            elif name == "chapter":
                chapter = repo.chapters(self.conn, req.campaign_id, 1)
                self._out(chapter[0]["body"] if chapter else "(книга ещё не начата)")
