from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
import pytest
from parlaybot.manual_betting import ManualBets,ManualError
from parlaybot.game_start import GameStartChecker

class Offline(GameStartChecker):
    def events(self,*a,**k):return None

class PM:
    def __init__(self,event):self.event=event;self.calls=0
    def event_by_slug(self,slug):
        self.calls+=1
        if self.event is None:raise RuntimeError("offline")
        return {"event":self.event}

def data():
    tip=(datetime.now(timezone.utc)+timedelta(hours=3)).isoformat()
    return ({"game_label":"Team A vs Team B","tip_time":tip},
            [{"event_slug":"nba-a-b-test","filter_snapshot":None}],
            {"slug":"nba-a-b-test","startTime":tip,"live":False,"closed":False,"active":True})

def test_polymarket_live_blocks():
    p,legs,event=data();event["live"]=True
    obj=ManualBets(SimpleNamespace(),PM(event),checker=Offline())
    with pytest.raises(ManualError,match="started"):obj._not_started(p,legs)

def test_fresh_polymarket_allows_espn_403():
    p,legs,event=data();pm=PM(event)
    obj=ManualBets(SimpleNamespace(),pm,checker=Offline())
    obj._not_started(p,legs);obj._not_started(p,legs)
    assert pm.calls==1

def test_both_sources_down_blocks():
    p,legs,event=data();obj=ManualBets(SimpleNamespace(),PM(None),checker=Offline())
    with pytest.raises(ManualError,match="Can't confirm game status"):obj._not_started(p,legs)

@pytest.mark.parametrize("change",[{"closed":True},{"active":False},{"status":"EVENT_STATUS_LIVE"},{"status":"EVENT_STATUS_CLOSED"},{"startTime":"2000-01-01T00:00:00Z"}])
def test_closed_inactive_or_started_block(change):
    p,legs,event=data();event.update(change)
    with pytest.raises(ManualError,match="started"):ManualBets(SimpleNamespace(),PM(event),checker=Offline())._not_started(p,legs)
