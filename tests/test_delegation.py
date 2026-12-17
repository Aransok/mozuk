import json

from conftest import META_KEYS, text_reply, tool_result, tool_use, user, write_jsonl
from mozuk.archive import archive_tree
from mozuk.delegation import get_delegation, link_delegations
from mozuk.index_db import open_index


def _append(path, objs):
    with open(path, "a", encoding="utf-8", newline="") as f:
        f.write("".join(json.dumps(o) + "\n" for o in objs))


def _unlinked(data):
    conn = open_index(data)
    try:
        return {r[0]: r[1] for r in conn.execute("SELECT * FROM delegation_unlinked")}
    finally:
        conn.close()


def _kinds(data):
    conn = open_index(data)
    try:
        return {r[0]: r[1] for r in conn.execute("SELECT tool_use_id, result_kind FROM delegation_link")}
    finally:
        conn.close()


def _agent(tree, name, tid, child_text):
    aid = name.ljust(17, "0")
    write_jsonl(tree.subagents / f"agent-{aid}.jsonl",
                [user(tree.sid, "task", aid), text_reply(tree.sid, child_text, aid)])
    (tree.subagents / f"agent-{aid}.meta.json").write_text(json.dumps(dict(META_KEYS, toolUseId=tid)))


def test_links_all_three_with_text_retrievable(projects_tree, tmp_path):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    rep = link_delegations(data)
    assert (rep.linked, rep.already_done) == (3, 0)
    for tid, report in zip(projects_tree.tool_use_ids, projects_tree.reports):
        d = get_delegation(data, tid)
        assert d["prompt"] == "do " + tid
        assert d["report"] == report
        assert d["result_text"] == report
        assert d["result_kind"] == "result"
        assert d["session_id"] == projects_tree.sid
        assert d["model"] == "demo-model"


def test_rerun_is_idempotent(projects_tree, tmp_path):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    first = link_delegations(data)
    again = link_delegations(data)
    assert again.linked == 0
    assert again.already_done == first.linked


def test_meta_without_parent_tool_use_is_unlinked(projects_tree, tmp_path):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    link_delegations(data)
    assert "no matching" in _unlinked(data)["toolu_wf"]  # fixture's workflow agent has no parent tool_use


def test_workflow_agent_linked(projects_tree, tmp_path):
    sid = projects_tree.sid
    _append(projects_tree.main, [tool_use(sid, "toolu_wf", "wf prompt"), tool_result(sid, "toolu_wf", "wf done")])
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    link_delegations(data)
    d = get_delegation(data, "toolu_wf")
    assert "workflows/wf-1/" in d["child_archive_path"]
    assert (d["prompt"], d["report"]) == ("wf prompt", "wf done")


def _handback_child(tree, name, tid, message):
    """Child whose last assistant message is a SubagentHandback tool call (no text block)."""
    aid = name.ljust(17, "0")
    call = {"type": "assistant", "sessionId": tree.sid, "agentId": aid, "message": {
        "role": "assistant", "content": [
            {"type": "tool_use", "id": "toolu_hb_" + name, "name": "SubagentHandback",
             "input": {"message": message}}]}}
    write_jsonl(tree.subagents / f"agent-{aid}.jsonl", [user(tree.sid, "task", aid), call])
    (tree.subagents / f"agent-{aid}.meta.json").write_text(json.dumps(dict(META_KEYS, toolUseId=tid)))


def _async_result(sid, tid, text):
    r = tool_result(sid, tid, text)
    r["toolUseResult"] = {"status": "async_launched", "agentId": "x"}
    return r


