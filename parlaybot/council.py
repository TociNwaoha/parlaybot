"""Paper-only v1.3 council; no messaging, trading or execution methods."""
from __future__ import annotations
import hashlib
import json
import math
import re
from pathlib import Path
from .llm_errors import call_with_retry, output_cap, thinking_mode
from .llm_budget import BudgetStopped
from .grounding import validate_grounding
from .research_espn import norm_name
from datetime import datetime
from zoneinfo import ZoneInfo

AGENTS = ('stats_scout','lineup_scout','matchup_scout','offense_scout','parlay_builder','skeptic','judge')


class CouncilError(ValueError):
    pass


def stable_id(candidate):
    data='\0'.join((candidate.event_slug or '',candidate.slug,candidate.side))
    return 'L' + hashlib.sha256(data.encode()).hexdigest()[:16]


def moneyline_is_weakest(parlay, board, grades):
    """Require the twin when the builder or the scout consensus ranks an ML lowest."""
    ids=parlay.get('legs') or []
    moneylines=[lid for lid in ids if board[lid][1].kind=='moneyline']
    if not moneylines:
        return False
    if (parlay.get('weakest_leg') or {}).get('leg_id') in moneylines:
        return True
    means={lid:sum(grades[name][lid]['p'] for name in grades)/len(grades) for lid in ids}
    return min(means[lid] for lid in moneylines)<=min(means.values())


def stable_game_id(game):
    return 'G'+hashlib.sha256((game.game_key or game.label).encode()).hexdigest()[:12]


def load_agents(base):
    directory = Path(base) / 'agents'
    files = {}
    for name in ('PLAYBOOK',)+AGENTS:
        content=(directory/(name+'.md')).read_bytes()
        if not content.strip():
            raise CouncilError(name+' is empty')
        files[name] = {'text':content.decode('utf-8'), 'hash':hashlib.sha256(content).hexdigest()}
    return files


def _schema(template, value, path='$'):
    if isinstance(template, dict):
        if not isinstance(value, dict): raise CouncilError(f'{path} must be an object')
        for key, item in template.items():
            if key not in value: raise CouncilError(f'{path}.{key} is required')
            if key == 'yellow_reasons':
                if not isinstance(value[key],dict) or any(not isinstance(v,str) or not v.strip() for v in value[key].values()):
                    raise CouncilError(f'{path}.{key} must map ids to reasons')
            else: _schema(item, value[key], f'{path}.{key}')
    elif isinstance(template, list):
        if not isinstance(value,list): raise CouncilError(f'{path} must be an array')
        if template:
            for i,v in enumerate(value): _schema(template[0],v,f'{path}[{i}]')
    elif isinstance(template,bool):
        if not isinstance(value,bool): raise CouncilError(f'{path} must be a boolean')
    elif isinstance(template,(int,float)):
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or not 0 < value <= 1:
            raise CouncilError(f'{path} must be a probability in (0,1]')
    elif isinstance(template,str):
        if value is None and 'else null' in template.lower(): return
        if not isinstance(value,str) or not value.strip(): raise CouncilError(f'{path} must be nonempty text')
        if '|' in template and all(re.fullmatch(r'[a-z_]+',part) for part in template.split('|')) and value not in template.split('|'):
            raise CouncilError(f'{path} must be one of {template}')


def _template(text):
    marker='## Output (JSON only)'
    if marker not in text: raise CouncilError('agent output schema missing')
    try: return json.loads(text.split(marker,1)[1].strip())
    except (ValueError,TypeError): raise CouncilError('agent output schema is not valid JSON') from None


