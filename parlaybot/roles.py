"""Conservative star inference from the available current-season scorer evidence."""
import statistics
from .research_espn import norm_name


def star_players(players):
    teams={}
    for p in players:
        team=norm_name(p.team or '')
        logs=getattr(p,'game_logs',[])[:10]
        values=[g.get('PTS') for g in logs]
        if team and len(values)==10 and all(isinstance(v,(int,float)) and not isinstance(v,bool) for v in values):
            teams.setdefault(team,[]).append((statistics.median(values),norm_name(p.name)))
    stars=set()
    for team, entries in teams.items():
        entries.sort(reverse=True)
        cutoff=entries[min(1,len(entries)-1)][0]
        stars.update((team,name) for median,name in entries if median>=cutoff and median>=15)
    return stars