def test_report_source_comes_from_structure_not_length(projects_tree, tmp_path):
    sid = projects_tree.sid
    long_ack = "Async agent launched successfully. " + "padding " * 200  # long ack must not count as a report
    _agent(projects_tree, "m", "toolu_miss", "never returned")
    _handback_child(projects_tree, "h", "toolu_hb", "the real report")
    _handback_child(projects_tree, "k", "toolu_nohb", "unused")
    _agent(projects_tree, "q", "toolu_async_nohb", "text only, no handback call")
    _append(projects_tree.main, [
        tool_use(sid, "toolu_miss", "p1"), tool_use(sid, "toolu_hb", "p2"), tool_use(sid, "toolu_nohb", "p3"),
        tool_use(sid, "toolu_async_nohb", "p4"),
        _async_result(sid, "toolu_hb", long_ack), tool_result(sid, "toolu_nohb", "finished sync"),
        _async_result(sid, "toolu_async_nohb", "ack")])
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    link_delegations(data)
    kinds = _kinds(data)
    assert kinds["toolu_miss"] == "unknown"
    assert kinds["toolu_hb"] == "handback"
    assert kinds["toolu_nohb"] == "result"
    assert kinds["toolu_async_nohb"] == "unknown"
    assert get_delegation(data, "toolu_miss")["report"] is None
    assert get_delegation(data, "toolu_hb")["report"] == "the real report"
    assert get_delegation(data, "toolu_hb")["result_text"] == long_ack
    assert get_delegation(data, "toolu_nohb")["report"] == "finished sync"
    assert get_delegation(data, "toolu_async_nohb")["report"] is None


def test_unlinked_then_linked_when_parent_arrives(projects_tree, tmp_path):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    link_delegations(data)
    assert "toolu_wf" in _unlinked(data)
    _append(projects_tree.main, [tool_use(projects_tree.sid, "toolu_wf", "late")])
    archive_tree(projects_tree.root, data)
    assert link_delegations(data).linked == 1
    assert "toolu_wf" not in _unlinked(data)


def _notif(sid, tid, status, result=None):
    body = f"<task-notification>\n<task-id>x</task-id>\n<tool-use-id>{tid}</tool-use-id>\n<status>{status}</status>\n"
    if result is not None:
        body += f"<result>{result}</result>\n"
    return user(sid, body + "</task-notification>")


def _kind_row(data, tid):
    conn = open_index(data)
    try:
        return conn.execute("SELECT result_kind, notif_status FROM delegation_link WHERE tool_use_id=?",
                            (tid,)).fetchone()
    finally:
        conn.close()


def test_async_run_without_handback_takes_report_from_completed_notification(projects_tree, tmp_path):
    sid = projects_tree.sid
    _agent(projects_tree, "n", "toolu_n", "child final text")
    _append(projects_tree.main, [tool_use(sid, "toolu_n", "pn"), _async_result(sid, "toolu_n", "ack"),
                                 _notif(sid, "toolu_n", "completed", "the notified report")])
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    link_delegations(data)
    assert tuple(_kind_row(data, "toolu_n")) == ("notification", "completed")
    assert get_delegation(data, "toolu_n")["report"] == "the notified report"


def test_failed_and_killed_notifications_stay_unknown_and_are_not_rechecked(projects_tree, tmp_path):
    sid = projects_tree.sid
    _agent(projects_tree, "f", "toolu_f", "x")
    _agent(projects_tree, "k", "toolu_k", "x")
    _append(projects_tree.main, [
        tool_use(sid, "toolu_f", "pf"), _async_result(sid, "toolu_f", "ack"), _notif(sid, "toolu_f", "failed"),
        tool_use(sid, "toolu_k", "pk"), _async_result(sid, "toolu_k", "ack"), _notif(sid, "toolu_k", "killed")])
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    link_delegations(data)
    assert tuple(_kind_row(data, "toolu_f")) == ("unknown", "failed")
    assert tuple(_kind_row(data, "toolu_k")) == ("unknown", "killed")
    assert get_delegation(data, "toolu_f")["report"] is None
    again = link_delegations(data)
    assert again.linked == 0  # terminal without a report: nothing can change


