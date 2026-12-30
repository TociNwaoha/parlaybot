import json
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from parlaybot.dashboard import gather, render
from parlaybot.db import DB
from parlaybot.slate_report import schedule_report, write_scheduled_report


def test_each_slate_gets_its_own_timer_report_and_escaped_dashboard(tmp_path, monkeypatch, cfg):
    calls = []
    monkeypatch.setattr('parlaybot.slate_report.subprocess.run', lambda cmd, **kwargs: calls.append(cmd))
    data = tmp_path / 'data'
    data.mkdir()
    db = DB(data / 'parlaybot.db')
    run = db.new_run('2026-11-20', 'paper')
    details = {'color': 'PURPLE', 'candidate': {'game':'Game', 'player':'<script>alert(1)</script>', 'stat':'PTS', 'line':10, 'price':.8}, 'measurements': {'hits_l10':9,'hits_l15':13,'cv':.2,'top_two':['PTS','AST']}}
    db.conn.execute('INSERT INTO strategy_leg_filters(run_id,strategy,event_slug,market_slug,side,passed,details) VALUES(?,?,?,?,?,?,?)', (run,'A','event','market','SIDE_BUY',1,json.dumps(details)))
    pid = db.insert_parlay(run, {'status':'WATCHLIST','mode':'paper','strategy':'A'}, [{'market_slug':'market','side':'SIDE_BUY','title':'Player points'}])
    db.save_llm_error(run,'stats_scout',1,{'error_type':'HTTPError','message':'rate limited','http_status':429,'body':'try later'})
    db.save_agent_output(run,'skeptic',1,'hash','{}','roster grounding rejected player Example')
    config = SimpleNamespace(base_dir=tmp_path)
    summary = {'strategies':{'A':{'run_id':run,'mode':'paper','picks':[],'watchlist':[{'id':pid}]}}}
    key1 = schedule_report(config, summary)
    key2 = schedule_report(config, summary)
    assert key1 != key2
    assert calls == [['systemctl','enable','--now',f'parlaybot-report@{key1}.timer'], ['systemctl','enable','--now',f'parlaybot-report@{key2}.timer']]
    now = datetime(2026,11,20,15,20,tzinfo=ZoneInfo('America/New_York'))
    path = write_scheduled_report(tmp_path,key1,now)
    text = path.read_text()
    assert path.parent == data / 'reports' and path.name.startswith('2026-11-20-1520')
    for expected in ('Purple: **1**', 'Green: **0**', 'Yellow: **0**', '<script>alert(1)</script>', 'WATCHLIST', 'Player points', 'roster grounding rejected', 'rate limited', '429'):
        assert expected in text
    from parlaybot.slate_report import render_report
    failed = render_report(db.conn, {'failure':'RuntimeError','strategies':{}}, now)
    assert 'Leg counts unavailable' in failed and 'did not save run identifiers' in failed
    from dataclasses import replace
    dashboard_cfg = replace(cfg,base_dir=tmp_path)
    page = render(gather(dashboard_cfg,db.conn))
    assert 'Latest slate report' in page and '&lt;script&gt;alert(1)&lt;/script&gt;' in page
    assert '<script>alert(1)</script>' not in page
