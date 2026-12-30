"""Strategy v1 orchestration: objective filters precede the single picker."""
from __future__ import annotations

import html
import hashlib
import os
import json
import math
import re
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from functools import partial
from zoneinfo import ZoneInfo

from .db import leg_key
from .markets import attach_prices, build_slate, fetch_event_detail, fetch_nba_events
from .picker import build_prompt, call_llm, parse_proposals, structured_reason_errors
from .pricer import phase1_fee, price, watchlist_edge
from .research import research_game, research_to_prompt
from .research_espn import EspnResearch, norm_name
from .risk import check, et_day_start_utc
from .roles import star_players
from .injuries import returning_players, teammate_returns
from .llm_errors import call_with_retry
from .llm_budget import BudgetStopped
from .slate import _finish, _nba_api_research
from .strategy_phase1 import SPEC_VERSION, color_report, evaluate_leg, strategies, validate_parlay
from .telegram import card


def _team_for_outcome(outcome, teams):
    target = norm_name(outcome or "")
    matches = [t for t in teams if target and (target == norm_name(t) or target in norm_name(t).split())]
    return matches[0] if len(matches) == 1 else None


def _instructions(strategy):
    common = ("Only use listed, prefiltered candidates. Each moneyline leg needs a specific reason. "
              "For a questionable/day-to-day player, explicitly name the injury uncertainty in that leg's why. "
              "Consider injuries to high-usage teammates at the same position and explain who may absorb their role. "
              "Return fewer or zero picks if the rules cannot be met. Never repeat a market. "
              f"Combined price must be {strategy.min_combo_price} through {strategy.max_combo_price}. ")
    if strategy.code == "A":
        return common + ("Strategy A: 2-5 legs from ONE game (3 preferred); moneyline optional, at least one star leg, at most one role player; other players require 30+ median minutes and a top-two stat. No teammate REB-REB or AST-AST pairs; teammate PTS/PRA pairs only if both are stars. "
                         "In a contender clash at spread 4 or less use props from both teams and no moneyline. Include contender_clash as a boolean for each parlay. If you expect a blowout, set "
                         "expected_blowout=true, explain why, and use PTS/PRA lines at most 75% of median. "
                         "If expecting a blowout, include a specific blowout_reason. Always include expected_blowout as a boolean and expected_win_margin as a "
                         "nonnegative number of points in each parlay.")
    if strategy.code == "C":
        return common + ("Strategy C: 2-6 props, prefer 4-6 legs priced 0.80-0.93, unlimited per player and at most three per game. "
                         "In risks explicitly name the weakest player's leg and why it is weakest.")
    return common + ("Strategy B: 1-3 moneylines, different games if more than one, "
                     "requires unanimous council confirmation. No council exists in Phase 1, so propose none.")


def _decision_now(started, injected):
    return started if injected else datetime.now(timezone.utc)


