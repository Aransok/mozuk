"""T19 (F36 to F39): feedback reader, ff-only pull, verdicts, tuning, doctor lines, monthly task XML."""
import builtins
import subprocess
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime
from pathlib import Path

import pytest

from mozuk import cli, doctor
from mozuk.config import FORGE_WEIGHTS, load_config
from mozuk.forge import feedback as F
from mozuk.forge import monthly, tune
from mozuk.forge import report as R
from mozuk.forge.score import score_sessions

from test_forge_report import GOLDEN, LAB, data, env, git, lab  # noqa: F401  (data, env are fixtures)
from test_forge_t7 import _tune_brain

NOTES = "Усещам се по-бавно с Zebracanary проекта"


SOURCE = "source: monthly check-in, human feedback, high weight"


def put(root, name, feeling="easier", notes=NOTES, text=None):
    d = Path(root) / "feedback"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(text if text is not None else f"{SOURCE}\nfeeling: {feeling}\n\n{notes}\n",
                          encoding="utf-8")


def test_reads_exactly_the_cloud_check_in_format(tmp_path):
    put(tmp_path, "2026-11.md", text="source: monthly check-in, human feedback, high weight\n"
                                     "feeling: rougher\n"
                                     "1. Builds took longer.\n"
                                     "feeling: this line is part of an answer\n\n"
                                     "2. Nothing else.\n")
    assert F.read_feedback(tmp_path) == ({"2026-11": {"feeling": "rougher", "notes":
                                          "1. Builds took longer.\nfeeling: this line is part of an answer\n\n"
                                          "2. Nothing else."}}, [])


def test_reader_is_strict_and_keeps_cyrillic_notes(tmp_path):
    put(tmp_path, "2026-11.md")
    put(tmp_path, "2026-10.md", "great")
    put(tmp_path, "2026-09.md", text="just words\n")
    put(tmp_path, "2026-13.md")
    put(tmp_path, "again.md")
    put(tmp_path, "2026-08.md", text=f"{SOURCE}\n\nno feeling line\n")
    put(tmp_path, "2026-07.md", text=f"month: 2026-07\n{SOURCE}\nfeeling: same\n")
    put(tmp_path, "2026-06.md", text="feeling: same\nfeeling: easier\n")
    got, errors = F.read_feedback(tmp_path)
    assert got == {"2026-11": {"feeling": "easier", "notes": NOTES}}
    text = " | ".join(errors)
    assert len(errors) == 7 and "2026-10.md: bad feeling" in text and "2026-09.md: missing header" in text
    assert "2026-13.md: bad file name" in text and "again.md: bad file name" in text
    assert "2026-08.md: bad feeling" in text and "2026-07.md: missing header" in text
    assert "2026-06.md: header allows only one" in text
    assert "Zebracanary" not in text


@pytest.mark.parametrize("feeling,ds,dc,word", [
    ("easier", 0.1, 0.0, "agree"), ("easier", -0.1, 0.0, "disagree"), ("rougher", -0.1, 0.0, "agree"),
    ("rougher", 0.0, 0.1, "agree"), ("easier", 0.0, 0.1, "disagree"), ("same", 0.0, 0.0, "agree"),
    ("same", 0.1, 0.0, "neutral"), ("easier", 0.02, -0.02, "neutral"), ("easier", 0.021, 0.0, "agree"),
    ("easier", 0.1, 0.1, "neutral")])
def test_verdict_table_and_dead_zone(feeling, ds, dc, word):
    assert F.verdict(feeling, F.measured(ds, dc)) == word


def month(feeling, cur=1.0, prev=0.0):
    """A constraint row whose verdict does not depend on the weights: only the stored scores differ by rate."""
    return ("2026-11", feeling, ([(set(), 0, cur)], 0.0), ([(set(), 0, prev)], 0.5))


def test_each_month_counts_as_five_labels(monkeypatch):
    rows = [(str(i), i) for i in range(20)]
    monkeypatch.setattr(tune, "_corr", lambda w, f, r: 0.4)
    months = [month("easier")] * 3  # equal scores under any weight; the lower correction rate says easier
    assert tune.objective(dict(FORGE_WEIGHTS), {}, rows, months) == pytest.approx((20 * 0.4 + 5 * 3) / 35)
    assert tune.objective(dict(FORGE_WEIGHTS), {}, rows) == 0.4


