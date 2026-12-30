from parlaybot.dashboard_today import gather_today,gather_parlays,render_parlay_card,render_today,render_parlays
from parlaybot.dashboard import CSS
from .test_core import _insert


def test_rejected_proposals_visible_on_home_and_parlays(cfg,db):
    run=db.new_run("2026-11-23","paper")
    db.conn.execute("UPDATE runs SET strategy='A',variant='single' WHERE id=?",(run,))
    pid=_insert(db,cfg,status='PRICER_REJECTED')
    db.conn.execute("UPDATE parlays SET run_id=?,strategy='A',variant='single',status_reason=? WHERE id=?",(run,'bad <edge>\nsecond',pid))
    home=gather_today(db.conn)
    assert any(x['id']==pid for x in home['today_parlays'])
    page=render_today(home,CSS,{})
    assert 'PRICER_REJECTED' in page and 'bad &lt;edge&gt; second' in page
    assert 'data-status-filter="proposed"' in page
    items=gather_parlays(db.conn,status='proposed')
    assert any(x['id']==pid for x in items)
    page=render_parlays(items,status='proposed')
    assert 'Price' in page and 'Pays' in page and 'bad &lt;edge&gt; second' in page
    assert all(label in page for label in ('Proposed','Watchlist','Placed','Settled'))


def test_status_groups():
    from parlaybot.dashboard_today import proposal_bucket
    assert proposal_bucket({'status':'PRICER_REJECTED'})=='proposed'
    assert proposal_bucket({'status':'WATCHLIST'})=='watchlist'
    assert proposal_bucket({'status':'FILLED'})=='placed'
    assert proposal_bucket({'status':'SETTLED'})=='settled'


def test_saved_council_passed_over_gets_displayable_bettable_record(db):
    import json
    from parlaybot.council import stable_id
    from parlaybot.council_passed import materialize_passed
    from parlaybot.markets import Candidate
    candidate=Candidate("market","Player points","Yes",yes_ask=.8,kind="prop",player="Player",stat="PTS",line=10,event_slug="event",side="SIDE_BUY")
    leg_id=stable_id(candidate)
    run=db.new_run("2026-11-23","paper")
    db.conn.execute("UPDATE runs SET strategy='C',variant='council',spec_version=14 WHERE id=?",(run,))
    catalog=[{"game":"Team A vs Team B","tip_time":"2026-11-24T01:00:00+00:00","market_slug":"market","event_slug":"event","side":"SIDE_BUY","title":"Player points","player":"Player","stat":"PTS","line":10,"price":.8,"filter":{"passed":True,"candidate":{"team":"Team A"}}}]
    db.save_run_inputs(run,catalog,{},"",[])
    db.save_agent_output(run,"parlay_builder",1,"hash",json.dumps({"parlays":[{"parlay_id":"P1","legs":[leg_id],"why":"Player form"}]}))
    db.save_agent_output(run,"judge",1,"hash",json.dumps({"picks":[],"passed_on":[{"parlay_id":"P1","why":"Role uncertain"}]}))
    assert materialize_passed(db,run)==1
    assert materialize_passed(db,run)==0
    item=db.conn.execute("SELECT id,status,status_reason FROM parlays WHERE run_id=?",(run,)).fetchone()
    assert item["status"]=="COUNCIL_PASSED" and item["status_reason"]=="Role uncertain"
    page=render_parlays(gather_parlays(db.conn))
    assert "COUNCIL_PASSED" in page and "Role uncertain" in page
    assert "/parlays/"+str(item["id"])+"/bet" in page

def test_rejected_status_remains_visible_after_tracking_result():
    from parlaybot.dashboard_today import render_parlay_card
    page=render_parlay_card({'id':1,'status':'PRICER_REJECTED','outcome':'WON','legs':[]})
    assert 'PRICER_REJECTED' in page and 'WON' in page
