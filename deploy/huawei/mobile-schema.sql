CREATE TABLE IF NOT EXISTS tsp_mobile_preferences (
    portfolio_id BIGINT UNSIGNED NOT NULL,
    payload JSON NOT NULL,
    PRIMARY KEY (portfolio_id),
    CONSTRAINT fk_mobile_pref_portfolio FOREIGN KEY (portfolio_id) REFERENCES tsp_portfolio (portfolio_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS tsp_mobile_signal (
    signal_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    portfolio_id BIGINT UNSIGNED NOT NULL,
    event_key BINARY(32) NOT NULL,
    kind VARCHAR(16) NOT NULL,
    symbol VARCHAR(12) NOT NULL,
    occurred_at DATETIME(6) NOT NULL,
    payload JSON NOT NULL,
    delivery VARCHAR(40) NOT NULL DEFAULT '仅站内',
    PRIMARY KEY (signal_id),
    UNIQUE KEY uq_mobile_signal (portfolio_id,event_key),
    KEY ix_mobile_signal_time (portfolio_id,occurred_at,signal_id),
    CONSTRAINT fk_mobile_signal_portfolio FOREIGN KEY (portfolio_id) REFERENCES tsp_portfolio (portfolio_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS tsp_mobile_signal_read (
    portfolio_id BIGINT UNSIGNED NOT NULL,
    origin VARCHAR(8) NOT NULL,
    event_id BIGINT UNSIGNED NOT NULL,
    read_at DATETIME(6) NOT NULL,
    PRIMARY KEY (portfolio_id,origin,event_id),
    CONSTRAINT fk_mobile_read_portfolio FOREIGN KEY (portfolio_id) REFERENCES tsp_portfolio (portfolio_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS tsp_selection_batch (
    batch_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    portfolio_id BIGINT UNSIGNED NOT NULL,
    strategy_id VARCHAR(80) NOT NULL,
    as_of DATE NOT NULL,
    generated_at DATETIME(6) NOT NULL,
    payload_hash BINARY(32) NOT NULL,
    payload JSON NOT NULL,
    PRIMARY KEY (batch_id),
    UNIQUE KEY uq_selection_batch (portfolio_id,strategy_id,as_of,payload_hash),
    KEY ix_selection_latest (portfolio_id,strategy_id,as_of DESC,generated_at DESC,batch_id DESC),
    CONSTRAINT fk_selection_portfolio FOREIGN KEY (portfolio_id) REFERENCES tsp_portfolio (portfolio_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 按股票持久化合并事件、恢复计时和按等级冷却。已有事件继续使用原事件表。
CREATE TABLE IF NOT EXISTS tsp_risk_alert_state (
    portfolio_id BIGINT UNSIGNED NOT NULL,
    symbol VARCHAR(12) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    payload JSON NOT NULL,
    PRIMARY KEY (portfolio_id, symbol),
    CONSTRAINT fk_risk_alert_portfolio FOREIGN KEY (portfolio_id) REFERENCES tsp_portfolio (portfolio_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS tsp_mobile_ai_report (
    report_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    portfolio_id BIGINT UNSIGNED NOT NULL,
    created_at DATETIME(6) NOT NULL,
    payload JSON NOT NULL,
    PRIMARY KEY (report_id),
    KEY ix_mobile_ai_report (portfolio_id, report_id),
    CONSTRAINT fk_mobile_ai_report_portfolio FOREIGN KEY (portfolio_id) REFERENCES tsp_portfolio (portfolio_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS tsp_mobile_daily_indicator (
    portfolio_id BIGINT UNSIGNED NOT NULL,
    symbol VARCHAR(12) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    as_of DATE NOT NULL,
    generated_at DATETIME(6) NOT NULL,
    payload JSON NOT NULL,
    PRIMARY KEY (portfolio_id, symbol, as_of),
    CONSTRAINT fk_mobile_daily_indicator_portfolio FOREIGN KEY (portfolio_id) REFERENCES tsp_portfolio (portfolio_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS tsp_mobile_task (
    task_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    portfolio_id BIGINT UNSIGNED NOT NULL,
    kind ENUM('review','analysis','daily_indicators') NOT NULL,
    status ENUM('queued','running','succeeded','failed') NOT NULL,
    payload JSON NOT NULL,
    request_hash BINARY(32) NULL,
    result JSON NULL,
    message VARCHAR(255) NOT NULL DEFAULT '',
    schedule_day DATE NULL,
    attempts TINYINT UNSIGNED NOT NULL DEFAULT 0,
    created_at DATETIME(6) NOT NULL,
    available_at DATETIME(6) NOT NULL,
    started_at DATETIME(6) NULL,
    finished_at DATETIME(6) NULL,
    UNIQUE KEY uq_mobile_task_schedule (portfolio_id,kind,schedule_day),
    KEY ix_mobile_task_recent (portfolio_id,task_id),
    KEY ix_mobile_task_work (portfolio_id,status,available_at,task_id),
    CONSTRAINT fk_mobile_task_portfolio FOREIGN KEY (portfolio_id) REFERENCES tsp_portfolio (portfolio_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
