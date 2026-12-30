#!/usr/bin/env python3
"""Offline synthetic prompt estimates. Never contacts an LLM or network."""
import json, sqlite3, sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from parlaybot.db import DB
from parlaybot.markets import Candidate,Game
from parlaybot.strategy_phase1 import strategies
from parlaybot.council import run_council,stable_id,stable_game_id,load_agents

def main():
    source=sqlite3.connect("file:"+str(ROOT/"data"/"parlaybot.db")+"?mode=ro",uri=True)
    source.row_factory=sqlite3.Row
    rows=source.execute("SELECT r.id,r.strategy,i.catalog,i.research,i.rules FROM runs r JOIN run_inputs i ON i.run_id=r.id WHERE r.variant='council' AND r.id IN (SELECT MAX(id) FROM runs WHERE variant='council' GROUP BY strategy) ORDER BY r.strategy").fetchall()
    print("OFFLINE SYNTHETIC ESTIMATE: saved research is text, not original roster or L10 data; builder yields no proposals.")
    files=load_agents(ROOT)
    grand=0
    for row in rows:
        cat=json.loads(row["catalog"]); text=json.loads(row["research"]); rules=json.loads(row["rules"])
        saved={v["game"]:v.get("text","") for v in text.values()}
        games={};idx={};evidence=[]; research={}
        for item in cat:
            filt=item.get("filter") or {}
            if not filt.get("passed"):continue
            label=item.get("game") or "Game"
            if label not in games:
                tip=datetime.fromisoformat(item["tip_time"].replace("Z","+00:00"))
                games[label]=Game(label,tip,game_key=item.get("game_key"))
                research[label]={"text":saved.get(label,""),"players":[],"rosters":{"Team 1":[],"Team 2":["Unknown opponent"]},"injuries":[]}
            price=item.get("price");side=item.get("side") or "SIDE_BUY"
            if price is None:continue
            c=Candidate(item.get("market_slug") or "",item.get("title") or "",item.get("outcome") or "",yes_ask=price,yes_bid=1-price,side=side,kind=item.get("kind") or "moneyline",stat=item.get("stat"),player=item.get("player"),line=item.get("line"),event_slug=item.get("event_slug"),game_key=item.get("game_key"))
            g=games[label];idx[str(len(idx))]=(g,c);evidence.append((g,c,filt))
            if c.player and c.player not in research[label]["rosters"]["Team 1"]:
                research[label]["rosters"]["Team 1"].append(c.player)
        for g in games:
            if not research[g]["rosters"]["Team 1"]:research[g]["rosters"]["Team 1"].append("Unknown player")
        strategy=next(x for x in strategies(False) if x.code==row["strategy"])
        cfg=SimpleNamespace(base_dir=ROOT,llm_api_key="",picker_model="offline",llm_provider="offline")
        db=DB(":memory:");run=db.new_run("2000-01-01","paper")
        prompts={}
        def mock(key,model,prompt):
            name=next((n for n in files if n!="PLAYBOOK" and files[n]["text"] in prompt),None)
            if not name:raise RuntimeError("could not identify agent")
            prompts[name]=prompt
            content=prompt.rsplit("INPUT:\n",1)[1]
            data=json.JSONDecoder().raw_decode(content)[0]
            board=data.get("board") or data.get("legs") or []
            legs=[{"leg_id":x["id"],"p":.9,"verdict":"strong","reason":"role","market":"fair","lineup_fact":"stable","role_match":True} for x in board]
            game_ids=[x.get("game_id") or x.get("id") for x in data.get("games",[])]
            if name=="matchup_scout":return json.dumps({"legs":legs,"games":[{"game_id":g,"game_type":"normal"} for g in game_ids]})
            if name in ("stats_scout","lineup_scout","offense_scout"):return json.dumps({"legs":legs,"teams":[]})
            if name=="parlay_builder":return json.dumps({"parlays":[]})
            if name=="skeptic":return json.dumps({"reviews":[]})
            return json.dumps({"picks":[],"passed_on":[]})
        try:
            with patch("parlaybot.council._schema"),patch("parlaybot.council.validate_grounding"):
                run_council(cfg,db,run,strategy,idx,evidence,research,rules,mock)
        except Exception as exc:print("ESTIMATOR STOPPED",row["id"],type(exc).__name__,str(exc))
        total=0
        for name,prompt in prompts.items():
            content=prompt.rsplit("INPUT:\n",1)[1]
            data=json.JSONDecoder().raw_decode(content)[0]
            def size(v):return len(json.dumps(v,default=str,separators=(",",":")))
            research_chars=size(data.get("games",[]))
            candidate_chars=size(data.get("board",data.get("legs",[])))
            play=len(files["PLAYBOOK"]["text"]);agent=len(files[name]["text"])
            chars=len(prompt);total+=chars
            print(f"run={row['id']} strategy={row['strategy']} agent={name} chars={chars} tokens~{chars/4:.0f} playbook={play} agent_file={agent} research~{research_chars} candidates~{candidate_chars}")
        print(f"run={row['id']} total_chars={total} tokens~{total/4:.0f} calls={len(prompts)}")
        grand+=total
    print(f"all_variants chars={grand} tokens~{grand/4:.0f}")

if __name__=="__main__":main()
