"""Daily injury snapshots and evidence for returning teammate cautions."""
from .research_espn import norm_name
from .strategy_phase1 import top_two_stats


def _out(status):
    return str(status or '').strip().lower() == 'out'


def returning_players(previous, current):
    today={(norm_name(i.get('team','')),norm_name(i.get('player',''))):i for i in current}
    found={}
    for snapshot in previous[:3]:
        for item in snapshot:
            key=(norm_name(item.get('team','')),norm_name(item.get('player','')))
            if all(key) and _out(item.get('status')) and not _out(today.get(key,{}).get('status')):
                found[key]=item.get('player')
    return found


def teammate_returns(player, stat, reports, returning):
    if not player or stat not in ('PTS','REB','AST'):
        return []
    team=norm_name(player.team or ''); own=norm_name(player.name)
    result=[]
    for p in reports:
        key=(norm_name(p.team or ''),norm_name(p.name))
        if key in returning and key[0]==team and key[1]!=own and stat in (top_two_stats(p.game_logs) or []):
            result.append(p.name)
    return sorted(set(result))
