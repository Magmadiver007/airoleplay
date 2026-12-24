from roleplay.text import overused, tokens


def test_tokens_drop_short_words_and_case():
    assert tokens("Незнакомец В ПЛАЩЕ") == {"незнакомец", "плаще"}


def test_overused_finds_openings_and_repeated_words():
    posts = ["Хватит с меня этих стен.", "Хватит с меня болтовни.", "Хватит с меня глазения на камни.",
             "Резкий жест.", "Хватит с меня того шарфа."]
    openings, words = overused(posts)
    assert openings == ["хватит с"]


def test_overused_words_and_excluded_names():
    posts = [f"{n}, я кутаюсь в свой огромный шарф и дрожу" for n in ("Мира", "Мира", "Мира", "Элиан", "Мира")]
    openings, words = overused(posts, exclude={"мира", "элиан"})
    assert "шарф" in words and "мира" not in words


def test_overused_needs_enough_material():
    assert overused(["Хватит с меня", "Хватит с меня"]) == ([], [])