def run_phase1(cfg, db, pm, tg, now=None, llm=None, research=None):
    injected_now = now is not None
    now = now or datetime.now(timezone.utc)
    llm = llm or partial(call_llm, base_url=cfg.llm_base_url)
    returns = {}
    if research is None:
        if cfg.research_source == "nba_api":
            research = partial(_nba_api_research, cfg=cfg)
        else:
            provider = EspnResearch(timeout=cfg.nba_timeout)
            day = now.astimezone(ZoneInfo("America/New_York")).date().isoformat()
            history = db.previous_injury_snapshots(day)
            injuries = provider.injuries()
            if provider.injuries_ok:
                db.save_injury_snapshot(day, injuries)
                returns = returning_players(history, injuries)
            research = provider.research
    budget_alert_sent = False
    configs = strategies(cfg.live_trading)
    result = {"spec_version": SPEC_VERSION, "games": 0, "filter_counts": {}, "strategies": {}, "notes": []}
    if cfg.live_trading and (cfg.stake_usd != 2 or cfg.max_daily_stake_usd != 16):
        result["notes"].append("LIVE strategy A disabled: existing stake/cap do not match $2/$16")
        return result
    if cfg.killed:
        result["notes"].append("kill switch on; skipped")
        return result
    try:
        playbook_bytes = (cfg.base_dir / "agents" / "PLAYBOOK.md").read_bytes()
        playbook = playbook_bytes.decode("utf-8")
        if not playbook.strip():
            raise ValueError("empty playbook")
    except (OSError, ValueError, UnicodeDecodeError):
        result["notes"].append("playbook unavailable; skipped")
        return result
    playbook_hash = hashlib.sha256(playbook_bytes).hexdigest()
    games = build_slate(fetch_nba_events(pm, cfg.pm_nba_league_slug), now,
                        max(10, cfg.min_minutes_before_tip), detail=lambda slug: fetch_event_detail(pm, slug),
                        allow_noncombo=True)
    attach_prices(pm, games, per_game_cap=max((len(g.candidates) for g in games), default=0))
    games = [g for g in games if g.candidates]
    result["games"] = len(games)
    research_by_game, research_text = {}, {}
    for g in games:
        r = research(g.label, [f"{c.title} {c.outcome}" for c in g.candidates], players=list(dict.fromkeys(g.players + list(returns.values()))),
                     n_games=max(15, cfg.player_log_games))
        research_by_game[g.label] = r
        research_text[g.label] = research_to_prompt(r, max(15, cfg.player_log_games))
    rules = [dict(row) for row in db.active_rules()]
    for strategy, variant in [(s,v) for s in configs for v in ("single", "council")]:
        if variant == "council":
            strategy = replace(strategy, mode="paper")
        result_key = strategy.code if variant == "single" else strategy.code + "-council"
        summary = {"mode": strategy.mode, "passed_legs": 0, "failed_legs": 0, "picks": [],
                   "rejected": [], "run_id": None}
        result["strategies"][result_key] = summary
        counts = {}
        result["filter_counts"][result_key] = counts
        run_id = db.new_run(now.astimezone(ZoneInfo('America/New_York')).date().isoformat(), strategy.mode, f"{len(games)} games")
        db.conn.execute("UPDATE runs SET strategy=?,spec_version=?,playbook_hash=?,variant=? WHERE id=?", (strategy.code, SPEC_VERSION, playbook_hash, variant, run_id))
        summary["run_id"] = run_id
        selected, catalog, filter_by_leg, board_rows, evaluated_rows = [], [], {}, [], []
        for game in games:
            r = research_by_game[game.label]
            by_player = {norm_name(p.name): p for p in r.players}
            stars = (star_players(r.players) if r.scoring_leaders is None else {(norm_name(team),norm_name(name)) for team,name in r.scoring_leaders})
            injured = {norm_name(i.get("player", "")): i.get("status", "") for i in r.injuries}
            accepted = []
            for candidate in game.candidates:
                player = by_player.get(norm_name(candidate.player or ""))
                report = evaluate_leg(candidate, getattr(player, "game_logs", []) if player else [],
                                      getattr(player, "position", None) if player else None,
                                      injured.get(norm_name(candidate.player or "")), game.tip_time, now,
                                      strategy, injury_report_ok=r.ok and (r.injuries_ok or candidate.kind == "moneyline"),
                                      team=getattr(player, "team", None), spread_favorite=game.spread_favorite,
                                      spread_margin=game.spread_margin, spread_required=True,
                                      is_star=(norm_name(getattr(player,"team",None) or ""),norm_name(candidate.player or "")) in stars,
                                      returning_teammates=teammate_returns(player,candidate.stat,r.players,returns))
                if strategy.code == "B" and candidate.kind != "moneyline":
                    report["checks"]["strategy_kind"] = False
                if strategy.code == "C" and candidate.kind != "prop":
                    report["checks"]["strategy_kind"] = False
                if strategy.code == "A" and candidate.kind == "prop" and candidate.stat not in ("PTS", "REB", "AST", "PRA"):
                    report["checks"]["strategy_kind"] = False
                if strategy.code == "A" and candidate.kind == "prop" and not getattr(player, "team", None):
                    report["checks"]["team_known"] = False
                report["candidate"] = {"game": game.label, "title": candidate.title, "outcome": candidate.outcome,
                                       "player": candidate.player, "stat": candidate.stat, "line": candidate.line,
                                       "side": candidate.side, "price": candidate.cost}
                report.update(color_report(report["checks"], report["measurements"]))
                report["candidate"].update(team=getattr(player, "team", None), position=getattr(player, "position", None), tip_time=game.tip_time.isoformat(),
                                           is_star=(norm_name(getattr(player,"team",None) or ""),norm_name(candidate.player or "")) in stars,
                                      returning_teammates=teammate_returns(player,candidate.stat,r.players,returns))
                for key, passed in report["checks"].items():
                    counts.setdefault(key, {"pass": 0, "fail": 0})["pass" if passed else "fail"] += 1
                db.save_leg_filter(run_id, strategy.code, candidate, report)
                if strategy.code == "A" and variant == "single":
                    tip_day = game.tip_time.astimezone(ZoneInfo("America/New_York")).date().isoformat()
                    board_rows.append((tip_day, {"event_slug":candidate.event_slug,"market_slug":candidate.slug,"side":candidate.side,"report":report}))
                    if candidate.kind == "prop":
                        evaluated_rows.append({"event_slug":candidate.event_slug,"market_slug":candidate.slug,"side":candidate.side,
                          "tip":game.tip_time.isoformat(),"player":candidate.player,"athlete_id":getattr(player,"player_id",None),
                          "team":getattr(player,"team",None),"stat":candidate.stat,"line":candidate.line,"line_inclusive":candidate.line_inclusive,
                          "price":candidate.cost,"color":report["color"],"checks":report["checks"]})
                filter_by_leg[(candidate.slug, candidate.side)] = report
                catalog.append({"game":game.label,"tip_time":game.tip_time.isoformat(),"market_slug":candidate.slug,
                                "event_slug":candidate.event_slug,"game_key":candidate.game_key,"title":candidate.title,"outcome":candidate.outcome,
                                "side":candidate.side,"kind":candidate.kind,"player":candidate.player,
                                "stat":candidate.stat,"line":candidate.line,"price":candidate.cost,"filter":report})
                if report["passed"]:
                    accepted.append(candidate)
                    summary["passed_legs"] += 1
                else:
                    summary["failed_legs"] += 1
            if accepted:
                selected.append(replace(game, candidates=accepted))
        if evaluated_rows:
            db.save_evaluated_legs(run_id,evaluated_rows)
        for day in {day for day, _ in board_rows}:
            db.save_board_rows(day, [row for date, row in board_rows if date == day])
        saved_research = {str(i): {"game":g.label,"text":research_text[g.label]} for i,g in enumerate(games)}
        if not selected or (strategy.code == "B" and variant == "single"):
            db.save_run_inputs(run_id, catalog, saved_research, "", rules)
            if strategy.code == "B" and variant == "single":
                summary["rejected"].append("unanimous multi-analyst council is not available in Phase 1")
            continue
        texts = {i:research_text[g.label] for i,g in enumerate(selected)}
        prompt, idx = build_prompt(selected, texts, strategy.max_picks, strategy.min_legs, strategy.max_legs,
                                   [r["text"] for r in rules])
        evidence = []
        for cid,(game,candidate) in idx.items():
            f = filter_by_leg[(candidate.slug,candidate.side)]
            evidence.append({"id":cid,"filter":f,"team":getattr(next((p for p in research_by_game[game.label].players
                if norm_name(p.name)==norm_name(candidate.player or "")),None),"team",None)})
        prompt = "# TOASTY'S PLAYBOOK\n" + playbook + "\n\n" + prompt
        prompt += "\n\n# STRATEGY\nYellow legs require a specific written justification in that leg's why. " + _instructions(strategy) + "\n\n# OBJECTIVE FILTERS\n" + json.dumps(evidence)
        prompt += ("\nEach parlay must include weakest_leg as {id,why}; include moneyline_reason when a moneyline is used and blowout_note when a game spread is 9+ or a blowout is expected. "
                   "Return strict JSON in this form: {\"parlays\":[{\"legs\":[{\"id\":\"candidate id\",\"p\":0.82,\"why\":\"specific reason\"}],\"p_joint\":0.55,\"rationale\":\"case\",\"risks\":\"risk\",\"weakest_leg\":{\"id\":\"candidate id\",\"why\":\"reason\"},\"contender_clash\":false,\"moneyline_reason\":\"when required\",\"blowout_note\":\"when required\"}]}.")
        try:
            if variant == "council":
                from .council import run_council
                triples=[(g,c,filter_by_leg[(c.slug,c.side)]) for g,c in idx.values()]
                research_data={g.label:{"text":research_text[g.label],"players":[asdict(p) for p in research_by_game[g.label].players],
                                        "rosters":research_by_game[g.label].rosters,"injuries":research_by_game[g.label].injuries,
                                        "returning":[name for (team,_),name in returns.items() if team in {norm_name(x) for x in research_by_game[g.label].teams}]} for g in games}
                raw, idx, council_details = run_council(cfg,db,run_id,strategy,idx,triples,research_data,rules,llm)
            else:
                error=[]
                for attempt in (1,2):
                    query=prompt if attempt == 1 else prompt+"\n\nYour prior output failed validation: "+"; ".join(error)+"\nReturn a corrected complete JSON object."
                    raw=call_with_retry(llm,cfg,query,db,run_id,'single_picker')
                    error=structured_reason_errors(raw,idx,require_clash=strategy.code=="A")
                    if not error:
                        break
                    db.audit(None,"picker_schema_error",{"run_id":run_id,"attempt":attempt,"error":error})
                if error:
                    raise ValueError("; ".join(error))
        except BudgetStopped as exc:
            db.save_run_inputs(run_id, catalog, saved_research, "", rules)
            db.conn.execute("UPDATE runs SET notes=? WHERE id=?",("BUDGET_STOPPED: "+str(exc),run_id))
            summary["rejected"].append("BUDGET_STOPPED: "+str(exc))
            if not budget_alert_sent:
                budget_alert_sent=True
                try:
                    if tg:
                        tg.send("Parlaybot budget stopped: "+html.escape(str(exc)))
                    elif cfg.telegram_bot_token and cfg.telegram_chat_id:
                        from .telegram import Telegram
                        Telegram(cfg.telegram_bot_token,cfg.telegram_chat_id,cfg.telegram_allowed_user_ids).send("Parlaybot budget stopped: "+html.escape(str(exc)))
                except Exception:
                    db.audit(None,"budget_alert_failed",{"run_id":run_id})
            continue
        except Exception as exc:
            db.save_run_inputs(run_id, catalog, saved_research, "", rules)
            summary["rejected"].append("picker/council failed: " + type(exc).__name__ + ": " + (str(exc) if isinstance(exc,ValueError) else "request failed"))
            continue
        for cid,(game,candidate) in idx.items():
            for item in catalog:
                if item["market_slug"] == candidate.slug and item["side"] == candidate.side and item["event_slug"] == candidate.event_slug:
                    item["id"] = cid
                    break
        db.save_run_inputs(run_id, catalog, saved_research, raw, rules)
        db.audit(None, "picker_raw", raw)
        proposals, problems = parse_proposals(raw, idx, strategy.min_legs, strategy.max_legs)
        summary["rejected"].extend(problems)
        try:
            from .picker import _extract_json
            parsed_raw = _extract_json(raw).get("parlays") or []
        except (TypeError, ValueError, AttributeError):
            parsed_raw = []
        for problem in problems:
            m = re.match(r"parlay (\d+):", problem)
            if m:
                db.save_verdict(run_id, int(m.group(1)), "validation", False, problem)
        for prop in proposals:
            decision_now = _decision_now(now, injected_now)
            original = parsed_raw[prop.source_index] if prop.source_index < len(parsed_raw) else {}
            enriched = []
            for leg in prop.legs:
                game, candidate = next((g,c) for g,c in idx.values()
                                       if c.slug == leg["market_slug"] and c.side == leg["side"])
                r = research_by_game[game.label]
                player = next((p for p in r.players if norm_name(p.name)==norm_name(candidate.player or "")), None)
                team = getattr(player,"team",None) if candidate.kind == "prop" else _team_for_outcome(candidate.outcome,r.teams)
                if candidate.kind == "moneyline":
                    leg["why"] = original.get("moneyline_reason", "")
                enriched.append({**leg,"kind":candidate.kind,"stat":candidate.stat,"player":candidate.player,
                                 "team":team,"game_key":candidate.game_key,"combo_enabled":candidate.combo_enabled,
                                 "filter":filter_by_leg[(candidate.slug,candidate.side)],
                                 "is_star":filter_by_leg[(candidate.slug,candidate.side)]["candidate"].get("is_star")})
            blowout = original.get("expected_blowout") if isinstance(original,dict) else None
            margin = original.get("expected_win_margin") if isinstance(original,dict) else None
            if isinstance(margin, bool) or not isinstance(margin, (int,float)) or not math.isfinite(margin) or margin < 0:
                margin = None
            notes = prop.rationale + " " + prop.risks + " " + " ".join(str(l.get("why", "")) for l in enriched)
            if margin is not None and margin >= 20:
                blowout = True
            weakest_id = (original.get("weakest_leg") or {}).get("id") if isinstance(original.get("weakest_leg"),dict) else None
            weakest_candidate = idx.get(weakest_id)
            risk_text = prop.risks + " weakest " + (weakest_candidate[1].player or weakest_candidate[1].slug if weakest_candidate else "")
            reasons = validate_parlay(strategy,enriched,prop.rationale,risk_text,unanimous=(variant=="council" and strategy.code=="B"),
                                      expected_blowout=blowout is True, contender_clash=(original.get("contender_clash") is True and all((g.spread_margin is not None and g.spread_margin <= 4) for g,c in (idx[x] for x in [leg.get("id") for leg in original.get("legs",[]) if isinstance(leg,dict)] if x in idx))))
            if blowout is True:
                reason = original.get("blowout_note") if isinstance(original, dict) else None
                if not isinstance(reason, str) or not reason.strip():
                    reasons.append("blowout_note is required")
            if prop.source_index >= strategy.max_picks:
                reasons.append("strategy max picks")
            if db.duplicate_proposed(leg_key(prop.legs), et_day_start_utc(decision_now), variant=variant):
                reasons.append("duplicate proposed today")
            fee_func = partial(phase1_fee, single=len(prop.legs) == 1)
            pr = price(prop.p_joint,[l["market_price"] for l in prop.legs],shrink=cfg.shrink,
                       fee_rate=cfg.combo_fee_rate,min_edge=strategy.min_edge,min_price=strategy.min_combo_price,
                       max_price=strategy.max_combo_price,stake_usd=cfg.stake_usd,fee_func=fee_func)
            if pr.ok and pr.limit_price is not None:
                per_contract = pr.limit_price + fee_func(cfg.combo_fee_rate, pr.limit_price)
                pr.qty = min(pr.qty, math.floor((cfg.stake_usd + 1e-9) / per_contract))
                if pr.qty < 1:
                    pr.ok = False
                    pr.reason = "stake including estimated fees buys zero contracts"
            market_edge = (pr.p_used - pr.indicative_price - fee_func(cfg.combo_fee_rate,pr.indicative_price)) if pr.p_used is not None and pr.indicative_price is not None else None
            watchlist = watchlist_edge(pr,strategy,cfg.combo_fee_rate,fee_func,reasons) is not None
            hypothetical_qty = math.floor(cfg.stake_usd / (pr.indicative_price + fee_func(cfg.combo_fee_rate,pr.indicative_price))) if watchlist else 0
            if watchlist and hypothetical_qty < 1:
                watchlist = False
            if not pr.ok and not watchlist:
                reasons.append("pricer: " + pr.reason)
            tip = min(l["tip_time"] for l in prop.legs)
            expires = None
            if tip - decision_now < timedelta(minutes=max(10,cfg.min_minutes_before_tip)):
                reasons.append("tip-off is less than 10 minutes away")
            if not reasons:
                rr = check(cfg,db,cost_usd=(hypothetical_qty*(pr.indicative_price+fee_func(cfg.combo_fee_rate,pr.indicative_price)) if watchlist else pr.qty*(pr.limit_price + fee_func(cfg.combo_fee_rate,pr.limit_price))),tip_time=tip,now_utc=decision_now,
                           mode=strategy.mode,strategy=strategy.code if strategy.mode == "paper" else None)
                if not rr.ok:
                    reasons.extend("risk: " + x for x in rr.reasons)
            verdict = "; ".join(reasons) if reasons else pr.reason
            db.save_verdict(run_id,prop.source_index,"strategy/pricer/risk",not reasons and not watchlist,("WATCHLIST: " if watchlist else "")+verdict,asdict(pr))
            settings = {**asdict(strategy), "stake_usd":cfg.stake_usd,
                        "max_daily_stake_usd":cfg.max_daily_stake_usd,"max_open_parlays":cfg.max_open_parlays,
                        "daily_loss_stop_usd":cfg.daily_loss_stop_usd,"shrink":cfg.shrink,
                        "combo_fee_rate":cfg.combo_fee_rate}
            fields = dict(mode=strategy.mode,strategy=strategy.code,variant=variant,council_id=original.get("council_id"),spec_version=SPEC_VERSION,model=cfg.picker_model,
                          rules_snapshot=json.dumps(rules),settings_snapshot=json.dumps(settings),
                          game_label=" / ".join(sorted({l["game_label"] for l in prop.legs})),tip_time=tip.isoformat(),
                          model_p_joint=prop.p_joint,market_p_indep=pr.market_p_indep,p_used=pr.p_used,
                          indicative_price=pr.indicative_price,limit_price=pr.limit_price,fee_est=pr.fee_est,
                          edge_est=round(market_edge,4) if market_edge is not None else pr.edge_est,needs_to_hit=(pr.indicative_price+fee_func(cfg.combo_fee_rate,pr.indicative_price))
                          if pr.indicative_price is not None else None,
                          rationale=(prop.rationale+" | Risks: "+prop.risks),stake_usd=cfg.stake_usd,qty=pr.qty,
                          expires_at=expires,status="PRICER_REJECTED" if reasons else "WATCHLIST" if watchlist else "PENDING",
                          status_reason=verdict if reasons else pr.reason if watchlist else None,
                          hypo_qty=hypothetical_qty if watchlist and not reasons else None,
                          hypo_cost_usd=round(hypothetical_qty*(pr.indicative_price+fee_func(cfg.combo_fee_rate,pr.indicative_price)),4) if watchlist and not reasons else None)
            legs=[]
            for l in enriched:
                snap = l["filter"]
                legs.append({**{k:l.get(k) for k in ("market_slug","side","title","model_p","market_price","event_slug",
                                                      "why","player","stat","team")},
                             "line": next((c.line for g,c in idx.values() if c.slug==l["market_slug"] and c.side==l["side"]),None),
                             "filter_snapshot":json.dumps(snap),
                             "injury_status":snap.get("measurements",{}).get("injury_status")})
            total_cap = min(8, max(0, int(os.environ.get("MAX_PICKS_PER_DAY", "8"))))
            pid=db.insert_parlay(run_id,fields,legs,daily_caps=(et_day_start_utc(decision_now),total_cap,strategy.max_picks))
            saved = db.get(pid)
            if saved["status"] == "PRICER_REJECTED" and not reasons:
                reasons.append(saved["status_reason"] or "daily pick cap reached")
                db.save_verdict(run_id, prop.source_index, "strategy/pricer/risk", False, reasons[-1], asdict(pr))
            if reasons:
                summary["rejected"].append(f"#{pid}: {verdict}")
                continue
            if watchlist:
                summary.setdefault("watchlist",[]).append({"id":pid,"edge":round(market_edge,4)})
                continue
            summary["picks"].append({"id":pid,"legs":[l["title"] for l in prop.legs]})
            if tg:
                msg=tg.send(card(db.get(pid),db.legs(pid),mode=strategy.mode),
                            buttons=[[("✅ Approve",f"a:{pid}"),("❌ Decline",f"d:{pid}")]])
                db.update(pid,tg_message_id=msg)
    from .council_passed import materialize_passed
    for entry in result["strategies"].values():
        run_id=entry.get("run_id")
        if run_id is not None:
            materialize_passed(db,run_id)
    return result
