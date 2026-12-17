"""One-shot migration from the stopped v1.3 risk instance. Never rewrite the source."""

import argparse
import ast
import json
from pathlib import Path

from app.config import settings
from app.market_time import cn_now
from app.strategy import lots

from .cloud import Holding
from .research import Report
from .shared import digest, insert_event, put_report, put_state, read_lots, transaction, write_lot


def state_identity(row):
    return (
        row["id"],
        row["symbol"],
        row["cost_price"],
        row["buy_date"],
        row["stop_pct"],
        row["target_pct"],
    )


def migrate(root: Path, *, fresh=False, apply=False):
    folder = root / "user_data"
    auth = folder / "auth.json"
    if not fresh and (not auth.is_file() or not json.loads(auth.read_bytes()).get("password_hash")):
        raise ValueError("找不到原认证信息，请核实原数据卷")
    risk = folder / "portfolio_risk"
    files = sorted((folder / "lots").glob("lot_*.json"))
    events_path = risk / "events.json"
    report_path = risk / "research.json"
    if fresh and (files or events_path.exists() or report_path.exists() or auth.exists()):
        raise ValueError("旧卷不可使用空库初始化")
    positions = []
    for path in files:
        raw = json.loads(path.read_bytes())
        if raw["id"] != path.stem:
            raise ValueError("批次文件名与编号不一致")
        lots.validate_lot(raw)
        data = Holding.model_validate(
            {k: v for k, v in raw.items() if k != "created_at"}
        ).model_dump(mode="json")
        if raw.get("created_at"):
            data["created_at"] = raw["created_at"]
        positions.append(data)
    book = (
        json.loads(events_path.read_bytes())
        if events_path.exists()
        else {"events": [], "states": {}}
    )
    active = {ast.literal_eval(key): state for key, state in book["states"].items()}
    report = Report.model_validate_json(report_path.read_bytes()) if report_path.exists() else None
    now = cn_now()
    with transaction() as cur:
        cur.execute("SELECT portfolio_id FROM tsp_portfolio FOR UPDATE")
        if cur.fetchone():
            raise ValueError("已有云端组合，拒绝重复导入")
        cur.execute("INSERT INTO tsp_portfolio(portfolio_id,display_name) VALUES(1,'个人持仓')")
        for row in positions:
            write_lot(cur, row, "migrate-" + row["id"], None, importing=True)
        saved = read_lots(cur)
        if {state_identity(x) + (x["qty"],) for x in positions} != {
            state_identity(x) + (x["qty"],) for x in saved
        }:
            raise ValueError("持仓核验失败")
        for row in saved:
            state = active.get(state_identity(row))
            if state and state.get("state"):
                put_state(cur, row, state, 0, now)
        for i, e in enumerate(reversed(book["events"])):
            insert_event(cur, e, digest(["legacy", i, e]))
        if report:
            put_report(cur, report, now)
        if not apply:
            cur.connection.rollback()
        print(
            "已导入" if apply else "演练已回滚",
            len(saved),
            "个批次，",
            len(book["events"]),
            "个事件，摘要",
            int(bool(report)),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--fresh", action="store_true")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    migrate(settings.data_dir, fresh=args.fresh, apply=args.apply)