@pytest.mark.parametrize("n,used", [(2, False), (3, True), (12, True)])
def test_weights_use_feedback_only_from_three_months_and_stay_capped(tmp_path, n, used):
    data = _tune_brain(tmp_path / "d", n=20)
    conn = tune._brain(data)
    for i in range(20):  # 13 consecutive months, so 12 have a previous one
        conn.execute("UPDATE session SET started=? WHERE session_id=(SELECT session_id FROM session ORDER BY session_id "
                     "LIMIT 1 OFFSET ?)", (f"{2025 + i % 13 // 12}-{i % 13 % 12 + 1:02d}-05T00:00:00Z", i))
        sid = conn.execute("SELECT session_id FROM session ORDER BY session_id LIMIT 1 OFFSET ?", (i,)).fetchone()[0]
        conn.execute("INSERT INTO request(session_id, text) VALUES(?, 'x')", (sid,))
    conn.commit()
    conn.close()
    score_sessions(data)
    cfg = {"data_dir": data, "lab_repo": tmp_path / "lab"}
    plain = tune.tune(data, cfg)
    months = [f"2025-{m:02d}" for m in range(2, 13)] + ["2026-01"]
    for m in months[:n]:
        put(cfg["lab_repo"], f"{m}.md", "rougher" if int(m[-2:]) % 2 else "easier")
    rec = tune.tune(data, cfg)
    assert rec["feedback"]["months"] == n and rec["feedback"]["used_in_fit"] is used
    if not used:
        assert rec["weights"] == plain["weights"]
    for k, v in rec["weights"].items():
        assert abs(v - FORGE_WEIGHTS[k]) <= abs(FORGE_WEIGHTS[k]) * 0.5 + 1e-9


def test_report_has_the_word_only(data, tmp_path):  # noqa: F811
    put(tmp_path / "lab", "2026-11.md")
    text, why = R.build_report(data, "2026-11", {"data_dir": data, "lab_repo": tmp_path / "lab"})
    assert why == [] and any(ln.startswith("feedback 2026-11: ") and ln.split()[-1] in F.VALUE
                             for ln in text.splitlines())
    assert "Zebracanary" not in text and "easier" not in text


def test_status_lines_show_notes_and_errors(tmp_path):
    put(tmp_path / "lab", "2026-11.md")
    put(tmp_path / "lab", "bad.md", text="x")
    out = "\n".join(F.status_lines(F.status({"data_dir": tmp_path / "data", "lab_repo": tmp_path / "lab"})))
    assert "feedback 2026-11: feeling=easier numbers=neutral" in out and NOTES in out and "bad.md" in out


def test_only_the_screen_path_reads_notes():
    src = Path(F.__file__).parent
    users = {p.name for p in src.parent.rglob("*.py") if "read_feedback" in p.read_text(encoding="utf-8")
             or "feedback.status" in p.read_text(encoding="utf-8")}
    assert users == {"feedback.py", "report.py", "tune.py", "doctor.py", "cli.py"}  # none of them builds a prompt
    assert '"notes"' not in "".join((src / n).read_text(encoding="utf-8") for n in ("report.py", "tune.py"))


def tracked_lab(tmp_path):
    repo, bare = lab(tmp_path)
    git(repo, "branch", "-q", "--set-upstream-to=origin/main", "main")
    return repo, bare


def cloud_writes(tmp_path, bare, name="2026-11.md"):
    other = tmp_path / "cloud"
    git(tmp_path, "clone", "-q", "-b", "main", str(bare), str(other))
    git(other, "config", "user.email", "t@example.com")
    git(other, "config", "user.name", "t")
    put(other, name)
    git(other, "add", "feedback")
    git(other, "commit", "-q", "-m", "feedback")
    git(other, "push", "-q", "origin", "main")


def test_sync_fast_forwards_and_git_pull_is_the_only_writing_call(tmp_path, monkeypatch):
    repo, bare = tracked_lab(tmp_path)
    cloud_writes(tmp_path, bare)
    calls, real = [], subprocess.run

    def spy(args, **kw):
        calls.append(list(args))
        return real(args, **kw)

    monkeypatch.setattr(subprocess, "run", spy)
    assert F.sync({"lab_repo": repo, "lab_remote": LAB}) is None
    assert (repo / "feedback" / "2026-11.md").is_file()
    assert all(c[0] == "git" for c in calls) and {c[3] for c in calls} <= {"remote", "rev-parse", "pull"}
    assert [c[3:] for c in calls if c[3] == "pull"] == [["pull", "--ff-only", "--no-rebase"]]


