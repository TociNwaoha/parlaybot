import json
import sqlite3

import pytest

from parlaybot.bot import handle
from parlaybot.dashboard import render, gather, render_run, render_runs
from parlaybot.db import DB
from parlaybot.links import event_url
from parlaybot.slate import run_slate
from parlaybot.telegram import Telegram, card

from .conftest import NOW
from .test_slate import FakeTG, _pm, _research_ok
from .test_dashboard import server


def _message(text, uid=42):
    return {"message": {"text": text, "from": {"id": uid}, "chat": {"id": 100}}}


def test_authorized_rules_and_escaping(cfg, db):
    tg = Telegram("token", "100", frozenset({42}))
    sent = []
    tg.send = lambda text, **kw: sent.append(text)
    handle(_message("/rule Don't pick <script>@home"), cfg, db, tg, None)
    assert db.active_rules()[0]["text"] == "Don't pick <script>@home"
    handle(_message("/rules"), cfg, db, tg, None)
    assert "&lt;script&gt;" in sent[-1] and "<script>" not in sent[-1]
    handle(_message("/unrule 1", uid=99), cfg, db, tg, None)
    assert len(db.active_rules()) == 1
    handle(_message("/unrule 1"), cfg, db, tg, None)
    assert not db.active_rules()
    handle(_message("/help"), cfg, db, tg, None)
    assert "/rule" in sent[-1] and "/unrule" in sent[-1]


def test_run_stores_inputs_rules_verdicts_and_escapes(cfg, db):
    db.add_rule("Avoid <b>unsafe</b>")
    observed = {}
    def llm(key, model, prompt):
        observed["prompt"] = prompt
        return json.dumps({"parlays": [{"legs": [{"id": "g0m0", "p": 0.85, "why": "<script>bad</script>"},
                                                   {"id": "g0m2", "p": 0.75, "why": "reason"}],
                                          "p_joint": 0.66, "rationale": "<b>untrusted</b>"},
                                         {"legs": [{"id": "invalid", "p": 0.8}, {"id": "g0m2", "p": 0.7}],
                                          "p_joint": 0.6}]})
    run_slate(cfg, db, _pm(), FakeTG(), now=NOW, llm=llm, research=_research_ok)
    assert "TRADER'S RULES - follow these exactly" in observed["prompt"]
    assert "Avoid <b>unsafe</b>" in observed["prompt"]
    saved = db.conn.execute("SELECT * FROM run_inputs").fetchone()
    assert len(json.loads(saved["catalog"])) >= 4
    assert "TEAM FORM" in saved["research"] and "parlays" in saved["picker_raw"]
    assert json.loads(saved["rules"])[0]["text"] == "Avoid <b>unsafe</b>"
    verdicts = db.conn.execute("SELECT * FROM run_verdicts ORDER BY proposal_index").fetchall()
    assert len(verdicts) == 2 and verdicts[1]["stage"] == "validation" and not verdicts[1]["passed"]
    page = render_run(db.conn, saved["run_id"])
    assert "&lt;script&gt;bad&lt;/script&gt;" in page and "<script>bad" not in page
    assert "Verdict PASS" in page and "Verdict FAIL" in page and "unknown candidate" in page
    assert "2 proposals" in render_runs(db.conn)
    assert "&lt;b&gt;unsafe&lt;/b&gt;" in render(gather(cfg, db.conn))


def test_failed_llm_still_saves_inputs(cfg, db):
    def failed(*args):
        raise RuntimeError("unavailable")
    summary = run_slate(cfg, db, _pm(), None, now=NOW, llm=failed, research=_research_ok)
    saved = db.conn.execute("SELECT * FROM run_inputs").fetchone()
    assert saved and saved["picker_raw"] == "" and saved["catalog"]
    assert "picker failed" in summary["notes"][0]


def test_skipped_run_is_recorded(cfg, db):
    from .conftest import FakePM
    run_slate(cfg, db, FakePM(), None, now=NOW)
    row = db.conn.execute("SELECT r.notes, i.catalog, i.picker_raw FROM runs r JOIN run_inputs i ON i.run_id=r.id").fetchone()
    assert "0 games" in row["notes"] and json.loads(row["catalog"]) == [] and row["picker_raw"] == ""


def test_migration_existing_database(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE legs (id INTEGER PRIMARY KEY, parlay_id INTEGER, idx INTEGER, market_slug TEXT, side TEXT, title TEXT, model_p REAL, market_price REAL, settlement REAL)")
    conn.close()
    db = DB(path)
    assert "event_slug" in {r[1] for r in db.conn.execute("PRAGMA table_info(legs)")}
    assert not db.active_rules()


def test_links_and_paper_card(cfg, db):
    from .test_core import _insert
    assert event_url("nba-ind-phi-2026-11-15") == "https://polymarket.us/sports/nba/nba-ind-phi-2026-11-15"
    assert event_url('nba-foo\" onclick=\"evil') is None
    pid = _insert(db, cfg)
    db.conn.execute("UPDATE legs SET event_slug=? WHERE parlay_id=?", ("nba-ind-phi-2026-11-15", pid))
    text = card(db.get(pid), db.legs(pid), mode="paper")
    assert "PAPER - approving does not place a bet on Polymarket." in text
    assert "https://polymarket.us/sports/nba/nba-ind-phi-2026-11-15" in text
    assert "PAPER - approving" not in card(db.get(pid), db.legs(pid), mode="live")
    old_run = db.get(pid)["run_id"]
    assert "Warriors" in render_run(db.conn, old_run)


def test_new_routes_require_auth(server):
    from .test_dashboard import _get
    import urllib.error
    for path in ("/runs", "/run/1"):
        with pytest.raises(urllib.error.HTTPError) as exc:
            _get(server + path)
        assert exc.value.code == 401

