"""An archive file longer than the index knows: kept aside byte for byte, and the next run ends with a correct file."""
import os
import shutil
import signal
import time

import pytest
import zstandard

from mozuk.archive import archive_tree, damaged
from mozuk.index_db import open_index
from conftest import append_lines
from test_archive import twin, unz
from test_archive_damaged import assert_whole, run_child


def _sql(data, query, *args):
    conn = open_index(data)
    try:
        with conn:
            return conn.execute(query, args).fetchall()
    finally:
        conn.close()


def no_row(data, tree):
    _sql(data, "DELETE FROM file WHERE src_path=?", str(tree.main))


def older_row(data, tree):
    """The index is restored from a copy made before the last run."""
    index = data / "archive" / "index.sqlite"
    shutil.copy2(index, data / "old-index")
    append_lines(tree.main, 30)
    archive_tree(tree.root, data)
    shutil.copy2(data / "old-index", index)


def older_row_other_bytes(data, tree):
    """The file was rewritten after the index copy: cutting it to the old size would split a piece."""
    t = twin(data, tree, tree.main)
    t.write_bytes(zstandard.ZstdCompressor(level=1).compress(unz(t) * 4))
    assert t.stat().st_size != _sql(data, "SELECT archive_bytes FROM file WHERE src_path=?", str(tree.main))[0][0]


def killed(data, tree):
    """A run dies after the file write and before the index update."""
    t = twin(data, tree, tree.main)
    size = t.stat().st_size
    append_lines(tree.main, 30)
    proc = run_child(tree, data, MOZUK_SLEEP_AT="after_write:60")
    pid = int(proc.stdout.readline())
    until = time.time() + 60
    while t.stat().st_size == size:
        assert time.time() < until and proc.poll() is None
        time.sleep(0.05)
    os.kill(pid, signal.SIGTERM)
    proc.wait(timeout=60)


@pytest.mark.parametrize("break_it", [no_row, older_row, older_row_other_bytes, killed])
def test_old_file_is_kept_and_the_next_run_is_correct(projects_tree, tmp_path, break_it):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    break_it(data, projects_tree)
    t = twin(data, projects_tree, projects_tree.main) if break_it is not no_row else None
    if t is None:
        [t] = [p for p in (data / "archive").rglob(f"{projects_tree.main.stem}.jsonl.zst")]
    before = t.read_bytes()

    archive_tree(projects_tree.root, data)

    assert before in [p.read_bytes() for p in damaged(data)]
    assert_whole(data, projects_tree)
    append_lines(projects_tree.main, 5)
    archive_tree(projects_tree.root, data)
    assert_whole(data, projects_tree)


@pytest.mark.parametrize("break_it", [older_row, older_row_other_bytes, killed])
def test_original_gone_the_file_is_not_touched(projects_tree, tmp_path, break_it):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    break_it(data, projects_tree)
    t = twin(data, projects_tree, projects_tree.main)
    before = t.read_bytes()
    projects_tree.main.unlink()

    archive_tree(projects_tree.root, data)

    assert t.read_bytes() == before
    assert any(p.name.endswith(".no-original") for p in damaged(data))


def test_no_row_and_no_original_the_file_is_not_touched(projects_tree, tmp_path):
    data = tmp_path / "data"
    archive_tree(projects_tree.root, data)
    t = twin(data, projects_tree, projects_tree.main)
    before = t.read_bytes()
    no_row(data, projects_tree)
    projects_tree.main.unlink()

    archive_tree(projects_tree.root, data)

    assert t.read_bytes() == before
