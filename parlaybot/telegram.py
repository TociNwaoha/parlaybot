"""Minimal Telegram Bot API client (long polling, no framework).

Use a NEW bot token from @BotFather for this. Two processes long-polling the
same token steal each other's updates, so sharing a token with another
bot would break one of them.
"""

from __future__ import annotations

import html
from datetime import datetime
from zoneinfo import ZoneInfo
from .links import event_url

import requests

ET = ZoneInfo("America/New_York")


class Telegram:
    def __init__(self, token: str, chat_id: str, allowed_user_ids: frozenset[int],
                 session: requests.Session | None = None):
        self.base = f"https://api.telegram.org/bot{token}"
        self.chat_id = chat_id
        self.allowed = allowed_user_ids
        self.http = session or requests.Session()
        self.offset = 0

    def _post(self, method: str, payload: dict, timeout: float) -> dict:
        # Request errors embed the URL, which contains the bot token. Never let that reach logs.
        try:
            r = self.http.post(f"{self.base}/{method}", json=payload, timeout=timeout)
            data = r.json()
        except (requests.RequestException, ValueError) as e:
            raise RuntimeError(f"telegram {method}: {type(e).__name__}") from None
        if not data.get("ok"):
            raise RuntimeError(f"telegram {method}: {data.get('description')}")
        return data

    def _call(self, method: str, timeout: float = 20, **payload):
        return self._post(method, payload, timeout)["result"]

    def send(self, text: str, buttons: list[list[tuple[str, str]]] | None = None) -> int:
        payload = {"chat_id": self.chat_id, "text": text, "parse_mode": "HTML",
                   "disable_web_page_preview": True}
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": [
                [{"text": t, "callback_data": d} for t, d in row] for row in buttons]}
        return self._call("sendMessage", **payload)["message_id"]

    def edit(self, message_id: int, text: str) -> None:
        try:
            self._call("editMessageText", chat_id=self.chat_id, message_id=message_id,
                       text=text, parse_mode="HTML", disable_web_page_preview=True)
        except RuntimeError:
            pass  # "message is not modified" etc. are harmless

    def answer(self, callback_id: str, text: str = "") -> None:
        try:
            self._call("answerCallbackQuery", callback_query_id=callback_id, text=text[:190])
        except RuntimeError:
            pass

    def poll(self, timeout: int = 25) -> list[dict]:
        res = self._post("getUpdates", {"offset": self.offset, "timeout": timeout,
                                        "allowed_updates": ["message", "callback_query"]},
                         timeout + 10)["result"]
        if res:
            self.offset = res[-1]["update_id"] + 1
        return res

    def is_authorized(self, update: dict) -> bool:
        obj = update.get("callback_query") or update.get("message") or {}
        user = (obj.get("from") or {}).get("id")
        chat = ((obj.get("message") or obj).get("chat") or {}).get("id")
        return user in self.allowed and str(chat) == str(self.chat_id)


def parse_callback(data: str) -> tuple[str, int] | None:
    """'a:12' -> ('approve', 12); 'd:12' -> ('decline', 12)."""
    try:
        kind, pid = data.split(":", 1)
        return {"a": "approve", "d": "decline"}[kind], int(pid)
    except (ValueError, KeyError):
        return None


def _t(dt: datetime | str | None) -> str:
    if dt is None:
        return "?"
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt)
    return dt.astimezone(ET).strftime("%a %-I:%M %p ET")


def card(p, legs, *, mode: str, research_ok: bool = True) -> str:
    e = html.escape
    lines = [f"<b>Parlay #{p['id']}</b> · {'🔴 LIVE' if mode == 'live' else '📝 PAPER'}"]
    if "strategy" in p.keys() and p["strategy"]:
        lines[0] += f" · Strategy {e(p['strategy'])}"
        if 'variant' in p.keys() and p['variant'] == 'council':
            lines[0] += "-council"
    if mode == "paper":
        lines.append("PAPER - approving does not place a bet on Polymarket.")
    for l in legs:
        mp = l["market_price"]
        lines.append(f"• {e(l['title'] or l['market_slug'])}\n"
                     f"   model {l['model_p']:.0%} · market {mp:.0%}" if mp is not None
                     else f"• {e(l['title'] or l['market_slug'])}\n   model {l['model_p']:.0%}")
        url = event_url(l["event_slug"] if "event_slug" in l.keys() else None)
        if url:
            lines.append(f'   <a href="{e(url, quote=True)}">Open on Polymarket</a>')
        status = l["injury_status"] if "injury_status" in l.keys() else None
        if status and any(x in status.lower() for x in ("questionable", "day-to-day", "game time")):
            lines.append(f"   🟨 Injury risk: {e(status)}")
        if "filter_snapshot" in l.keys() and l["filter_snapshot"]:
            try:
                import json
                metrics = json.loads(l["filter_snapshot"]).get("measurements", {})
                if metrics.get("hits_l10") is not None:
                    lines.append(f"   Recent hits: {int(metrics['hits_l10'])}/10 · {int(metrics['hits_l15'])}/15")
            except (ValueError, TypeError, KeyError):
                pass
    lines += [
        "",
        f"Joint: model {p['model_p_joint']:.0%} · independent {p['market_p_indep']:.0%} "
        f"· used {p['p_used']:.0%}",
        f"Indicative price {p['indicative_price']:.2f} (≈{1 / p['indicative_price']:.2f}x) · "
        f"<b>max pay {p['limit_price']:.2f}</b>",
        (f"Est. edge {p['edge_est']:+.1%} after est. fee · up to ${p['stake_usd']:.2f} cash; "
         "quantity depends on quote" if mode == 'live' and 'strategy' in p.keys() and p['strategy'] == 'A'
         else f"Est. edge {p['edge_est']:+.1%} after est. fee · {p['qty']} contracts ≈ ${p['qty'] * p['limit_price']:.2f}"),
        f"Needs to hit {((p['needs_to_hit'] if 'needs_to_hit' in p.keys() and p['needs_to_hit'] is not None else p['indicative_price'] + (p['fee_est'] or 0))):.1%} to profit · picker says {p['model_p_joint']:.1%}",
        f"First scheduled tip {_t(p['tip_time'])} · approve until the first game starts",
        "",
        f"<i>{e(p['rationale'] or '')}</i>",
        "",
        "⚠️ Injury reports lag late scratches — glance before approving.",
        "⚠️ Price is an estimate; the real combo quote comes after you approve and "
        "is rejected if above max pay.",
    ]
    if not research_ok:
        lines.append("⚠️ Research incomplete for this slate.")
    return "\n".join(lines)
