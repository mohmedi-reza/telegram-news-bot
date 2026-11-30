from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl


def validate_init_data(init_data: str, bot_token: str, *, max_age_sec: int = 86400) -> dict:
    """
    Validate Telegram WebApp initData.
    Returns parsed fields if valid; raises ValueError otherwise.
    """
    if not init_data:
        raise ValueError("initData missing")
    if not bot_token:
        raise ValueError("bot token missing")

    parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = parsed.pop("hash", None)
    if not received_hash:
        raise ValueError("hash missing")

    data_check = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    calc = hmac.new(secret_key, data_check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc, received_hash):
        raise ValueError("invalid initData signature")

    auth_date = int(parsed.get("auth_date") or 0)
    if auth_date and (time.time() - auth_date) > max_age_sec:
        raise ValueError("initData expired")

    user = None
    if parsed.get("user"):
        try:
            user = json.loads(parsed["user"])
        except json.JSONDecodeError:
            user = None
    return {"user": user, "auth_date": auth_date, "raw": parsed}
