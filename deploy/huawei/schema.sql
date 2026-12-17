-- TSP 个人版共享持仓 V1.4。仅在新建的空 MySQL 8.4 库执行，不含账号、密码或真实持仓。
-- 会话使用 UTC。buy_date 和 as_of 为上海市场的本地交易日。
SET NAMES utf8mb4;
SET time_zone = '+00:00';

CREATE TABLE tsp_portfolio (
    portfolio_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    display_name VARCHAR(80) NOT NULL,
    revision BIGINT UNSIGNED NOT NULL DEFAULT 0,
    PRIMARY KEY (portfolio_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 允许同一股票有多个买入批次。删除留痕，持仓批次 ID 不复用。
CREATE TABLE tsp_lot (
    portfolio_id BIGINT UNSIGNED NOT NULL,
    lot_id VARCHAR(40) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    symbol VARCHAR(12) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    buy_date DATE NOT NULL,
    cost_price DECIMAL(16,4) NOT NULL,
    qty BIGINT UNSIGNED NOT NULL,
    stop_pct DECIMAL(9,6) NOT NULL,
    target_pct DECIMAL(12,6) NOT NULL DEFAULT 0,
    remind_date DATE NULL,
    lead_days INT UNSIGNED NOT NULL DEFAULT 1,
    version BIGINT UNSIGNED NOT NULL DEFAULT 1,
    risk_revision BIGINT UNSIGNED NOT NULL DEFAULT 1,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    deleted_at DATETIME(6) NULL,
    PRIMARY KEY (portfolio_id, lot_id),
    KEY ix_live_lots (portfolio_id, deleted_at, symbol),
    CONSTRAINT fk_lot_portfolio FOREIGN KEY (portfolio_id) REFERENCES tsp_portfolio (portfolio_id),
    CHECK (cost_price > 0 AND cost_price <= 1000000),
    CHECK (qty BETWEEN 1 AND 1000000000),
    CHECK (stop_pct > 0 AND stop_pct < 100),
    CHECK (target_pct BETWEEN 0 AND 10000)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 一次成功的持仓写入对应一个组合版本，客户端重试复用同一 request_id。
CREATE TABLE tsp_lot_change (
    portfolio_id BIGINT UNSIGNED NOT NULL,
    revision BIGINT UNSIGNED NOT NULL,
    lot_id VARCHAR(40) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    request_id VARCHAR(80) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    request_hash BINARY(32) NOT NULL,
    origin VARCHAR(64) NOT NULL,
    operation ENUM('import','create','edit','delete','restore') NOT NULL,
    before_data JSON NULL,
    after_data JSON NOT NULL,
    changed_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (portfolio_id, revision),
    UNIQUE KEY uq_lot_request (portfolio_id, request_id),
    KEY ix_lot_history (portfolio_id, lot_id, revision),
    CONSTRAINT fk_change_lot FOREIGN KEY (portfolio_id, lot_id) REFERENCES tsp_lot (portfolio_id, lot_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 风控只写当前状态和变化记录。沿用 state / active，缺行情时不抹掉之前的风险。
CREATE TABLE tsp_risk_state (
    portfolio_id BIGINT UNSIGNED NOT NULL,
    lot_id VARCHAR(40) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    risk_revision BIGINT UNSIGNED NOT NULL,
    state VARCHAR(24) NOT NULL,
    active VARCHAR(24) NULL,
    transition_no BIGINT UNSIGNED NOT NULL DEFAULT 0,
    checked_at DATETIME(6) NOT NULL,
    PRIMARY KEY (portfolio_id, lot_id),
    CONSTRAINT fk_state_lot FOREIGN KEY (portfolio_id, lot_id) REFERENCES tsp_lot (portfolio_id, lot_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 历史告警可来自已移除的旧批次，因此仅关联组合，保留当时的代码和文案。
CREATE TABLE tsp_risk_event (
    event_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    portfolio_id BIGINT UNSIGNED NOT NULL,
    event_key BINARY(32) NOT NULL,
    lot_id VARCHAR(40) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    symbol VARCHAR(12) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    occurred_at DATETIME(6) NOT NULL,
    state VARCHAR(24) NOT NULL,
    label VARCHAR(80) NOT NULL,
    note TEXT NOT NULL,
    delivery VARCHAR(40) NOT NULL,
    archived_at DATETIME(6) NULL,
    PRIMARY KEY (event_id),
    UNIQUE KEY uq_risk_event (portfolio_id, event_key),
    KEY ix_recent_events (portfolio_id, archived_at, occurred_at DESC, event_id DESC),
    CONSTRAINT fk_event_portfolio FOREIGN KEY (portfolio_id) REFERENCES tsp_portfolio (portfolio_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 只上传经现有 Report 校验过的摘要。报告内容摘要由 API 计算。
CREATE TABLE tsp_research_report (
    portfolio_id BIGINT UNSIGNED NOT NULL,
    report_hash BINARY(32) NOT NULL,
    as_of DATE NOT NULL,
    generated_at DATETIME(6) NOT NULL,
    origin VARCHAR(64) NOT NULL,
    payload JSON NOT NULL,
    PRIMARY KEY (portfolio_id, report_hash),
    KEY ix_latest_report (portfolio_id, as_of DESC, generated_at DESC),
    CONSTRAINT fk_report_portfolio FOREIGN KEY (portfolio_id) REFERENCES tsp_portfolio (portfolio_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE tsp_backtest_run (
    portfolio_id BIGINT UNSIGNED NOT NULL,
    run_id VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    strategy_id VARCHAR(160) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    summary JSON NOT NULL,
    payload_hash BINARY(32) NOT NULL,
    payload JSON NOT NULL,
    PRIMARY KEY (portfolio_id, run_id),
    KEY ix_backtest_time (portfolio_id, created_at DESC),
    CONSTRAINT fk_run_portfolio FOREIGN KEY (portfolio_id) REFERENCES tsp_portfolio (portfolio_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
