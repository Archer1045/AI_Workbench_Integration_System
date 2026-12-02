from content_filter import is_always_blocked, is_hard_blocked


def test_lolita_fashion_terms_do_not_match_loli_substring() -> None:
    assert is_always_blocked("gothic_lolita") is False
    assert is_always_blocked("gothic lolita fashion") is False


def test_standalone_or_delimited_blocked_terms_still_match() -> None:
    assert is_always_blocked("loli walking") is True
    assert is_always_blocked("loli_girl") is True
    assert is_always_blocked("underage-girl") is True
    assert is_always_blocked("萝莉") is True


def test_hard_blocked_keywords_are_currently_disabled() -> None:
    """记录当前策略：HARD_BLOCKED_KEYWORDS 于 2026-12-01 被整段注释，列表为空。

    依据 decisions.md 同日条目，主人确认保持现状。若以后恢复该列表，这条会失败，
    提醒同步决策记录。
    """
    from content_filter import HARD_BLOCKED_KEYWORDS

    assert HARD_BLOCKED_KEYWORDS == []
    assert is_hard_blocked("animal sex") is False
