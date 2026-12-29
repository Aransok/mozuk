"""specs/live-recall-speed.md R5: a damaged keyword index cannot come from two writers, is found, survives search and is
rebuilt without touching the messages."""
import sqlite3

from mozuk import doctor
from mozuk import history_index as hi
from mozuk.capture import store

INSERT = ("INSERT INTO chunk(id,source,doc_id,project,ts,role,lang,archive_path,line,part,text,hash) "
          "VALUES(?,'claude-ai','chat','my title','2026-12-21','user','en','a',1,0,?,?)")


def add(conn, cid, text):
    cur = conn.execute(INSERT, (cid, text, text))
    conn.execute("INSERT INTO chunk_fts(rowid,text,project) VALUES(?,?,'my title')", (cur.lastrowid, text))


def rank(conn, word):
    return conn.execute("SELECT bm25(chunk_fts) FROM chunk_fts WHERE chunk_fts MATCH ?", (word,)).fetchall()


def damage(data_dir):
    """What a writer that read a row too early leaves: a 'delete' with older, shorter text."""
    conn = hi.open_db(data_dir)
    with conn:
        add(conn, "m1", "alpha beta gamma delta")
        add(conn, "m2", "other words here")
        rowid = conn.execute("SELECT rowid FROM chunk WHERE id='m1'").fetchone()[0]
        conn.execute("INSERT INTO chunk_fts(chunk_fts,rowid,text,project) VALUES('delete',?,'alpha beta','my title')",
                     (rowid,))
        conn.execute("DELETE FROM chunk WHERE id='m1'")
    return conn


def test_second_writer_waits_for_the_first(tmp_path):
    a, b = hi.open_db(tmp_path), hi.open_db(tmp_path)
    b.execute("PRAGMA busy_timeout=100")
    with a:
        add(a, "m1", "alpha beta")
    blocked = []

    class Reader:  # A's connection; B tries to replace the row right after A has read it
        def execute(self, sql, args=()):
            cur = a.execute(sql, args)
            if not sql.startswith("SELECT rowid, text, project") or blocked:
                return cur
            row = cur.fetchone()
            try:
                with b:
                    store._drop_rows(b, ["m1"])
                    add(b, "m1", "alpha beta gamma delta")
                blocked.append(False)
            except sqlite3.OperationalError:
                blocked.append(True)
            return type("Cur", (), {"fetchone": lambda self: row})()

    with a:
        store._drop_rows(Reader(), ["m1"])
    assert blocked == [True]
    assert hi.fts_ghosts(a) == 0
    a.close(), b.close()


def test_damage_is_found_survived_and_rebuilt(tmp_path):
    conn = damage(tmp_path)
    assert hi.fts_ghosts(conn) == 1
    try:
        rank(conn, "gamma")
        raise AssertionError("the damaged index should not rank")
    except sqlite3.DatabaseError:
        pass
    assert hi._keyword_ids(conn, "gamma", {"m2"}) == []
    conn.close()
    cfg = {"data_dir": tmp_path}
    check = doctor._check_keyword_index(cfg, 0)
    assert check.ok is False and check.fix == "mozuk doctor --rebuild-search"
    assert doctor.rebuild_search(cfg, ask=lambda q: "n") == 1
    assert doctor._check_keyword_index(cfg, 0).ok is False
    assert doctor.rebuild_search(cfg, ask=lambda q: "y") == 0
    assert doctor._check_keyword_index(cfg, 0).ok is True
    conn = hi.open_db(tmp_path)
    assert [r[0] for r in conn.execute("SELECT id FROM chunk")] == ["m2"]
    assert rank(conn, "gamma") == [] and len(rank(conn, "words")) == 1
    conn.close()
