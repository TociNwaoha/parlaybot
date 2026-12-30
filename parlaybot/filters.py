"""Date-specific market and research filter diagnostics.

Saves injury snapshots and observed legs; no picker, messaging or trading operations.
"""
from collections import Counter
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from .markets import _parse_time, attach_prices, build_slate, fetch_event_detail, fetch_nba_events
from .pm_client import PolymarketUS
from .research import GameResearch
from .research_espn import EspnResearch, norm_name
from .strategy_phase1 import color_report, evaluate_leg, strategies
from .roles import star_players
from .injuries import returning_players, teammate_returns

ET = ZoneInfo('America/New_York')


class ObservedESPN(EspnResearch):
    """Record health without changing research's interpretation of its data."""
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.identities = {}
        self.fetched = set()
        self.failures = set()
        self.blocked = False
        self.error_types = Counter()

    def _get(self, url):
        if self.blocked:
            raise RuntimeError('ESPN requests stopped after HTTP 403')
        try:
            return super()._get(url)
        except RuntimeError as exc:
            if 'HTTP 403' in str(exc):
                self.blocked = True
                self.error_types['HTTP 403'] += 1
            else:
                self.error_types['request failure'] += 1
            raise

    def roster(self, team):
        roster = super().roster(team)
        self.identities.update(roster)
        return roster

    def gamelog(self, athlete_id):
        try:
            logs = super().gamelog(athlete_id)
        except (RuntimeError, ValueError):
            self.failures.add(str(athlete_id))
            raise
        self.fetched.add(str(athlete_id))
        return logs


def run_filters(cfg, day, *, pm=None, research=None, now=None):
    if isinstance(day, str):
        day = date.fromisoformat(day)
    now = now or datetime.now(timezone.utc)
    if cfg.research_source != 'espn' and research is None:
        raise ValueError('date-specific diagnostics currently support ESPN research only')
    pm = pm or PolymarketUS('', '', cfg.pm_api_base, cfg.pm_gateway_base)
    research = research or ObservedESPN(timeout=cfg.nba_timeout)
    returns = {}
    history_count = 0
    if isinstance(research, ObservedESPN):
        from .db import DB
        db = DB(cfg.db_path)
        today = now.astimezone(ET).date().isoformat()
        history = db.previous_injury_snapshots(today)
        history_count = len(history)
        current = research.injuries()
        if research.injuries_ok:
            db.save_injury_snapshot(today, current)
            returns = returning_players(history, current)
        db.conn.close()
    events = fetch_nba_events(pm, cfg.pm_nba_league_slug)
    todays = [e for e in events if (t := _parse_time(e.get('startTime'))) and t.astimezone(ET).date() == day]
    midnight = datetime.combine(day, time.min, ET).astimezone(timezone.utc)
    games = build_slate(todays, midnight, 0, detail=lambda s: fetch_event_detail(pm, s), allow_noncombo=True)
    before_prices = sum(len(g.candidates) for g in games)
    attach_prices(pm, games, per_game_cap=max((len(g.candidates) for g in games), default=0))
    strategy = strategies(cfg.live_trading)[0]
    counts = {}
    passed, failed = [], []
    requested = set()
    usable = set()
    game_errors = []
    for game in games:
        requested.update(norm_name(p) for p in game.players)
        try:
            r = research.research(game.label, [f'{c.title} {c.outcome}' for c in game.candidates],
                                  players=list(dict.fromkeys(game.players + list(returns.values()))), n_games=max(15, cfg.player_log_games))
        except (RuntimeError, ValueError, KeyError) as exc:
            game_errors.append({'game': game.label, 'error': type(exc).__name__})
            r = GameResearch(ok=False, teams=[])
        by_player = {norm_name(p.name): p for p in r.players}
        usable.update(norm_name(p.name) for p in r.players if p.game_logs)
        injured = {norm_name(i.get('player', '')): i.get('status', '') for i in r.injuries}
        stars = (star_players(r.players) if r.scoring_leaders is None else {(norm_name(team),norm_name(name)) for team,name in r.scoring_leaders})
        for c in game.candidates:
            if c.kind != 'prop':
                continue
            player = by_player.get(norm_name(c.player or ''))
            report = evaluate_leg(c, getattr(player, 'game_logs', []) if player else [],
                                  getattr(player, 'position', None) if player else None,
                                  injured.get(norm_name(c.player or '')), game.tip_time, now,
                                  strategy, injury_report_ok=r.ok and r.injuries_ok, team=getattr(player, 'team', None),
                                  spread_favorite=game.spread_favorite, spread_margin=game.spread_margin,
                                  spread_required=True, is_star=(norm_name(getattr(player,'team',None) or ''),norm_name(c.player or '')) in stars,
                                  returning_teammates=teammate_returns(player,c.stat,r.players,returns))
            if c.stat not in ('PTS', 'REB', 'AST', 'PRA'):
                report['checks']['strategy_kind'] = False
            if not getattr(player, 'team', None):
                report['checks']['team_known'] = False
            else:
                report['checks']['team_known'] = True
            report.update(color_report(report['checks'], report['measurements']))
            for key, ok in report['checks'].items():
                counts.setdefault(key, {'pass': 0, 'fail': 0})['pass' if ok else 'fail'] += 1
            row = {'game': game.label, 'player': c.player, 'team': getattr(player, 'team', None),
                   'position': getattr(player, 'position', None), 'stat': c.stat, 'line': c.line,
                   'price': c.cost, 'outcome': c.outcome, 'event_slug':c.event_slug, 'market_slug':c.slug, 'side':c.side, 'combo_enabled': c.combo_enabled,
                   'tip': game.tip_time.isoformat(), 'athlete_id':getattr(player,'player_id',None), 'line_inclusive':c.line_inclusive, 'measurements': report['measurements'],
                   'checks': report['checks'], 'reasons': report['reasons'], 'color': report['color'], 'color_reason': report['color_reason'],
                   'game_logs': len(getattr(player, 'game_logs', []) if player else []),
                   'research_ok': r.ok, 'injuries_ok': r.injuries_ok}
            (passed if report['passed'] else failed).append(row)
    identities = getattr(research, 'identities', {})
    fetched_ids = getattr(research, 'fetched', set())
    fetched = {name for name in requested if identities.get(name) in fetched_ids}
    missing = requested - fetched
    return {'date_et': day.isoformat(), 'events': len(todays), 'games': len(games),
            'candidates_before_prices': before_prices,
            'candidates_priced': sum(len(g.candidates) for g in games),
            'prop_legs': len(passed) + len(failed), 'strategy': 'A', 'counts': counts,
            'passed': passed, 'failed': failed, 'color_counts': dict(Counter(r['color'] for r in passed + failed)),
            'research': {'source': cfg.research_source, 'players_requested': len(requested),
                         'logs_fetched': len(fetched), 'logs_failed_or_unmatched': len(missing),
                         'unmatched_roster': len({n for n in missing if n not in identities}),
                         'fetch_failed_or_not_attempted': len({n for n in missing if n in identities}),
                         'with_usable_current_season_logs': len(usable),
                         'injury_report_ok': bool(getattr(research, 'injuries_ok', False)), 'prior_injury_snapshots':history_count, 'returning_players':len(returns),
                         'espn_http_403': bool(getattr(research, 'blocked', False)),
                         'errors': dict(getattr(research, 'error_types', {})), 'game_errors': game_errors}}
