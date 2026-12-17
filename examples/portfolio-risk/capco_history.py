"""Import published CAPCO industry snapshots into a separate TSP ext_data table.

Use a Python with pypdfium2 for --extract, then backend Python with --load.
All download links, publication dates and file fingerprints are pinned.
"""

import argparse
import hashlib
import json
import re
import sys
from datetime import date
from pathlib import Path
from urllib.request import urlopen

TABLE = "ext_capco_swing"
SOURCES = [
    [
        "2025-09-30",
        "https://sp.capco.org.cn:82/file/202603/hangyefenlei/2025shangban/hangyefenleigupiaodaima.pdf",
        "b622b76b96d59611db36b01888cf6afd8cd711c5753a19ab8547e74bb0bb8228",
        5413,
    ],
    [
        "2026-04-03",
        "https://sp.capco.org.cn:82/file/202604/hangyefenlei/2025xiaban/2025xiabangupiaodaima.pdf",
        "b1d0140572b20de11cd62ca478edb4da6e229928b216116df6345b3c2e461f58",
        5463,
    ],
    [
        "2026-09-30",
        "https://sp.capco.org.cn:82/file/202609/gwfile/2026shangbangupiaodaima.pdf",
        "1f1862ae2199a82a3a35c62f16a7d576120bca97f3de608989c8897df9b6c8a6",
        5521,
    ],
]


def extract(cache):
    import pypdfium2 as pdf

    cache.mkdir(parents=True, exist_ok=True)
    for published, url, expected, _ in SOURCES:
        with urlopen(url, timeout=45) as response:
            raw = response.read()
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("PDF fingerprint mismatch")
        doc = pdf.PdfDocument(raw)
        pages = []
        for i in range(len(doc)):
            page = doc[i]
            text = page.get_textpage()
            pages.append(text.get_text_bounded())
            text.close()
            page.close()
        doc.close()
        target = cache / (published + ".json")
        with target.open("x", encoding="utf8") as out:
            json.dump(
                dict(sha256=expected, published=published, pages=pages), out, ensure_ascii=False
            )


def parse(text, count):
    parts = re.split(r"(?m)^(\d{6})(?!\d)", text)[1:]
    if len(parts) != 2 * count:
        raise ValueError("Unexpected number of rows")
    rows = {}
    for ticker, body in zip(parts[::2], parts[1::2], strict=True):
        (code,) = re.findall(r"(?<!\S)([0-9]{2})(?!\S)", body)
        (category,) = re.findall(r"(?<!\S)([A-S])(?!\S)", body)
        if ticker.startswith(("200", "900")):
            continue
        suffix = "SH" if ticker.startswith("6") else "SZ" if ticker.startswith(("0", "3")) else "BJ"
        symbol = ticker + "." + suffix
        if symbol in rows:
            raise ValueError("Duplicate symbol")
        rows[symbol] = category + code
    return rows


def load(cache, root):
    import polars as pl

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
    from app.services.ext_data import ExtConfig, ExtConfigStore, ExtField, write_ext_parquet

    if not (root / "kline_daily").is_dir():
        raise ValueError("Missing price directory")
    store = ExtConfigStore(root)
    config = ExtConfig(
        id=TABLE,
        label="中上协行业大类（公告日）",
        mode="timeseries",
        fields=[ExtField("sector_code", label="行业大类代码")],
        description="公告日期分区，每期全量替换，下一交易日起使用。",
    )
    prior = store.get(TABLE)
    if prior and (prior.label != config.label or prior.mode != config.mode):
        raise ValueError("Different existing table")
    todo = []
    for published, _, expected, count in SOURCES:
        snap = json.loads((cache / (published + ".json")).read_text(encoding="utf8"))
        if (snap["sha256"], snap["published"]) != (expected, published):
            raise ValueError("Unexpected source")
        mapping = parse("\n".join(snap["pages"]), count)
        df = pl.DataFrame({"symbol": list(mapping), "sector_code": list(mapping.values())}).sort(
            "symbol"
        )
        file = root / "ext_data" / TABLE / "timeseries" / ("date=" + published) / "part.parquet"
        if file.exists():
            if (
                not pl.read_parquet(file, hive_partitioning=False)
                .select(df.columns)
                .sort("symbol")
                .equals(df)
            ):
                raise ValueError("Conflicting partition retained")
        else:
            todo.append((file, df, date.fromisoformat(published)))
    if not prior:
        store.create(config)
    for file, df, day in todo:
        write_ext_parquet(df, config, root, day)
        saved = pl.read_parquet(file, hive_partitioning=False).select(df.columns).sort("symbol")
        if not saved.equals(df):
            raise ValueError("Check code normalization")
        print(day, df.height, df["sector_code"].n_unique())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", type=Path, required=True)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--extract", action="store_true")
    action.add_argument("--load", type=Path)
    args = parser.parse_args()
    if args.extract:
        extract(args.cache)
    else:
        load(args.cache, args.load)
