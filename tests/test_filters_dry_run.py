from datetime import timedelta
from types import SimpleNamespace

from parlaybot.filters import run_filters
from parlaybot.research import GameResearch, PlayerReport
from .conftest import NOW, TIP
from .test_slate import _pm, add_balanced_spreads


def test_filters_only_selected_date_and_no_external_actions(cfg, monkeypatch):
    pm = _pm()
    add_balanced_spreads(pm)
    other = dict(pm.events[0], slug='other-day', startTime=(TIP + timedelta(days=1)).isoformat())
    pm.events.append(other)
    logs = [{'PTS': 25, 'REB': 8, 'AST': 6, '3PM': 2, '3PA': 6,
             'MIN': 32, 'margin': 5} for _ in range(15)]
    class Research:
        injuries_ok = True
        identities = {'stephen curry': '1', 'jayson tatum': '2'}
        fetched = {'1', '2'}
        def research(self, label, texts, *, players, n_games):
            reports = [PlayerReport(p, 1, 15, {}, [], [], position='G', team='Home', game_logs=logs)
                       for p in players]
            return GameResearch(ok=True, teams=['Home', 'Away'], players=reports, injuries_ok=True)
    def forbidden(*args, **kwargs):
        raise AssertionError('dry run must not call a picker, Telegram, or trading')
    monkeypatch.setattr('parlaybot.picker.call_llm', forbidden)
    monkeypatch.setattr('parlaybot.telegram.Telegram.send', forbidden)
    day = TIP.astimezone(__import__('zoneinfo').ZoneInfo('America/New_York')).date()
    result = run_filters(cfg, day, pm=pm, research=Research(), now=NOW)
    assert result['games'] == 2 and result['events'] == 2
    assert result['research']['logs_fetched'] == 2
    assert result['research']['logs_failed_or_unmatched'] == 0
    assert len(result['passed']) == 2 and not result['failed']
    assert all(row['measurements']['hits_l15'] == 15 for row in result['passed'])


def test_missing_research_fails_closed(cfg):
    class Research:
        injuries_ok = False
        def research(self, *args, **kwargs):
            return GameResearch(ok=False)
    day = TIP.astimezone(__import__('zoneinfo').ZoneInfo('America/New_York')).date()
    result = run_filters(cfg, day, pm=_pm(), research=Research(), now=NOW)
    assert not result['passed'] and len(result['failed']) == 2
    assert result['counts']['injury']['fail'] == 2
    assert result['counts']['team_known']['fail'] == 2
