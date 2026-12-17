"""H15: replay metrics and rules (pure parts)."""
from mozuk.forge import routereval as E

OLD, NEW = E.RULES["old"], E.RULES["new"]


def test_old_rule_needs_both_new_rule_has_two_ways():
    assert not E.fires(0.85, 0, OLD) and E.fires(0.80, 2, OLD) and not E.fires(0.79, 5, OLD)
    assert E.fires(0.80, 0, NEW) and E.fires(0.72, 2, NEW)
    assert not E.fires(0.79, 1, NEW) and not E.fires(0.71, 9, NEW)


def test_pick_keeps_two_best():
    cands = [(0.75, 2, "b"), (0.90, 0, "a"), (0.73, 3, "c"), (0.60, 9, "d")]
    assert E.pick(cands, NEW) == ["a", "b"]
    assert E.pick(cands, OLD) == []


def test_metrics():
    cases = [{"truth": {"a"}, "reachable": {"a"}, "s": ["a", "x"]},   # 1 of 2 right, found
             {"truth": {"b"}, "reachable": {"b"}, "s": []},           # missed
             {"truth": set(), "reachable": set(), "s": ["x"]},        # fired on a no-tool prompt
             {"truth": set(), "reachable": set(), "s": []},
             {"truth": {"z"}, "reachable": set(), "s": []}]           # used tool not reachable: not in recall
    m = E.metrics(cases, lambda c: c["s"])
    assert m["precision"] == 1 / 3 and m["recall"] == 1 / 2 and m["fire_rate"] == 2 / 5
    assert m["no_tool"] == 2 and m["no_tool_fire_rate"] == 1 / 2


def test_history_leaves_own_session_out_is_done_by_the_loader_and_needs_two_sessions():
    case = {"history": [(0.9, "s1", ["a"]), (0.85, "s2", ["a", "b"]), (0.79, "s3", ["b"])]}
    assert E.history_pick(case) == ["a"]
    assert E.history_pick({"history": [(0.9, "s1", ["a"])]}) == []


def test_turn_of_takes_the_last_request_at_or_before_the_line():
    assert E.turn_of([3, 10, 20], 9) == 3
    assert E.turn_of([3, 10, 20], 10) == 10
    assert E.turn_of([3, 10, 20], 99) == 20
    assert E.turn_of([3, 10], 1) is None


def test_history_suggest_needs_two_sessions_and_caps_at_two_tools():
    hits = [("a", {"x", "y"}), ("b", {"x"}), ("c", {"y", "z"}), ("d", {"z"})]
    assert E.history_suggest(hits) == ["x", "y"]  # x and y in two sessions each; z also has two, x sorts first
    assert E.history_suggest([("a", {"x"})]) == []  # one session alone is not a suggestion
    assert E.history_suggest([]) == []
