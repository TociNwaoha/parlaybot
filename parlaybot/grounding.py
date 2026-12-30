"""Validate player references in model output against supplied ESPN rosters."""
import re
from functools import lru_cache
from nba_api.stats.static import players as nba_players
from .research_espn import norm_name


@lru_cache(maxsize=1)
def known_players():
    return [p['full_name'] for p in nba_players.get_players() if p.get('full_name')]


def validate_grounding(value, roster_names, team_names=()):
    allowed={norm_name(x) for x in roster_names if x}
    if not allowed:
        raise ValueError('roster grounding unavailable')
    surnames={n.split()[-1] for n in allowed if n.split()}
    full={norm_name(x):x for x in known_players() if norm_name(x)}
    blocked=[(n,original) for n,original in full.items() if n not in allowed and len(n.split())>=2]
    direct={'player','primary_handler','main_rebounder'}
    lists={'out','returning','top_scorers'}
    def check_text(text):
        norm=' '+norm_name(text)+' '
        for name,original in blocked:
            if ' '+name+' ' in norm:
                raise ValueError('roster grounding rejected player '+original)
        # Unrecognized two-word proper names are rejected unless they are a team
        # or a supplied roster name. Common sentence starters are not names.
        safe_words={'the','a','an','no','yes','this','that','both','each','recent','last','first','high','low','medium','strong','weak','game','team','player','role','market','injury','minutes','points','rebounds','assists','strategy','today','tonight','expected','none','out','questionable'}
        team_norms=[norm_name(t) for t in team_names]
        for match in re.finditer(r"\b([A-Z][a-z]+(?:['-][A-Z]?[a-z]+)?\s+[A-Z][a-z]+(?:['-][A-Z]?[a-z]+)?)\b",text):
            phrase=norm_name(match.group(1)); words=phrase.split()
            if not words or words[0] in safe_words or words[-1] in safe_words:
                continue
            if any(phrase in name or name in phrase for name in allowed) or any(phrase in team or team in phrase for team in team_norms):
                continue
            raise ValueError('roster grounding rejected unknown name '+match.group(1))
        # Named surnames are checked only when they cannot refer to a roster player.
        for match in re.finditer(r'\b([A-Z][a-z]{3,})(?:\s+(?:Jr|Sr)\.?)?\b',text):
            token=norm_name(match.group(1))
            matches=[n for n,_ in blocked if n.split()[-1]==token]
            if matches and token not in surnames and token not in safe_words and token not in {word for t in team_names for word in norm_name(t).split()}:
                raise ValueError('roster grounding rejected unlisted surname '+match.group(1))
    def walk(obj,key=None):
        if isinstance(obj,dict):
            for k,v in obj.items():
                if k in direct and isinstance(v,str) and norm_name(v) not in allowed and v.strip().lower() not in ('none','n/a','unknown'):
                    raise ValueError('roster grounding rejected player '+v)
                if k in lists and isinstance(v,list):
                    for name in v:
                        if isinstance(name,str) and norm_name(name) not in allowed:
                            raise ValueError('roster grounding rejected player '+name)
                walk(v,k)
        elif isinstance(obj,list):
            for x in obj: walk(x,key)
        elif isinstance(obj,str):
            check_text(obj)
    walk(value)
