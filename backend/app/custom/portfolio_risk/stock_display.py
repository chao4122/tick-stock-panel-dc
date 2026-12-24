"""Stock labels for mobile portfolio notifications."""

import json
import re
from functools import cache

from app.config import _RESOURCE_ROOT

_STOCK_DIRECTORY = _RESOURCE_ROOT / "frontend" / "src" / "lib" / "stocks.json"
_CODE = re.compile(r"(?:(?:SH|SZ|BJ)\.?)?\d{6}(?:\.(?:SH|SZ|BJ))?", re.IGNORECASE)
_PLACEHOLDERS = {"未知", "暂无", "名称待同步", "null", "undefined"}


@cache
def _stock_names() -> dict[str, str]:
    try:
        return dict(json.loads(_STOCK_DIRECTORY.read_text(encoding="utf-8")))
    except (OSError, TypeError, ValueError):
        return {}


def stock_name(symbol: str, name: str | None = None) -> str:
    name = (name or "").strip()
    if not name.strip("-—") or name.lower() in _PLACEHOLDERS or _CODE.fullmatch(name):
        return _stock_names().get(symbol, "")
    return name


def stock_label(symbol: str, name: str | None = None) -> str:
    name = stock_name(symbol, name)
    return f"{name} · {symbol}" if name else symbol
