"""Configuration, loaded once from environment variables (.env on the VPS).

Every setting that can move money has a conservative default. Live trading is
off unless LIVE_TRADING=true is set explicitly.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader: KEY=VALUE lines, no expansion, existing env wins."""
    if not path.is_file():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None or v == "":
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


def _float(name: str, default: float) -> float:
    v = os.environ.get(name)
    return float(v) if v not in (None, "") else default


def _int(name: str, default: int) -> int:
    v = os.environ.get(name)
    return int(v) if v not in (None, "") else default


def _str(name: str, default: str = "") -> str:
    return os.environ.get(name, default) or default


# OpenAI-compatible endpoints: chat at {base}/chat/completions, model list at {base}/models
LLM_BASE_URLS = {
    "deepseek": "https://api.deepseek.com",
    "openrouter": "https://openrouter.ai/api/v1",
}


@dataclass(frozen=True)
class Config:
    # --- paths
    base_dir: Path
    db_path: Path
    kill_file: Path

    # --- Polymarket US
    pm_key_id: str
    pm_secret_key: str
    pm_api_base: str
    pm_gateway_base: str
    pm_nba_league_slug: str

    # --- LLM (DeepSeek direct by default; OpenRouter optional)
    llm_provider: str
    deepseek_api_key: str
    openrouter_api_key: str
    picker_model: str
    picker_max_parlays: int

    # --- Telegram (use a NEW bot token, not one another bot already uses)
    telegram_bot_token: str
    telegram_chat_id: str
    telegram_allowed_user_ids: frozenset[int]

    # --- execution mode
    live_trading: bool

    # --- strategy / pricing
    min_legs: int
    max_legs: int
    min_price: float
    max_price: float
    min_edge: float
    shrink: float
    combo_fee_rate: float
    max_slippage: float

    # --- risk
    stake_usd: float
    max_daily_stake_usd: float
    max_open_parlays: int
    daily_loss_stop_usd: float
    approval_ttl_minutes: int
    min_minutes_before_tip: int

    # --- execution timing
    quote_wait_seconds: float
    exec_wait_seconds: float

    # --- research
    research_source: str
    nba_season: str
    nba_timeout: int
    player_log_games: int

    extra: dict = field(default_factory=dict)

    @property
    def llm_base_url(self) -> str:
        return LLM_BASE_URLS.get(self.llm_provider, "")

    @property
    def llm_api_key(self) -> str:
        return self.openrouter_api_key if self.llm_provider == "openrouter" else self.deepseek_api_key

    @property
    def llm_key_name(self) -> str:
        return "OPENROUTER_API_KEY" if self.llm_provider == "openrouter" else "DEEPSEEK_API_KEY"

    @property
    def killed(self) -> bool:
        return self.kill_file.exists()


def load_config(env_file: str | os.PathLike | None = None) -> Config:
    base = Path(os.environ.get("PARLAYBOT_HOME", Path(__file__).resolve().parent.parent))
    _load_dotenv(Path(env_file) if env_file else base / ".env")

    allowed = {
        int(x) for x in _str("TELEGRAM_ALLOWED_USER_IDS").replace(" ", "").split(",") if x
    }

    return Config(
        base_dir=base,
        db_path=Path(_str("PARLAYBOT_DB", str(base / "data" / "parlaybot.db"))),
        kill_file=Path(_str("PARLAYBOT_KILL_FILE", str(base / "KILL"))),
        pm_key_id=_str("POLYMARKET_KEY_ID"),
        pm_secret_key=_str("POLYMARKET_SECRET_KEY"),
        pm_api_base=_str("POLYMARKET_API_BASE", "https://api.polymarket.us"),
        pm_gateway_base=_str("POLYMARKET_GATEWAY_BASE", "https://gateway.polymarket.us"),
        pm_nba_league_slug=_str("POLYMARKET_NBA_LEAGUE_SLUG", "nba"),
        llm_provider=_str("LLM_PROVIDER", "deepseek").strip().lower(),
        deepseek_api_key=_str("DEEPSEEK_API_KEY"),
        openrouter_api_key=_str("OPENROUTER_API_KEY"),
        picker_model=_str("PICKER_MODEL", "deepseek-v4-pro"),
        picker_max_parlays=_int("PICKER_MAX_PARLAYS", 3),
        telegram_bot_token=_str("TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=_str("TELEGRAM_CHAT_ID"),
        telegram_allowed_user_ids=frozenset(allowed),
        live_trading=_bool("LIVE_TRADING", False),
        min_legs=_int("MIN_LEGS", 2),
        max_legs=_int("MAX_LEGS", 3),
        min_price=_float("MIN_PRICE", 0.40),
        max_price=_float("MAX_PRICE", 0.60),
        min_edge=_float("MIN_EDGE", 0.04),
        shrink=_float("SHRINK", 0.5),
        combo_fee_rate=_float("COMBO_FEE_RATE", 0.05),
        max_slippage=_float("MAX_SLIPPAGE", 0.0),
        stake_usd=_float("STAKE_USD", 5.0),
        max_daily_stake_usd=_float("MAX_DAILY_STAKE_USD", 25.0),
        max_open_parlays=_int("MAX_OPEN_PARLAYS", 5),
        daily_loss_stop_usd=_float("DAILY_LOSS_STOP_USD", 25.0),
        approval_ttl_minutes=_int("APPROVAL_TTL_MINUTES", 30),
        min_minutes_before_tip=_int("MIN_MINUTES_BEFORE_TIP", 10),
        quote_wait_seconds=_float("QUOTE_WAIT_SECONDS", 8.0),
        exec_wait_seconds=_float("EXEC_WAIT_SECONDS", 10.0),
        research_source=_str("RESEARCH_SOURCE", "espn").strip().lower(),
        nba_season=_str("NBA_SEASON", "2026-27"),
        nba_timeout=_int("NBA_TIMEOUT", 30),
        player_log_games=_int("PLAYER_LOG_GAMES", 15),
    )


def missing_for(cfg: Config, *, need_pm_auth=False, need_llm=False, need_tg=False) -> list[str]:
    """Names of required settings that are empty. Never returns values."""
    missing = []
    if need_pm_auth:
        if not cfg.pm_key_id:
            missing.append("POLYMARKET_KEY_ID")
        if not cfg.pm_secret_key:
            missing.append("POLYMARKET_SECRET_KEY")
    if need_llm:
        if cfg.llm_provider not in LLM_BASE_URLS:
            missing.append("LLM_PROVIDER (must be deepseek or openrouter)")
        elif not cfg.llm_api_key:
            missing.append(cfg.llm_key_name)
        if not cfg.picker_model:
            missing.append("PICKER_MODEL")
    if need_tg:
        if not cfg.telegram_bot_token:
            missing.append("TELEGRAM_BOT_TOKEN")
        if not cfg.telegram_chat_id:
            missing.append("TELEGRAM_CHAT_ID")
        if not cfg.telegram_allowed_user_ids:
            missing.append("TELEGRAM_ALLOWED_USER_IDS")
    return missing


def set_env_value(path: Path, key: str, value: str) -> None:
    """Set KEY=value in a .env file in place (replace the line or append). Keeps file mode."""
    path = Path(path)
    lines = path.read_text().splitlines() if path.exists() else []
    out, done = [], False
    for line in lines:
        if line.split("=", 1)[0].strip().removeprefix("export ").strip() == key:
            if not done:
                out.append(f"{key}={value}")
                done = True
            continue
        out.append(line)
    if not done:
        out.append(f"{key}={value}")
    path.write_text("\n".join(out) + "\n")
