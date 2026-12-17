"""Rebuild the offline A-share name/code list. No accounts, prices or keys are exported.

Use the local instrument and latest daily tables, optionally supplementing SZ names
with the A-share XLSX from https://www.szse.cn/market/product/stock/list/index.html.
Run from the repository root with the backend Python environment.
"""

import argparse
import json
import re
import unicodedata
from pathlib import Path

import polars as pl

DEST = Path("frontend/src/lib/stocks.json")


def generate(data: Path, szse: Path | None):
    latest = max((data / "kline_daily").glob("date=*/part.parquet"))
    symbols = set(pl.read_parquet(latest, columns=["symbol"])["symbol"])
    active = {s for s in symbols if s and re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", s)}
    names = {}

    def add(symbol, name):
        if not isinstance(name, str) or not name.strip():
            return
        name = "".join(unicodedata.normalize("NFKC", name).split())
        if symbol in names and names[symbol] != name:
            raise ValueError(f"Conflicting stock names for {symbol}")
        names[symbol] = name

    if szse:
        for code, name in pl.read_excel(szse).select("A股代码", "A股简称").iter_rows():
            if re.fullmatch(r"[0-9]{6}", str(code)):
                add(code + ".SZ", name)

    instruments = pl.read_parquet(
        data / "instruments/instruments.parquet", columns=["symbol", "name"]
    )
    for symbol, name in instruments.iter_rows():
        if symbol in active and symbol not in names:
            add(symbol, name)

    missing = active - names.keys()
    if missing or len(active) < 4000:
        raise ValueError(
            f"Incomplete snapshot: {len(active)} symbols, {len(missing)} missing names"
        )
    rows = [json.dumps(pair, ensure_ascii=False) for pair in sorted(names.items())]
    DEST.write_text("[\n  " + ",\n  ".join(rows) + "\n]\n", encoding="utf-8", newline="\n")
    print(f"{len(rows)} stocks, covered {len(active)} symbols for {latest.parent.name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--szse", type=Path)
    args = parser.parse_args()
    generate(args.data, args.szse)
