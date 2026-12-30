"""Safe accounting of reported model usage; absent data stays unknown."""

def usage_fields(value):
    value = value if isinstance(value, dict) else {}
    def count(v):
        return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None
    prompt = count(value.get("prompt_tokens"))
    completion = count(value.get("completion_tokens"))
    cache = count(value.get("prompt_cache_hit_tokens"))
    if cache is None and isinstance(value.get("prompt_tokens_details"), dict):
        cache = count(value["prompt_tokens_details"].get("cached_tokens"))
    if cache is not None and prompt is not None and cache > prompt:
        cache = None
    return prompt, completion, cache

def estimate_cost(provider, model, prompt, completion, cache):
    # Peak DeepSeek V4 Pro rates are an estimate, not the billing statement.
    if provider != "deepseek" or model != "deepseek-v4-pro" or prompt is None or completion is None or cache is None:
        return None
    return ((prompt-cache)*1.32 + cache*.044 + completion*3.96)/1_000_000
