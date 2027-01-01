"""SQLite store. Every parlay is a row with a status; status changes are atomic
compare-and-set so a double-tapped Telegram button can never execute twice.

Status lifecycle:
  PRICER_REJECTED                       (never shown to you; logged for calibration)
  PENDING -> DECLINED | EXPIRED
  PENDING -> APPROVED -> EXECUTING -> FILLED | NO_FILL | FAILED | UNKNOWN
  FILLED  -> SETTLED                    (outcome WON / LOST / VOID)
  PRACTICE -> SETTLED                   (daily and generated picks; see daily_picks.py)
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY,
  created_at TEXT NOT NULL,
  slate_date TEXT NOT NULL,
  mode TEXT NOT NULL,
  notes TEXT
);
CREATE TABLE IF NOT EXISTS parlays (
  id INTEGER PRIMARY KEY,
  run_id INTEGER REFERENCES runs(id),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  mode TEXT NOT NULL,                 -- paper | live
  game_label TEXT,
  tip_time TEXT,                      -- ISO UTC
  model_p_joint REAL,                 -- picker's joint probability
  market_p_indep REAL,                -- product of leg prices (independence)
  p_used REAL,                        -- shrunk probability used for pricing
  indicative_price REAL,              -- best estimate of combo price before RFQ
  limit_price REAL,                   -- max price we will pay
  fee_est REAL,
  edge_est REAL,
  rationale TEXT,
  status TEXT NOT NULL,
  status_reason TEXT,
  stake_usd REAL,
  qty INTEGER,
  expires_at TEXT,
  tg_message_id INTEGER,
  approved_by INTEGER,
  approved_at TEXT,
  combo_symbol TEXT,
  rfq_id TEXT,
  quote_id TEXT,
  quoted_price REAL,
  fill_price REAL,
  fill_qty REAL,
  cost_usd REAL,
  outcome TEXT,                       -- WON | LOST | VOID
  payout_usd REAL,
  pnl_usd REAL,
  settled_at TEXT
);
CREATE INDEX IF NOT EXISTS parlays_status ON parlays(status);
CREATE TABLE IF NOT EXISTS legs (
  id INTEGER PRIMARY KEY,
  parlay_id INTEGER NOT NULL REFERENCES parlays(id),
  idx INTEGER NOT NULL,
  market_slug TEXT NOT NULL,
  side TEXT NOT NULL,                 -- SIDE_BUY (yes) | SIDE_SELL (no)
  title TEXT,
  model_p REAL,
  market_price REAL,
  settlement REAL                     -- raw YES result in [0,1]; NULL until known
);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY,
  parlay_id INTEGER,
  at TEXT NOT NULL,
  kind TEXT NOT NULL,
  detail TEXT
);
CREATE TABLE IF NOT EXISTS run_inputs (
  run_id INTEGER PRIMARY KEY REFERENCES runs(id),
  catalog TEXT, research TEXT, picker_raw TEXT, rules TEXT
);
CREATE TABLE IF NOT EXISTS rules (
  id INTEGER PRIMARY KEY, text TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS run_verdicts (
  run_id INTEGER NOT NULL REFERENCES runs(id), proposal_index INTEGER NOT NULL,
  stage TEXT NOT NULL, passed INTEGER NOT NULL, reason TEXT NOT NULL, details TEXT,
  PRIMARY KEY(run_id, proposal_index)
);
CREATE TABLE IF NOT EXISTS strategy_leg_filters (
  id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES runs(id), strategy TEXT NOT NULL,
  event_slug TEXT, market_slug TEXT NOT NULL, side TEXT NOT NULL, passed INTEGER NOT NULL,
  details TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS leg_board_snapshots (
  id INTEGER PRIMARY KEY, slate_date TEXT NOT NULL, batch_id TEXT NOT NULL, event_slug TEXT, market_slug TEXT NOT NULL,
  side TEXT NOT NULL, details TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS leg_board_date ON leg_board_snapshots(slate_date);
CREATE TABLE IF NOT EXISTS agent_outputs (
  id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES runs(id), agent TEXT NOT NULL,
  attempt INTEGER NOT NULL, file_hash TEXT NOT NULL, raw TEXT NOT NULL, error TEXT
);
CREATE TABLE IF NOT EXISTS llm_errors (
  id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, agent TEXT NOT NULL, attempt INTEGER NOT NULL,
  error_type TEXT NOT NULL, message TEXT NOT NULL, http_status INTEGER, response_body TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS injury_snapshots (
  snapshot_date TEXT PRIMARY KEY, observed_at TEXT NOT NULL, injuries TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evaluated_legs (
  id INTEGER PRIMARY KEY, run_id INTEGER, observed_at TEXT NOT NULL, event_slug TEXT, market_slug TEXT NOT NULL,
  side TEXT NOT NULL, tip_time TEXT NOT NULL, player TEXT, athlete_id INTEGER, team TEXT, stat TEXT, line REAL,
  line_inclusive INTEGER NOT NULL DEFAULT 0, price REAL, tier TEXT, top2_blocked INTEGER NOT NULL DEFAULT 0,
  actual REAL, margin REAL, hit INTEGER, exchange_settlement REAL, settled_at TEXT, attempts INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS evaluated_legs_pending ON evaluated_legs(settled_at,tip_time);
CREATE TABLE IF NOT EXISTS llm_usage (
  id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, agent TEXT NOT NULL,
  created_at TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
  prompt_tokens INTEGER, completion_tokens INTEGER, cache_hit_tokens INTEGER,
  estimated_usd REAL
);
CREATE TABLE IF NOT EXISTS llm_reasoning_usage (
  usage_id INTEGER PRIMARY KEY REFERENCES llm_usage(id), reasoning_tokens INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS llm_usage_http (
  usage_id INTEGER PRIMARY KEY REFERENCES llm_usage(id), http_status INTEGER
);
CREATE TABLE IF NOT EXISTS llm_budget_reservations (
  id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, agent TEXT NOT NULL,
  created_at TEXT NOT NULL, accounted_tokens INTEGER NOT NULL, complete INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS manual_bets (
  parlay_id INTEGER PRIMARY KEY REFERENCES parlays(id),
  proposal_id INTEGER NOT NULL REFERENCES parlays(id),
  source TEXT NOT NULL CHECK(source='manual'),
  stake REAL NOT NULL,
  created_at TEXT NOT NULL,
  nonce TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS season_scores (
  slug TEXT PRIMARY KEY, tip TEXT NOT NULL, away TEXT NOT NULL, home TEXT NOT NULL,
  away_points INTEGER NOT NULL, home_points INTEGER NOT NULL
);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DB:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        columns = {r[1] for r in self.conn.execute("PRAGMA table_info(legs)")}
        if "event_slug" not in columns:
            try:
                self.conn.execute("ALTER TABLE legs ADD COLUMN event_slug TEXT")
            except sqlite3.OperationalError as exc:
                if "duplicate column name" not in str(exc).lower():
                    raise
        for table, additions in {
            "runs": {"strategy": "TEXT", "spec_version": "INTEGER", "playbook_hash": "TEXT", "variant": "TEXT"},
            "parlays": {"strategy": "TEXT", "spec_version": "INTEGER", "model": "TEXT",
                        "rules_snapshot": "TEXT", "settings_snapshot": "TEXT", "needs_to_hit": "REAL", "variant": "TEXT", "council_id": "TEXT", "hypo_cost_usd": "REAL", "hypo_qty": "INTEGER", "hypo_pnl_usd": "REAL"},
            "legs": {"filter_snapshot": "TEXT", "why": "TEXT", "player": "TEXT", "stat": "TEXT",
                     "line": "REAL", "team": "TEXT", "injury_status": "TEXT", "actual_stat": "REAL", "stat_margin": "REAL"},
        }.items():
            existing = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            for name, kind in additions.items():
                if name not in existing:
                    try:
                        self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
                    except sqlite3.OperationalError as exc:
                        if "duplicate column name" not in str(exc).lower():
                            raise

    @contextmanager
    def tx(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
            self.conn.execute("COMMIT")
        except Exception:
            self.conn.execute("ROLLBACK")
            raise

    # ---------- audit
    def audit(self, parlay_id: int | None, kind: str, detail) -> None:
        if not isinstance(detail, str):
            detail = json.dumps(detail, default=str)[:4000]
        self.conn.execute(
            "INSERT INTO audit(parlay_id, at, kind, detail) VALUES (?,?,?,?)",
            (parlay_id, utcnow(), kind, detail),
        )

    # ---------- runs
    def new_run(self, slate_date: str, mode: str, notes: str = "") -> int:
        cur = self.conn.execute(
            "INSERT INTO runs(created_at, slate_date, mode, notes) VALUES (?,?,?,?)",
            (utcnow(), slate_date, mode, notes),
        )
        return cur.lastrowid

    def save_run_inputs(self, run_id, catalog, research, picker_raw, rules):
        self.conn.execute("INSERT INTO run_inputs(run_id,catalog,research,picker_raw,rules) VALUES (?,?,?,?,?)",
                          (run_id, json.dumps(catalog, default=str), json.dumps(research, default=str),
                           picker_raw, json.dumps(rules, default=str)))

    def active_rules(self):
        return self.conn.execute("SELECT id,text,created_at FROM rules WHERE active=1 ORDER BY id").fetchall()

    def add_rule(self, text):
        return self.conn.execute("INSERT INTO rules(text,active,created_at) VALUES (?,1,?)", (text, utcnow())).lastrowid

    def deactivate_rule(self, rule_id):
        return self.conn.execute("UPDATE rules SET active=0 WHERE id=? AND active=1", (rule_id,)).rowcount == 1

    def save_verdict(self, run_id, index, stage, passed, reason, details=None):
        self.conn.execute("INSERT OR REPLACE INTO run_verdicts VALUES (?,?,?,?,?,?)",
                          (run_id, index, stage, int(passed), reason, json.dumps(details or {})))

    def save_leg_filter(self, run_id, strategy, candidate, result):
        self.conn.execute("INSERT INTO strategy_leg_filters(run_id,strategy,event_slug,market_slug,side,passed,details) "
                          "VALUES(?,?,?,?,?,?,?)", (run_id, strategy, candidate.event_slug, candidate.slug,
                                                    candidate.side, int(result['passed']), json.dumps(result)))

    def save_board_rows(self, day, rows):
        batch_id = uuid.uuid4().hex
        with self.tx() as conn:
            conn.executemany("INSERT INTO leg_board_snapshots(slate_date,batch_id,event_slug,market_slug,side,details) VALUES(?,?,?,?,?,?)",
                             [(day,batch_id,r.get("event_slug"),r["market_slug"],r["side"],json.dumps(r["report"])) for r in rows])

    def save_agent_output(self, run_id, agent, attempt, file_hash, raw, error=None):
        self.conn.execute("INSERT INTO agent_outputs(run_id,agent,attempt,file_hash,raw,error) VALUES(?,?,?,?,?,?)",
                          (run_id,agent,attempt,file_hash,raw,error))

    def save_llm_error(self, run_id, agent, attempt, info):
        self.conn.execute("INSERT INTO llm_errors(run_id,agent,attempt,error_type,message,http_status,response_body,created_at) VALUES(?,?,?,?,?,?,?,?)", (run_id,agent,attempt,info['error_type'],info['message'],info['http_status'],info['body'],utcnow()))

    def save_llm_usage(self, run_id, agent, provider, model, usage, http_status=None):
        from .llm_usage import usage_fields, estimate_cost
        prompt, completion, cache = usage_fields(usage)
        cost = estimate_cost(provider, model, prompt, completion, cache)
        cur=self.conn.execute("INSERT INTO llm_usage(run_id,agent,created_at,provider,model,prompt_tokens,completion_tokens,cache_hit_tokens,estimated_usd) VALUES(?,?,?,?,?,?,?,?,?)",
                          (run_id, agent, utcnow(), provider, model, prompt, completion, cache, cost))
        if http_status is not None:
            self.conn.execute("INSERT INTO llm_usage_http(usage_id,http_status) VALUES (?,?)",(cur.lastrowid,http_status))
        details=usage.get("completion_tokens_details") if isinstance(usage,dict) else None
        reasoning=details.get("reasoning_tokens") if isinstance(details,dict) else None
        if isinstance(reasoning,int) and not isinstance(reasoning,bool) and reasoning>=0:
            self.conn.execute("INSERT INTO llm_reasoning_usage(usage_id,reasoning_tokens) VALUES (?,?)",(cur.lastrowid,reasoning))

    def save_injury_snapshot(self, day, injuries):
        self.conn.execute("INSERT INTO injury_snapshots(snapshot_date,observed_at,injuries) VALUES(?,?,?) ON CONFLICT(snapshot_date) DO UPDATE SET observed_at=excluded.observed_at,injuries=excluded.injuries", (day,utcnow(),json.dumps(injuries)))

    def previous_injury_snapshots(self, day):
        rows=self.conn.execute("SELECT injuries FROM injury_snapshots WHERE snapshot_date<? ORDER BY snapshot_date DESC LIMIT 3",(day,)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def save_evaluated_legs(self, run_id, rows):
        with self.tx() as c:
            c.executemany("INSERT INTO evaluated_legs(run_id,observed_at,event_slug,market_slug,side,tip_time,player,athlete_id,team,stat,line,line_inclusive,price,tier,top2_blocked) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(run_id,utcnow(),r.get('event_slug'),r['market_slug'],r['side'],r['tip'],r.get('player'),r.get('athlete_id'),r.get('team'),r.get('stat'),r.get('line'),int(r.get('line_inclusive',False)),r.get('price'),r.get('color'),int(not r.get('checks',{}).get('top_two_stat',True))) for r in rows if r.get('stat')])

    def phase1_guard_enabled(self):
        row = self.conn.execute("SELECT value FROM app_meta WHERE key='phase1_guard'").fetchone()
        return bool(row and row[0] == '1')

    # ---------- parlays
    def insert_parlay(self, run_id: int, fields: dict, legs: list[dict], *, daily_caps=None) -> int:
        now = utcnow()
        row = {"run_id": run_id, "created_at": now, "updated_at": now, **fields}
        if daily_caps:
            row.setdefault("status_reason", None)
        cols = ",".join(row)
        qs = ",".join("?" for _ in row)
        with self.tx() as c:
            if daily_caps and row.get("status") in ("PENDING", "WATCHLIST"):
                since, total_cap, strategy_cap = daily_caps
                counts = c.execute("SELECT COUNT(*), COALESCE(SUM(strategy=?),0) FROM parlays WHERE created_at>=? AND status NOT IN ('PRICER_REJECTED','WATCHLIST') AND mode IN ('live','paper') AND COALESCE(variant,'single')=?", (row.get("strategy"), since, row.get("variant") or 'single')).fetchone()
                if counts[0] >= total_cap or counts[1] >= strategy_cap:
                    row["status"] = "PRICER_REJECTED"
                    row["status_reason"] = "daily pick cap reached"
                if row["status"] in ("PENDING", "WATCHLIST"):
                    key = leg_key(legs)
                    duplicates = c.execute("SELECT GROUP_CONCAT(l.market_slug || ':' || l.side, '|') AS k FROM parlays p JOIN legs l ON l.parlay_id=p.id WHERE p.created_at>=? AND COALESCE(p.variant,'single')=? GROUP BY p.id", (since,row.get("variant") or 'single')).fetchall()
                    if any(_norm_key(existing['k']) == key for existing in duplicates):
                        row["status"], row["status_reason"] = "PRICER_REJECTED", "duplicate proposed today"
                if row["status"] in ("PENDING", "WATCHLIST"):
                    for leg in legs:
                        if leg.get("stat") is not None:
                            continue
                        team = leg.get("team")
                        if not team:
                            row["status"], row["status_reason"] = "PRICER_REJECTED", "moneyline team unknown"
                            break
                        found = c.execute("SELECT 1 FROM legs l JOIN parlays p ON p.id=l.parlay_id WHERE p.created_at>=? AND p.status != 'PRICER_REJECTED' AND COALESCE(p.variant,'single')=? AND l.stat IS NULL AND lower(l.team)=lower(?) LIMIT 1", (since,row.get("variant") or 'single',team)).fetchone()
                        if found:
                            row["status"], row["status_reason"] = "PRICER_REJECTED", "team moneyline already used today"
                            break
            pid = c.execute(f"INSERT INTO parlays({cols}) VALUES ({qs})", list(row.values())).lastrowid
            for i, leg in enumerate(legs):
                c.execute(
                    "INSERT INTO legs(parlay_id,idx,market_slug,side,title,model_p,market_price,event_slug,"
                    "filter_snapshot,why,player,stat,line,team,injury_status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (pid, i, leg["market_slug"], leg["side"], leg.get("title"),
                     leg.get("model_p"), leg.get("market_price"), leg.get("event_slug"),
                     leg.get("filter_snapshot"), leg.get("why"), leg.get("player"), leg.get("stat"),
                     leg.get("line"), leg.get("team"), leg.get("injury_status")),
                )
        return pid

    def get(self, pid: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM parlays WHERE id=?", (pid,)).fetchone()

    def legs(self, pid: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM legs WHERE parlay_id=? ORDER BY idx", (pid,)
        ).fetchall()

    def transition(self, pid: int, from_states: Iterable[str], to_state: str,
                   reason: str | None = None, **fields) -> bool:
        """Atomic compare-and-set. Returns False if the parlay was not in from_states."""
        from_states = list(from_states)
        sets = {"status": to_state, "updated_at": utcnow(), **fields}
        if reason is not None:
            sets["status_reason"] = reason
        assign = ",".join(f"{k}=?" for k in sets)
        marks = ",".join("?" for _ in from_states)
        cur = self.conn.execute(
            f"UPDATE parlays SET {assign} WHERE id=? AND status IN ({marks})",
            [*sets.values(), pid, *from_states],
        )
        ok = cur.rowcount == 1
        self.audit(pid, "transition", {"to": to_state, "from": from_states, "ok": ok, "reason": reason})
        return ok

    def update(self, pid: int, **fields) -> None:
        fields["updated_at"] = utcnow()
        assign = ",".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE parlays SET {assign} WHERE id=?", [*fields.values(), pid])

    def set_leg_settlement(self, leg_id: int, value: float) -> None:
        self.conn.execute("UPDATE legs SET settlement=? WHERE id=?", (value, leg_id))

    def by_status(self, *statuses: str) -> list[sqlite3.Row]:
        marks = ",".join("?" for _ in statuses)
        return self.conn.execute(
            f"SELECT * FROM parlays WHERE status IN ({marks}) ORDER BY id", statuses
        ).fetchall()

    # ---------- risk aggregates (UTC day; ET-day boundary handled by caller if needed)
    def stake_since(self, since_iso: str, mode: str | None = None, strategy: str | None = None) -> float:
        extra = (" AND mode=?" if mode else "") + (" AND strategy=?" if strategy else "")
        r = self.conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN mode='live' AND strategy='A' "
            "THEN MAX(COALESCE(cost_usd,0),COALESCE(stake_usd,0)) ELSE COALESCE(cost_usd, stake_usd) END),0) FROM parlays "
            "WHERE approved_at >= ? AND status IN ('APPROVED','EXECUTING','FILLED','SETTLED','UNKNOWN')" + extra,
            [since_iso] + ([mode] if mode else []) + ([strategy] if strategy else []),
        ).fetchone()[0]
        return float(r or 0)

    def realized_pnl_since(self, since_iso: str, mode: str | None = None, strategy: str | None = None) -> float:
        extra = (" AND mode=?" if mode else "") + (" AND strategy=?" if strategy else "")
        r = self.conn.execute(
            "SELECT COALESCE(SUM(pnl_usd),0) FROM parlays WHERE settled_at >= ?" + extra,
            [since_iso] + ([mode] if mode else []) + ([strategy] if strategy else [])
        ).fetchone()[0]
        return float(r or 0)

    def open_count(self, mode: str | None = None, strategy: str | None = None) -> int:
        extra = (" AND mode=?" if mode else "") + (" AND strategy=?" if strategy else "")
        return self.conn.execute(
            "SELECT COUNT(*) FROM parlays WHERE status IN ('APPROVED','EXECUTING','FILLED','UNKNOWN')" + extra,
            ([mode] if mode else []) + ([strategy] if strategy else [])
        ).fetchone()[0]

    def duplicate_exists(self, leg_key: str, since_iso: str) -> bool:
        """Same set of legs already proposed today (any status but PRICER_REJECTED)."""
        rows = self.conn.execute(
            "SELECT p.id, GROUP_CONCAT(l.market_slug || ':' || l.side, '|') AS k FROM parlays p "
            "JOIN legs l ON l.parlay_id=p.id WHERE p.created_at >= ? AND p.status != 'PRICER_REJECTED' "
            "GROUP BY p.id", (since_iso,),
        ).fetchall()
        return any(_norm_key(r["k"]) == leg_key for r in rows)

    def duplicate_proposed(self, key: str, since_iso: str, variant=None) -> bool:
        extra = " AND COALESCE(p.variant,'single')=?" if variant else ""
        rows = self.conn.execute(
            "SELECT GROUP_CONCAT(l.market_slug || ':' || l.side, '|') AS k FROM parlays p "
            "JOIN legs l ON l.parlay_id=p.id WHERE p.created_at >= ?" + extra + " GROUP BY p.id", [since_iso] + ([variant] if variant else []))
        return any(_norm_key(row['k']) == key for row in rows)


def _norm_key(k: str | None) -> str:
    return "|".join(sorted((k or "").split("|")))


def leg_key(legs: list[dict]) -> str:
    return "|".join(sorted(f"{l['market_slug']}:{l['side']}" for l in legs))
