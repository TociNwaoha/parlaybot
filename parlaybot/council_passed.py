"""Materialize saved council proposals that were passed over."""
import hashlib
import json
import math


def _data(value,default):
    try:return json.loads(value) if value else default
    except (ValueError,TypeError):return default


def materialize_passed(db,run_id):
    run=db.conn.execute("SELECT * FROM runs WHERE id=? AND variant='council'",(run_id,)).fetchone()
    saved=db.conn.execute("SELECT catalog FROM run_inputs WHERE run_id=?",(run_id,)).fetchone()
    if not run or not saved:return 0
    outputs={}
    for row in db.conn.execute("SELECT agent,raw FROM agent_outputs WHERE run_id=? AND attempt>0 AND COALESCE(error,'')='' ORDER BY id",(run_id,)):
        outputs[row['agent']]=_data(row['raw'],{})
    builder=outputs.get("parlay_builder",{}).get("parlays",[])
    if not isinstance(builder,list):return 0
    reviews={r.get("parlay_id"):r for r in outputs.get("skeptic",{}).get("reviews",[]) if isinstance(r,dict)}
    passed={p.get("parlay_id"):p.get("why") for p in outputs.get("judge",{}).get("passed_on",[]) if isinstance(p,dict)}
    catalog=_data(saved['catalog'],[])
    by_id={}
    for c in catalog:
        text="\0".join((c.get("event_slug") or "",c.get("market_slug") or "",c.get("side") or ""))
        by_id["L"+hashlib.sha256(text.encode()).hexdigest()[:16]]=c
    existing={r[0] for r in db.conn.execute("SELECT council_id FROM parlays WHERE run_id=?",(run_id,))}
    count=0
    for proposal in builder:
        if not isinstance(proposal,dict):continue
        cid=proposal.get("parlay_id");ids=proposal.get("legs") or []
        if not cid or cid in existing or not isinstance(ids,list) or not ids:continue
        candidates=[by_id.get(i) for i in ids]
        if any(not c or not c.get("filter",{}).get("passed") for c in candidates):continue
        tips=[c.get("tip_time") for c in candidates if c.get("tip_time")]
        prices=[c.get("price") for c in candidates]
        price=math.prod(prices) if all(isinstance(x,(int,float)) and not isinstance(x,bool) and 0<x<1 for x in prices) else None
        review=reviews.get(cid) or {}
        selected={x.get("parlay_id") for x in outputs.get("judge",{}).get("picks",[]) if isinstance(x,dict)}
        fallback=("Council did not finish." if "judge" not in outputs else
                  "Council selection did not become a pick." if cid in selected else
                  "Council did not select this proposal.")
        reason=passed.get(cid) or (review.get("how_it_loses") if review.get("keep") is False else None) or fallback
        fields={"mode":"paper","strategy":run["strategy"],"variant":"council","council_id":cid,
                "spec_version":run["spec_version"],"status":"COUNCIL_PASSED","status_reason":str(reason),
                "game_label":" / ".join(sorted({str(c.get("game") or "Game") for c in candidates})),
                "tip_time":min(tips) if tips else None,"indicative_price":price,"market_p_indep":price,
                "rationale":str(proposal.get("why") or "")}
        legs=[]
        for c in candidates:
            f=c.get("filter") or {};details=f.get("candidate") or {}
            legs.append({"market_slug":c.get("market_slug"),"event_slug":c.get("event_slug"),"side":c.get("side"),
                         "title":c.get("title"),"market_price":c.get("price"),"player":c.get("player"),
                         "stat":c.get("stat"),"line":c.get("line"),"team":details.get("team"),
                         "filter_snapshot":json.dumps(f)})
        db.insert_parlay(run_id,fields,legs)
        existing.add(cid);count+=1
    return count
