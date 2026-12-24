"""Small text helpers: word tokens and detection of over-used words and openings."""
from __future__ import annotations

import re
from collections import Counter

_WORD = re.compile(r"[\w-]+", re.UNICODE)

_STOP = set("""
это этот эта эти этой этом того тому как так что чтобы если или для при над под про без все всё всех
его ему её их она они оно мне меня тебе тебя нам нас вам вас ним нее него них там тут здесь ещё уже
только даже очень просто когда пока потому который которая которые которых которое будто будет были было
была быть есть нет еще вот вон себя свой своё свою своих свои своей этих чтоб также тоже можно нужно надо
пусть давай ладно ведь разве неужели каждый один одна одно кто чего чем тем кого кому
""".split())


def tokens(text: str) -> set[str]:
    """Words of 3+ letters, lower-cased: for comparing names and targets."""
    return {w for w in _WORD.findall(text.casefold()) if len(w) >= 3}


def _stem(word: str) -> str:
    return word[:4]


def overused(posts: list[str], exclude: set[str] | None = None, window: int = 8) -> tuple[list[str], list[str]]:
    """Habits in a character's recent posts: (openings, words) that repeat too often.

    openings: the first two words of a post that start three or more of the last `window` posts;
    words: content words that occur in at least half of the last `window` posts (need 4+ posts).
    """
    recent = [p for p in posts if p.strip()][-window:]
    if len(recent) < 4:
        return [], []
    skip = {_stem(w) for w in (exclude or set())}
    openings = Counter(" ".join(_WORD.findall(p.casefold())[:2]) for p in recent)
    repeated_openings = [o for o, n in openings.items() if n >= 3 and len(o) > 5]

    presence: Counter = Counter()
    surface: dict[str, Counter] = {}
    for p in recent:
        seen = set()
        for w in _WORD.findall(p.casefold()):
            if len(w) < 4 or w in _STOP or _stem(w) in skip:
                continue
            st = _stem(w)
            if st not in seen:
                seen.add(st)
                presence[st] += 1
            surface.setdefault(st, Counter())[w] += 1
    need = (len(recent) + 1) // 2
    words = [surface[st].most_common(1)[0][0] for st, n in presence.most_common() if n >= need][:4]
    return repeated_openings, words