def test_sync_never_merges_a_diverged_branch_and_doctor_says_so(tmp_path):
    repo, bare = tracked_lab(tmp_path)
    cloud_writes(tmp_path, bare)
    (repo / "local.txt").write_text("x\n")
    git(repo, "add", "local.txt")
    git(repo, "commit", "-q", "-m", "local")
    head = git(repo, "rev-parse", "HEAD")
    assert F.sync({"lab_repo": repo, "lab_remote": LAB}) == F.NOT_FF
    assert git(repo, "rev-parse", "HEAD") == head and not (repo / "feedback").exists()
    c = doctor._check_feedback({"lab_repo": repo, "lab_remote": LAB}, time.time())
    assert c.ok is False and "not a fast-forward" in c.detail


def test_sync_refuses_another_remote(tmp_path):
    repo, _ = lab(tmp_path, "Aransok/mozuk")
    assert "not the configured private lab remote" in F.sync({"lab_repo": repo, "lab_remote": LAB})


def at(*a):
    return datetime(*a).timestamp()


def test_doctor_report_line(tmp_path):
    repo, _ = tracked_lab(tmp_path)
    cfg = {"lab_repo": repo, "lab_remote": LAB}
    assert doctor._check_report(cfg, at(2026, 12, 1, 20, 39)).detail == "no report on the remote for 2026-10"
    assert doctor._check_report(cfg, at(2026, 12, 1, 20, 40)).detail == "no report on the remote for 2026-11"
    p = R.write_report(repo, "2026-11", GOLDEN)
    c = doctor._check_report(cfg, at(2026, 12, 2))
    assert c.ok is False and c.detail == "report not pushed: 2026-11" and c.fix == "mozuk forge report --push --month 2026-11"
    git(repo, "add", "reports")
    git(repo, "commit", "-q", "-m", "r")
    assert doctor._check_report(cfg, at(2026, 12, 2)).fix.endswith("push origin HEAD")
    git(repo, "reset", "-q", "HEAD~1")
    R.push_report(repo, p, "2026-11", LAB)
    assert doctor._check_report(cfg, at(2026, 12, 2)).ok is True
    assert doctor._check_report({"lab_repo": tmp_path / "nowhere"}, at(2026, 12, 2)).ok is None


def test_monthly_job_pulls_reports_pushes_and_reads_no_input(env, tmp_path, capsys, monkeypatch):  # noqa: F811
    repo, bare = tracked_lab(tmp_path)
    cloud_writes(tmp_path, bare, "2026-10.md")
    monkeypatch.setattr(cli, "load_config", lambda: {**load_config(), "lab_repo": str(repo), "lab_remote": LAB})
    monkeypatch.setattr(builtins, "input", lambda *a: pytest.fail("the monthly job must not ask"))
    assert cli.main(["forge", "report", "--push", "--month", "2026-11"]) == 0
    assert "feedback 2026-10: " in git(bare, "show", "main:reports/monthly/2026-11.md")


def test_task_xml_and_command_register_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("nothing may run"))
    out = []
    assert monthly.run_task({"data_dir": tmp_path, "lab_repo": tmp_path / "a & b"}, out.append) == 0
    xml = (tmp_path / "forge" / "mozuk-monthly.xml").read_text(encoding="utf-16")
    assert xml == out[0] and any(ln.startswith("schtasks /Create /TN mozuk-monthly /XML ") for ln in out)
    ns = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"
    root = ET.fromstring(monthly.task_xml(tmp_path / "a & b", "py.exe", date(2026, 12, 4))
                         .split("\n", 1)[1])
    assert root.find(f".//{ns}StartBoundary").text == "2027-01-01T09:00:00"
    assert root.find(f".//{ns}DaysOfMonth/{ns}Day").text == "1" and len(root.find(f".//{ns}Months")) == 12
    assert root.find(f".//{ns}StartWhenAvailable").text == "true"
    assert root.find(f".//{ns}Arguments").text == "-m mozuk forge report"
    assert root.find(f".//{ns}WorkingDirectory").text.endswith("a & b")
