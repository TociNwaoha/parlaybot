"""History pages read each run's large saved inputs once, a page at a time, and say when a sample is small."""
import gzip
import urllib.request
from datetime import datetime, timezone

from parlaybot import dashboard_legs
from parlaybot.dashboard import CSS
from parlaybot.dashboard_today import FEW, gather_parlays, gather_today, render_parlay_card, render_parlays, render_today
from .test_dashboard import _get, server  # noqa: F401

NOW = datetime(2026, 12, 1, 20, tzinfo=timezone.utc)
LOGIN = ('admin', 'correct-horse-battery')


def fill(db, parlays):
    run = db.new_run('2026-12-01', 'paper')
    db.save_run_inputs(run, [], {'players': [{'name': 'Sample Player', 'team': 'Lakers'}]}, '', [])
    for _ in range(parlays):
        parlay = db.conn.execute("INSERT INTO parlays(run_id,created_at,updated_at,mode,status) "
                                 "VALUES(?,'2026-11-20T18:00:00+00:00','x','paper','PRICER_REJECTED')", (run,)).lastrowid
        for index in range(3):
            db.conn.execute("INSERT INTO legs(parlay_id,idx,market_slug,side,title) VALUES(?,?,?,'SIDE_BUY','PROP Sample Player 10+ PTS')",
                            (parlay, index, f'm{index}'))


def test_a_runs_research_is_searched_once_for_all_its_legs(db, monkeypatch):
    fill(db, 10)
    calls, real = [], dashboard_legs._teams_in_research
    monkeypatch.setattr(dashboard_legs, '_teams_in_research', lambda value: calls.append(1) or real(value))
    picks = gather_parlays(db.conn, now=NOW)
    assert len(calls) == 1 and {leg['team'] for p in picks for leg in p['legs']} == {'Lakers'}


def test_newest_graded_record_wins(db):
    for actual in (3, 9):
        db.conn.execute("INSERT INTO evaluated_legs(observed_at,market_slug,side,tip_time,actual) VALUES('x','m','SIDE_BUY','x',?)", (actual,))
    sources = dashboard_legs.LegSources(db.conn)
    assert sources.graded('m', 'SIDE_BUY')['actual'] == 9 and sources.graded('m', 'SIDE_SELL') is None


def test_pages_cover_every_parlay_once_and_keep_the_filter(db):
    fill(db, 95)
    seen = []
    for page in (1, 2, 3):
        picks, total = gather_parlays(db.conn, status='proposed', now=NOW, limit=40, page=page)
        seen += [p['id'] for p in picks]
        html = render_parlays(picks, status='proposed', total=total, page=page)
        assert ('>Older</a>' in html) == (page < 3) and ('>Newer</a>' in html) == (page > 1)
        assert 'status=proposed&amp;page=' in html
    assert total == 95 and len(seen) == len(set(seen)) == 95
    assert gather_parlays(db.conn, limit=40, page=9)[0] == []


def test_route_survives_odd_page_numbers_and_compresses(server):  # noqa: F811
    for page in ('0', '-1', 'x', '999999999', '²'):
        assert _get(server + '/parlays?page=' + urllib.request.quote(page), *LOGIN).status == 200
    request = _get(server + '/', *LOGIN)
    assert request.headers['Content-Encoding'] is None
    import base64
    auth = 'Basic ' + base64.b64encode(':'.join(LOGIN).encode()).decode()
    reply = urllib.request.urlopen(urllib.request.Request(server + '/', headers={'Authorization': auth, 'Accept-Encoding': 'gzip'}), timeout=5)
    body = reply.read()
    assert reply.headers['Content-Encoding'] == 'gzip' and int(reply.headers['Content-Length']) == len(body)
    assert b'Parlaybot' in gzip.decompress(body)


def test_small_samples_show_counts_not_percentages(db):
    data = gather_today(db.conn)
    data.update(premium_settled=6, premium_hits=6)
    page = render_today(data, CSS, {})
    assert '6 of 6' in page and 'Too few settled legs to judge' in page and '100%<' not in page
    data.update(premium_settled=FEW, premium_hits=21)
    assert '70%' in render_today(data, CSS, {})


def test_finished_parlays_offer_no_bet_button():
    card = lambda **row: render_parlay_card({'id': 5, 'mode': 'paper', 'legs': [], **row})
    assert '/bet' in card(status='PENDING') and '/bet' not in card(status='SETTLED', outcome='LOST')
    assert '/bet' not in card(status='EXPIRED', status_reason='game started')
    for row in ({'status': 'PENDING'}, {'status': 'SETTLED', 'outcome': 'WON'}, {'status': 'EXPIRED', 'status_reason': 'game started'}):
        html = card(**row)
        assert html.count('<div') == html.count('</div>')
        assert ('Approvals happen in Telegram' in html) == (row['status'] == 'PENDING')
