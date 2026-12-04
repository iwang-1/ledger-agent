from ledger_agent.guard import numbers, ungrounded

R = [{"total_market_value": "1234.5678", "twr_pct": "7.12", "n": "485"}]


def test_grounded_with_formatting_and_rounding():
    assert ungrounded("It was $1,234.57 or about 1235 total, up 7.12%.", "q", R) == []


def test_fabricated_number_is_caught():
    assert ungrounded("The value was $1,300.00.", "q", R) == ["$1,300.00"]


def test_iso_dates_and_question_numbers_are_ignored():
    assert ungrounded("As of 2026-06-30 the top 3 holdings…", "Show the top 3 on 2026-06-30", R) == []


def test_no_tool_results_means_any_number_is_ungrounded():
    assert ungrounded("It is 42.", "q", []) == ["42"]


def test_negative_numbers_keep_sign():
    assert numbers("-$5.50")[0][1] == -5.5
    assert ungrounded("Loss of -$5.50", "q", [{"x": "-5.50"}]) == []
    assert ungrounded("Loss of $5.50", "q", [{"x": "-5.50"}]) == ["$5.50"]
