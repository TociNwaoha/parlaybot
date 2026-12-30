"""Slate run: discover games -> research -> pick -> price -> risk -> Telegram cards."""

from __future__ import annotations

import html
import re
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from functools import partial

from .config import Config
from .db import DB, leg_key
from .markets import attach_prices, build_slate, fetch_event_detail, fetch_nba_events
from .picker import build_prompt, call_llm, parse_proposals
from .llm_budget import BudgetStopped
from .llm_errors import call_with_retry, output_cap
from .pm_client import PolymarketUS
from .pricer import price
from .research import research_game, research_to_prompt
from .research_espn import EspnResearch, blocked_players, norm_name
from .risk import check, et_day_start_utc
from .telegram import Telegram, card


def run_slate(cfg: Config, db: DB, pm: PolymarketUS, tg: Telegram | None,
              now: datetime | None = None, llm=None, research=None) -> dict:
    if llm is None:
        llm = partial(call_llm, base_url=cfg.llm_base_url)
    if research is None:
        if cfg.research_source == "nba_api":
            research = partial(_nba_api_research, cfg=cfg)
        else:
            research = EspnResearch(timeout=cfg.nba_timeout).research
    now = now or datetime.now(timezone.utc)
    mode = "live" if cfg.live_trading else "paper"
    summary = {"mode": mode, "games": 0, "researched": 0, "proposals": 0, "sent": 0,
               "rejected": [], "notes": []}

    def save_without_picker(note, research_data=None):
        run_id = db.new_run(now.date().isoformat(), mode, note)
        db.save_run_inputs(run_id, [], research_data or {}, "", [dict(r) for r in db.active_rules()])

    if cfg.killed:
        summary["notes"].append("kill switch on; skipped")
        save_without_picker("0 games; kill switch on")
        return summary

    games = build_slate(fetch_nba_events(pm, cfg.pm_nba_league_slug), now, cfg.min_minutes_before_tip,
                        detail=lambda slug: fetch_event_detail(pm, slug))
    attach_prices(pm, games)
    games = [g for g in games if g.candidates]
    summary["games"] = len(games)
    if not games:
        summary["notes"].append("no NBA games with priced markets in the window")
        save_without_picker("0 games; no priced markets")
        return _finish(tg, summary)

    research_text, kept, injury_note, all_research = {}, [], {}, {}
    for g in games:
        r = research(g.label, [f"{c.title} {c.outcome}" for c in g.candidates],
                     players=g.players, n_games=cfg.player_log_games)
        all_research[str(len(all_research))] = {"game": g.label,
                                                "text": research_to_prompt(r, cfg.player_log_games)}
        if not r.ok:
            summary["notes"].append(f"skipped {g.label}: {'; '.join(r.errors)}")
            continue
        blocked = blocked_players(r.injuries)
        before = len(g.candidates)
        if not r.injuries_ok:
            # No injury report: player props are too risky; keep moneylines only.
            g.candidates = [c for c in g.candidates if c.kind != "prop"]
            summary["notes"].append(f"{g.label}: no injury report, props dropped")
        else:
            g.candidates = [c for c in g.candidates if not (c.player and norm_name(c.player) in blocked)]
        if len(g.candidates) < before and r.injuries_ok:
            summary["notes"].append(f"{g.label}: removed {before - len(g.candidates)} legs on Out/Doubtful players")
        if not g.candidates:
            continue
        injury_note[g.label] = "injury report checked (ESPN)" if r.injuries_ok else "NO INJURY REPORT"
        kept.append(g)
        research_text[len(kept) - 1] = research_to_prompt(r, cfg.player_log_games)
    summary["researched"] = len(kept)
    if not kept:
        summary["notes"].append("research failed for every game -> no trade")
        save_without_picker(f"{len(games)} games; research failed", all_research)
        return _finish(tg, summary)

    rules = [dict(r) for r in db.active_rules()]
    user, idx = build_prompt(kept, research_text, cfg.picker_max_parlays, cfg.min_legs, cfg.max_legs,
                             [r["text"] for r in rules])
    run_id = db.new_run(now.date().isoformat(), mode, f"{len(games)} games; {len(kept)} researched")
    catalog = []
    for cid, (game, candidate) in idx.items():
        catalog.append({"id": cid, "game": game.label, "tip_time": game.tip_time.isoformat(),
                        "market_slug": candidate.slug, "event_slug": candidate.event_slug,
                        "title": candidate.title, "outcome": candidate.outcome, "side": candidate.side,
                        "kind": candidate.kind, "player": candidate.player, "stat": candidate.stat,
                        "line": candidate.line, "price": candidate.cost})
    research_saved = all_research
    try:
        cap_token=output_cap.set(2500)
        try:
            raw = call_with_retry(llm,cfg,user,db,run_id,"legacy_picker",max_attempts=2)
        finally:
            output_cap.reset(cap_token)
    except BudgetStopped as e:
        db.save_run_inputs(run_id, catalog, research_saved, "", rules)
        db.conn.execute("UPDATE runs SET notes=? WHERE id=?",("BUDGET_STOPPED: "+str(e),run_id))
        summary["notes"].append("BUDGET_STOPPED: "+str(e))
        if tg:
            try: tg.send("Parlaybot budget stopped: "+str(e))
            except Exception: db.audit(None,"budget_alert_failed",{"run_id":run_id})
        return _finish(tg, summary)
    except Exception as e:
        db.save_run_inputs(run_id, catalog, research_saved, "", rules)
        summary["notes"].append(f"picker failed: {e} -> no trade")
        return _finish(tg, summary)
    db.save_run_inputs(run_id, catalog, research_saved, raw, rules)
    proposals, problems = parse_proposals(raw, idx, cfg.min_legs, cfg.max_legs)
    summary["proposals"] = len(proposals)
    summary["rejected"].extend(problems)
    db.audit(None, "picker_raw", raw)
    for problem in problems:
        match = re.match(r"parlay (\d+):", problem)
        if match:
            db.save_verdict(run_id, int(match.group(1)), "validation", False, problem)
    day0 = et_day_start_utc(now)

    for prop in proposals:
        key = leg_key(prop.legs)
        if db.duplicate_exists(key, day0):
            summary["rejected"].append("duplicate of a parlay already proposed today")
            db.save_verdict(run_id, prop.source_index, "duplicate", False,
                            "duplicate of a parlay already proposed today")
            continue
        pr = price(prop.p_joint, [l["market_price"] for l in prop.legs], shrink=cfg.shrink,
                   fee_rate=cfg.combo_fee_rate, min_edge=cfg.min_edge, min_price=cfg.min_price,
                   max_price=cfg.max_price, stake_usd=cfg.stake_usd)
        first_tip = min(l["tip_time"] for l in prop.legs)
        expires = None
        fields = dict(
            mode=mode, game_label=" / ".join(sorted({l["game_label"] for l in prop.legs})),
            tip_time=first_tip.isoformat(), model_p_joint=prop.p_joint,
            market_p_indep=pr.market_p_indep, p_used=pr.p_used,
            indicative_price=pr.indicative_price, limit_price=pr.limit_price, fee_est=pr.fee_est,
            edge_est=pr.edge_est,
            rationale=(prop.rationale + (" | Risks: " + prop.risks if prop.risks else "")
                       + " | " + "; ".join(sorted({injury_note.get(l["game_label"], "?") for l in prop.legs}))),
            stake_usd=cfg.stake_usd, qty=pr.qty, expires_at=expires,
        )
        legs = [{k: l[k] for k in ("market_slug", "side", "title", "model_p", "market_price", "event_slug")}
                for l in prop.legs]

        if not pr.ok:
            db.save_verdict(run_id, prop.source_index, "pricer", False, pr.reason, asdict(pr))
            db.insert_parlay(run_id, {**fields, "status": "PRICER_REJECTED", "status_reason": pr.reason}, legs)
            summary["rejected"].append(f"pricer: {pr.reason}")
            continue
        rr = check(cfg, db, cost_usd=pr.qty * pr.limit_price, tip_time=first_tip, now_utc=now)
        if not rr.ok:
            db.save_verdict(run_id, prop.source_index, "risk", False, "; ".join(rr.reasons), asdict(pr))
            db.insert_parlay(run_id, {**fields, "status": "PRICER_REJECTED",
                                      "status_reason": "risk: " + "; ".join(rr.reasons)}, legs)
            summary["rejected"].append("risk: " + "; ".join(rr.reasons))
            continue

        db.save_verdict(run_id, prop.source_index, "pricer", True, pr.reason, asdict(pr))
        pid = db.insert_parlay(run_id, {**fields, "status": "PENDING"}, legs)
        if tg:
            msg_id = tg.send(card(db.get(pid), db.legs(pid), mode=mode),
                             buttons=[[("✅ Approve", f"a:{pid}"), ("❌ Decline", f"d:{pid}")]])
            db.update(pid, tg_message_id=msg_id)
        summary["sent"] += 1

    return _finish(tg, summary)


def _finish(tg: Telegram | None, s: dict) -> dict:
    if tg:
        lines = [f"🏀 Slate ({s['mode']}): {s['games']} games, {s['researched']} researched, "
                 f"{s['proposals']} proposed, {s['sent']} sent for approval."]
        if s["sent"] == 0:
            lines.append("No trade today.")
        for r in s["rejected"][:8]:
            lines.append(f"· {html.escape(r)}")
        for n in s["notes"][:5]:
            lines.append(f"· {html.escape(n)}")
        try:
            tg.send("\n".join(lines))
        except Exception:
            pass
    return s


def _nba_api_research(label, texts, *, players=None, n_games=15, cfg=None):
    return research_game(label, texts, cfg.nba_season, n_games, cfg.nba_timeout)