def run_council(cfg, db, run_id, strategy, idx, evidence, research, rules, llm):
    """Return picker-compatible proposals after six independently validated roles."""
    files=load_agents(cfg.base_dir)
    for name, entry in files.items():
        db.save_agent_output(run_id,name,0,entry['hash'],'')
    by_pair={(c.event_slug,c.slug,c.side):f for _,c,f in evidence}
    def rank(item):
        game,candidate=item
        report=by_pair.get((candidate.event_slug,candidate.slug,candidate.side),{})
        cushion=report.get("measurements",{}).get("cushion")
        return ({"PURPLE":0,"GREEN":1,"YELLOW":2}.get(report.get("color"),3),
                -float(cushion) if isinstance(cushion,(int,float)) else 0, stable_id(candidate))
    passing=[(g,c) for g,c in idx.values()
             if by_pair.get((c.event_slug,c.slug,c.side),{}).get("passed")
             and by_pair[(c.event_slug,c.slug,c.side)].get("color") in ("PURPLE","GREEN","YELLOW")]
    passing.sort(key=rank)
    board={stable_id(c):(g,c) for g,c in passing[:40]}
    if len(board) != min(len(passing),40): raise CouncilError("non-unique stable leg id")
    board_data=[]
    games={}
    for lid,(g,c) in board.items():
        r=by_pair[(c.event_slug,c.slug,c.side)]
        m=r.get("measurements",{})
        info=research.get(g.label,{})
        rosters=info.get("rosters") or {}
        if len(rosters)!=2 or any(not names for names in rosters.values()):
            raise CouncilError("roster grounding unavailable for "+g.label)
        team=r.get("candidate",{}).get("team")
        player=next((p for p in info.get("players",[]) if norm_name(p.get("name",""))==norm_name(c.player or "")),{})
        def stat_value(log):
            if c.stat=="PRA":
                values=[log.get(k) for k in ("PTS","REB","AST")]
                return sum(values) if all(isinstance(v,(int,float)) and not isinstance(v,bool) for v in values) else None
            return log.get(c.stat) if c.stat else None
        values=[stat_value(row) for row in player.get("game_logs",[])[:10]]
        values=[v for v in values if isinstance(v,(int,float)) and not isinstance(v,bool)]
        teams=list(rosters)
        opp=next((t for t in teams if norm_name(t)!=norm_name(team)),None) if team and any(norm_name(t)==norm_name(team) for t in teams) else None
        board_data.append({"id":lid,"game_id":stable_game_id(g),"player":c.player,"team":team,"opp":opp,
                           "kind":c.kind,"stat":c.stat,"line":c.line,"price":c.cost,"outcome":c.outcome,
                           "tier":r.get("color"),"hits10":m.get("hits_l10"),"hits15":m.get("hits_l15"),
                           "l10":values,"median":m.get("median"),"cushion":m.get("cushion"),
                           "cv":m.get("cv"),"minutes":m.get("median_minutes_l5"),
                           "injury_note":m.get("injury_status"),"star":m.get("is_star")})
        games[stable_game_id(g)]={"game_id":stable_game_id(g),"label":g.label,"spread_margin":g.spread_margin,
            "spread_favorite":g.spread_favorite,"rosters":rosters,"injuries":[{k:i.get(k) for k in ("player","team","status","comment") if k in i} for i in info.get("injuries",[]) if isinstance(i,dict)],
            "returning":info.get("returning",[]),"summary":str(info.get("text") or "")[:600]}
    context={"strategy":strategy.code,"rules":rules,"board":board_data,"games":list(games.values())}
    shared={"games":[{"id":g["game_id"],"label":g["label"]} for g in games.values()],
            "rosters":"See lineup scout input","injuries":"See lineup scout input"}
    prefix=files["PLAYBOOK"]["text"]+"\n\nSHARED SLATE:\n"+json.dumps(shared,sort_keys=True,separators=(",",":"),default=str)+"\n\n"
    def agent_data(name, data):
        if name in ("stats_scout","offense_scout"):
            return {"strategy":strategy.code,"board":board_data}
        if name=="lineup_scout":
            return {"strategy":strategy.code,"legs":[{"id":x["id"],"game_id":x["game_id"],"player":x["player"],"team":x["team"]} for x in board_data],
                    "games":[{k:g[k] for k in ("game_id","rosters","injuries","returning")} for g in games.values()]}
        if name=="matchup_scout":
            return {"strategy":strategy.code,"legs":[{"id":x["id"],"game_id":x["game_id"],"player":x["player"],"team":x["team"]} for x in board_data],
                    "games":[{k:g[k] for k in ("game_id","label","spread_margin","spread_favorite","summary")} for g in games.values()]}
        if name=="parlay_builder":
            return {"strategy":strategy.code,"rules":rules,"board":board_data,"scouts":data.get("scouts",{})}
        proposed=data.get("builder",{})
        ids={lid for p in proposed.get("parlays",[]) for lid in p.get("legs",[])}
        selected=[x for x in board_data if x["id"] in ids]
        result={"strategy":strategy.code,"builder":proposed,"legs":selected}
        if name=="judge":
            result.update(skeptic=data.get("skeptic",{}),kept_ids=data.get("kept_ids",[]))
        return result
    roster_all=[name for game in games.values() for names in game['rosters'].values() for name in names]
    teams_all=[name for game in games.values() for name in game['rosters']]
    def scoped_roster(ids):
        gids={stable_game_id(board[lid][0]) for lid in ids if lid in board}
        return ([name for gid in gids for names in games[gid]['rosters'].values() for name in names],
                [name for gid in gids for name in games[gid]['rosters']])
    def call(name, data, validate=None):
        file=files[name]; template=_template(file['text'])
        body=json.dumps(agent_data(name,data),sort_keys=True,separators=(",",":"),default=str)
        instructions=("Keep every reason to one sentence. Use only supplied IDs and follow the strategy rules. "
                      "Return all required schema fields.\n\n"+file["text"])
        last=""
        double_cap=False
        for attempt in (1,2):
            error="" if attempt==1 else "\nYour prior output failed validation: "+last+"\nReturn a corrected full JSON object.\n"
            request=prefix+"INPUT:\n"+body+error+"\n\nAGENT INSTRUCTIONS:\n"+instructions
            cap=4000 if name.endswith('_scout') else 8000 if name=='parlay_builder' else 4000
            cap_token=output_cap.set(cap*2 if double_cap else cap)
            think_token=thinking_mode.set(not name.endswith('_scout'))
            try:
                raw=call_with_retry(llm,cfg,request,db,run_id,name,max_attempts=1)
            except BudgetStopped:
                raise
            except Exception as exc:
                double_cap=getattr(exc,'error_type',None)=='OUTPUT_CAP_HIT'
                last='call failed: '+('OUTPUT_CAP_HIT' if double_cap else type(exc).__name__)
                db.save_agent_output(run_id,name,attempt,file['hash'],'',last)
                if attempt==2: raise CouncilError(name+' '+last) from None
                continue
            finally:
                thinking_mode.reset(think_token)
                output_cap.reset(cap_token)
            try:
                value=json.loads(raw); _schema(template,value)
                validate_grounding(value,roster_all,teams_all)
                if validate: validate(value)
            except (ValueError,TypeError,KeyError,CouncilError) as exc:
                last=str(exc); db.save_agent_output(run_id,name,attempt,file['hash'],raw,last)
                continue
            db.save_agent_output(run_id,name,attempt,file['hash'],raw)
            return value
        raise CouncilError(name+' output rejected: '+last)

    def validate_scout(value):
        ids=[x['leg_id'] for x in value['legs']]
        if len(ids)!=len(board) or set(ids)!=set(board):
            raise CouncilError('scout must grade each supplied leg exactly once')
        for item in value['legs']:
            roster, teams=scoped_roster([item['leg_id']])
            validate_grounding(item,roster,teams)
    def validate_matchup(value):
        validate_scout(value)
        ids=[g['game_id'] for g in value['games']]
        if len(ids)!=len(games) or set(ids)!=set(games):
            raise CouncilError('matchup scout must classify each supplied game exactly once')
        for item in value['games']:
            g=games[item['game_id']]
            validate_grounding(item,[n for members in g['rosters'].values() for n in members],list(g['rosters']))
    scouts={name:call(name,context,validate_matchup if name=='matchup_scout' else validate_scout) for name in AGENTS[:4]}
    grades={name:{r['leg_id']:r for r in obj['legs']} for name,obj in scouts.items()}
    def validate_builder(value):
        seen=set()
        if len(value['parlays']) > 2*strategy.max_picks:
            raise CouncilError('builder exceeds candidate limit')
        for p in value['parlays']:
            if p['parlay_id'] in seen: raise CouncilError('duplicate parlay_id')
            seen.add(p['parlay_id'])
            if p['strategy'] != strategy.code: raise CouncilError('wrong strategy')
            if len(set(p['legs'])) != len(p['legs']) or any(x not in board for x in p['legs']):
                raise CouncilError('unknown or duplicate leg id')
            roster,teams=scoped_roster(p['legs'])
            validate_grounding(p,roster,teams)
            weakest=p.get('weakest_leg') or {}
            if weakest.get('leg_id') not in p['legs'] or not str(weakest.get('why') or '').strip():
                raise CouncilError('builder weakest_leg must name a selected leg and reason')
            if any(board[lid][1].kind=='moneyline' for lid in p['legs']) and not str(p.get('moneyline_reason') or '').strip():
                raise CouncilError('builder moneyline_reason is required')
            if any(board[lid][0].spread_margin is not None and board[lid][0].spread_margin>=9 for lid in p['legs']) and not str(p.get('blowout_note') or '').strip():
                raise CouncilError('builder blowout_note is required')
            for lid in p['legs']:
                v=[grades[n][lid]['verdict'] for n in grades]
                if 'avoid' in v or sum(x in ('strong','ok') for x in v)<2:
                    raise CouncilError('candidate lacks two favorable scouts or has avoid')
                if strategy.code == 'B' and any(grades[n][lid]['verdict'] not in ('strong','ok') for n in ('stats_scout','matchup_scout')):
                    raise CouncilError('strategy B requires both stats and matchup scouts in favor')
                if by_pair[(board[lid][1].event_slug,board[lid][1].slug,board[lid][1].side)]['color']=='YELLOW' and not p['yellow_reasons'].get(lid):
                    raise CouncilError('yellow leg lacks written reason')
        for p in value['parlays']:
            ml=[lid for lid in p['legs'] if board[lid][1].kind=='moneyline']
            if strategy.code=='A' and ml and moneyline_is_weakest(p,board,grades):
                twin=set(p['legs'])-set(ml)
                if len(twin)<2 or not any(set(q['legs'])==twin and q['strategy']=='A' for q in value['parlays']):
                    raise CouncilError('moneyline weakest: props-only twin required')
    builder=call('parlay_builder',{**context,'scouts':scouts},validate_builder)
    candidates={p['parlay_id']:p for p in builder['parlays']}
    def validate_reviews(value):
        ids=[x['parlay_id'] for x in value['reviews']]
        if len(ids)!=len(candidates) or set(ids)!=set(candidates): raise CouncilError('skeptic must review every candidate once')
        for r in value['reviews']:
            if r['weakest_leg'] not in candidates[r['parlay_id']]['legs']: raise CouncilError('skeptic weakest_leg not in parlay')
            roster,teams=scoped_roster(candidates[r['parlay_id']]['legs'])
            validate_grounding(r,roster,teams)
    skeptic=call('skeptic',{**context,'scouts':scouts,'builder':builder},validate_reviews)
    kept={r['parlay_id']:r for r in skeptic['reviews'] if r['keep'] and r['failure_risk']!='high'
          and all(not by_pair[(board[lid][1].event_slug,board[lid][1].slug,board[lid][1].side)]['measurements'].get('caution') for lid in candidates[r['parlay_id']]['legs'])}
    twins={}
    for pid,p in candidates.items():
        moneylines=[lid for lid in p['legs'] if board[lid][1].kind=='moneyline']
        if strategy.code=='A' and moneylines and moneyline_is_weakest(p,board,grades):
            target=set(p['legs'])-set(moneylines)
            twins[pid]=next((q['parlay_id'] for q in builder['parlays'] if set(q['legs'])==target),None)
    # A judge may select the moneyline version only if its props-only twin survived.
    for pid,twin in twins.items():
        if twin not in kept:
            kept.pop(pid,None)
    def validate_judge(value):
        used=set()
        player_picks={}
        for p in value['picks']:
            pid=p['parlay_id']
            if pid not in kept or pid in used: raise CouncilError('judge selected an unknown, killed, or duplicate parlay')
            used.add(pid)
            ids=candidates[pid]['legs']; weakest=p.get('weakest_leg')
            roster,teams=scoped_roster(ids)
            validate_grounding(p,roster,teams)
            players={str(board[lid][1].player).casefold() for lid in ids if board[lid][1].player}
            for player in players:
                player_picks[player]=player_picks.get(player,0)+1
                if player_picks[player]>2: raise CouncilError('judge exceeded two picks per player')
            if not isinstance(weakest,dict) or weakest.get('id') not in ids or not isinstance(weakest.get('why'),str) or not weakest['why'].strip():
                raise CouncilError('weakest_leg must contain a selected id and nonempty why')
            if any(board[lid][1].kind=='moneyline' for lid in ids) and not (isinstance(p.get('moneyline_reason'),str) and p['moneyline_reason'].strip()):
                raise CouncilError('moneyline_reason is required')
            if (p.get('expected_blowout') is True or any(board[lid][0].spread_margin is not None and board[lid][0].spread_margin>=9 for lid in ids)) and not (isinstance(p.get('blowout_note'),str) and p['blowout_note'].strip()):
                raise CouncilError('blowout_note is required')
        if any(pid in used and twin not in used for pid,twin in twins.items()):
            raise CouncilError('moneyline weakest: judge must select the props-only twin for pricing')
    judge=call('judge',{**context,'scouts':scouts,'builder':builder,'skeptic':skeptic,'kept_ids':list(kept)},validate_judge)
    output=[]
    for pick in judge['picks']:
        candidate=candidates[pick['parlay_id']]; review=kept[pick['parlay_id']]
        legs=[]
        for lid in candidate['legs']:
            probabilities=[grades[n][lid]['p'] for n in grades]
            r=by_pair[(board[lid][1].event_slug,board[lid][1].slug,board[lid][1].side)]
            why=candidate['yellow_reasons'].get(lid) if r['color']=='YELLOW' else candidate['why']
            if board[lid][1].kind=='moneyline': why=pick.get('moneyline_reason','')
            legs.append({'id':lid,'p':sum(probabilities)/len(probabilities),'why':why})
        output.append({'legs':legs,'p_joint':pick['p_joint'],'rationale':pick['case'],'risks':pick['main_risk']+' weakest '+review['weakest_leg']+' '+review['how_it_loses'],
                       'weakest_leg':pick['weakest_leg'],'moneyline_reason':pick.get('moneyline_reason'),
                       'blowout_note':pick.get('blowout_note'),'expected_blowout':bool(pick.get('blowout_note')),
                       'expected_win_margin':0,'blowout_reason':pick.get('blowout_note') or '',
                       'contender_clash':any(g['game_type']=='contender_clash' and g['game_id'] in {stable_game_id(board[lid][0]) for lid in candidate['legs']} for g in scouts['matchup_scout']['games']),
                       'council_id':pick['parlay_id']})
    return json.dumps({'parlays':output}),board,{'scouts':scouts,'builder':builder,'skeptic':skeptic,'judge':judge}