def test_unknown_link_is_rechecked_when_child_finishes_later(projects_tree, tmp_path):
    sid = projects_tree.sid
    _append(projects_tree.main, [tool_use(sid, "toolu_late", "pl"), _async_result(sid, "toolu_late", "ack")])
    aid = "late".ljust(17, "0")
    write_jsonl(projects_tree.subagents / f"agent-{aid}.jsonl", [user(sid, "task", aid)])  # still running
    (projects_tree.subagents / f"agent-{aid}.meta.json").write_text(json.dumps(dict(META_KEYS, toolUseId="toolu_late")))
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    link_delegations(data)
    assert _kind_row(data, "toolu_late")[0] == "unknown"
    call = {"type": "assistant", "sessionId": sid, "agentId": aid, "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "toolu_hb_late", "name": "SubagentHandback", "input": {"message": "done now"}}]}}
    _append(projects_tree.subagents / f"agent-{aid}.jsonl", [call])
    archive_tree(projects_tree.root, data)
    link_delegations(data)
    assert _kind_row(data, "toolu_late")[0] == "handback"
    assert get_delegation(data, "toolu_late")["report"] == "done now"


def test_child_spawned_by_a_subagent_links_to_the_subagent_transcript(projects_tree, tmp_path):
    sid = projects_tree.sid
    pid, cid = "p".ljust(17, "0"), "c".ljust(17, "0")
    write_jsonl(projects_tree.subagents / f"agent-{pid}.jsonl",
                [user(sid, "task", pid), tool_use(sid, "toolu_nest", "nested prompt", pid),
                 tool_result(sid, "toolu_nest", "nested done")])
    (projects_tree.subagents / f"agent-{pid}.meta.json").write_text(json.dumps(dict(META_KEYS, toolUseId="toolu_p")))
    write_jsonl(projects_tree.subagents / f"agent-{cid}.jsonl", [user(sid, "task", cid), text_reply(sid, "x", cid)])
    (projects_tree.subagents / f"agent-{cid}.meta.json").write_text(
        json.dumps(dict(META_KEYS, toolUseId="toolu_nest", spawnDepth=2)))
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    link_delegations(data)
    assert "toolu_nest" not in _unlinked(data)
    d = get_delegation(data, "toolu_nest")
    assert (d["prompt"], d["report"], d["result_kind"]) == ("nested prompt", "nested done", "result")
    assert f"agent-{pid}" in d["parent_archive_path"]


def test_skill_fork_without_tool_use_id_in_meta_links_by_agent_id(projects_tree, tmp_path):
    sid = projects_tree.sid
    aid = "s".ljust(17, "0")
    write_jsonl(projects_tree.subagents / f"agent-{aid}.jsonl", [user(sid, "task", aid), text_reply(sid, "x", aid)])
    (projects_tree.subagents / f"agent-{aid}.meta.json").write_text(json.dumps(META_KEYS))  # no toolUseId
    use = tool_use(sid, "toolu_skill", "")
    use["message"]["content"][0].update(name="Skill", input={"skill": "demo", "args": "fork args"})
    res = tool_result(sid, "toolu_skill", "fork finished")
    res["toolUseResult"] = {"agentId": aid, "status": "forked", "result": "fork finished", "success": True}
    _append(projects_tree.main, [use, res])
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    link_delegations(data)
    assert f"agent-{aid}" not in _unlinked(data)
    d = get_delegation(data, "toolu_skill")
    assert (d["prompt"], d["report"], d["result_kind"]) == ("fork args", "fork finished", "result")


def test_unknown_link_is_not_rechecked_while_nothing_grew(projects_tree, tmp_path):
    sid = projects_tree.sid
    _agent(projects_tree, "q", "toolu_idle", "text only, no handback call")
    _append(projects_tree.main, [tool_use(sid, "toolu_idle", "pi"), _async_result(sid, "toolu_idle", "ack")])
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    link_delegations(data)
    assert _kind_row(data, "toolu_idle")[0] == "unknown"
    again = link_delegations(data)  # nothing grew: the unknown link is skipped, not re-scanned
    assert again.linked == 0
    _append(projects_tree.main, [_notif(sid, "toolu_idle", "completed", "arrived later")])
    archive_tree(projects_tree.root, data)  # parent grew: checked again
    assert link_delegations(data).linked == 1
    assert get_delegation(data, "toolu_idle")["report"] == "arrived later"


def test_meta_rewritten_longer_reaches_archive_as_two_objects(projects_tree, tmp_path):
    """Seen on a real archive: a rewritten meta.json was appended, so the archive held two objects and archive crashed."""
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    meta = next(projects_tree.subagents.glob("agent-*.meta.json"))
    with open(meta, "a", encoding="utf-8") as f:
        f.write(meta.read_text(encoding="utf-8"))  # no newline between them, as on the real archive
    archive_tree(projects_tree.root, data)
    rep = link_delegations(data)
    assert rep.linked + rep.already_done >= 3
