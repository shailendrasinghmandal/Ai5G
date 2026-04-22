-- netslice/ml/schema.sql

CREATE TABLE IF NOT EXISTS kpi_history (
    id                INTEGER PRIMARY KEY,
    timestamp         TEXT NOT NULL,
    nssai             TEXT NOT NULL,
    throughput_mbps   REAL NOT NULL,
    drop_rate         REAL NOT NULL,
    latency_ms        REAL NOT NULL,
    pdu_session_count INTEGER NOT NULL,
    hour_of_day       INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS switch_outcomes (
    id                      INTEGER PRIMARY KEY,
    timestamp               TEXT NOT NULL,
    nssai                   TEXT NOT NULL,
    target_nssai            TEXT NOT NULL,
    diagnosis               TEXT NOT NULL,
    k_used                  REAL NOT NULL,
    fail_strikes_used       INTEGER NOT NULL,
    throughput_deviation    REAL NOT NULL,
    drop_rate_deviation     REAL NOT NULL,
    latency_deviation       REAL NOT NULL,
    hour_of_day             INTEGER NOT NULL,
    consecutive_fail_count  INTEGER NOT NULL,
    slice_load_ratio        REAL NOT NULL,
    switch_was_correct      INTEGER NOT NULL,
    was_false_positive      INTEGER NOT NULL,
    was_false_negative      INTEGER NOT NULL,
    recovery_time_s         REAL
);
