CREATE TABLE IF NOT EXISTS book_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    book_id TEXT NOT NULL,
    title TEXT NOT NULL,
    selected_connector_name TEXT NOT NULL,
    selected_model TEXT NOT NULL,
    process_models_json TEXT NOT NULL DEFAULT '{}',
    budget_limit_micros INTEGER NOT NULL CHECK (budget_limit_micros >= 0),
    run_state TEXT NOT NULL CHECK (run_state IN ('running', 'stopped', 'paused')),
    stop_reason TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
    consecutive_epoch INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_epoch >= 0),
    finalized_seq_counter INTEGER NOT NULL DEFAULT 0 CHECK (finalized_seq_counter >= 0),
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS originals (
    original_id TEXT PRIMARY KEY,
    rel_path TEXT NOT NULL UNIQUE,
    filename TEXT NOT NULL,
    size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
    sha256 TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE TRIGGER IF NOT EXISTS prevent_originals_update
BEFORE UPDATE ON originals
BEGIN
    SELECT RAISE(ABORT, 'originals are immutable');
END;

CREATE TRIGGER IF NOT EXISTS prevent_originals_delete
BEFORE DELETE ON originals
BEGIN
    SELECT RAISE(ABORT, 'originals cannot be deleted');
END;

CREATE TABLE IF NOT EXISTS artifact_versions (
    version_id INTEGER PRIMARY KEY AUTOINCREMENT,
    artifact_id TEXT NOT NULL,
    artifact_kind TEXT NOT NULL,
    version_no INTEGER NOT NULL CHECK (version_no >= 1),
    content_json TEXT NOT NULL,
    source_order_id TEXT,
    source_attempt_id TEXT,
    basis_versions_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    UNIQUE (artifact_id, version_no)
);

CREATE TRIGGER IF NOT EXISTS prevent_artifact_versions_update
BEFORE UPDATE ON artifact_versions
BEGIN
    SELECT RAISE(ABORT, 'artifact_versions are append-only');
END;

CREATE TRIGGER IF NOT EXISTS prevent_artifact_versions_delete
BEFORE DELETE ON artifact_versions
BEGIN
    SELECT RAISE(ABORT, 'artifact_versions cannot be deleted');
END;

CREATE TABLE IF NOT EXISTS adopted_versions (
    artifact_id TEXT PRIMARY KEY,
    version_id INTEGER NOT NULL REFERENCES artifact_versions(version_id),
    updated_at REAL NOT NULL,
    updated_reason TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS work_orders (
    order_id TEXT PRIMARY KEY,
    round_no INTEGER NOT NULL CHECK (round_no >= 1),
    process_name TEXT NOT NULL,
    connector_name TEXT NOT NULL,
    model_name TEXT NOT NULL,
    target_units_json TEXT NOT NULL,
    remaining_units_json TEXT NOT NULL,
    basis_versions_json TEXT NOT NULL DEFAULT '{}',
    max_cost_micros INTEGER NOT NULL CHECK (max_cost_micros >= 0),
    status TEXT NOT NULL CHECK (status IN ('pending', 'in_progress', 'completed', 'failed', 'uncertain', 'voided')),
    next_attempt_reason TEXT NOT NULL DEFAULT 'initial',
    retry_with_feedback_used INTEGER NOT NULL DEFAULT 0 CHECK (retry_with_feedback_used IN (0, 1)),
    split_used INTEGER NOT NULL DEFAULT 0 CHECK (split_used IN (0, 1)),
    reissue_used INTEGER NOT NULL DEFAULT 0 CHECK (reissue_used IN (0, 1)),
    pending_feedback TEXT,
    split_parts_json TEXT,
    active_part_index INTEGER,
    not_accepted_wait_started_at REAL,
    not_accepted_next_retry_at REAL,
    finalized_at REAL,
    finalized_seq INTEGER,
    finalized_epoch INTEGER,
    failure_reason TEXT,
    completion_note TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS send_attempts (
    attempt_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES work_orders(order_id),
    part_index INTEGER,
    attempt_reason TEXT NOT NULL CHECK (attempt_reason IN ('initial', 'retry_with_feedback', 'split', 'reissue')),
    sent_units_json TEXT NOT NULL,
    request_payload_json TEXT NOT NULL,
    connector_name TEXT NOT NULL,
    model_name TEXT NOT NULL,
    reserved_max_cost_micros INTEGER NOT NULL CHECK (reserved_max_cost_micros >= 0),
    actual_cost_micros INTEGER CHECK (actual_cost_micros IS NULL OR actual_cost_micros >= 0),
    cost_estimated INTEGER NOT NULL DEFAULT 0 CHECK (cost_estimated IN (0, 1)),
    accounting_state TEXT NOT NULL CHECK (accounting_state IN ('reserved', 'uncertain_charged', 'settled', 'released')),
    outcome TEXT NOT NULL CHECK (outcome IN (
        'in_flight',
        'received_unprocessed',
        'processed',
        'not_accepted',
        'connector_unavailable',
        'uncertain',
        'late_archived'
    )),
    is_superseded INTEGER NOT NULL DEFAULT 0 CHECK (is_superseded IN (0, 1)),
    owner_pid INTEGER,
    owner_token TEXT,
    provider_request_id TEXT,
    sent_at REAL NOT NULL,
    received_at REAL,
    settled_at REAL,
    raw_response_json TEXT,
    response_processed INTEGER NOT NULL DEFAULT 0 CHECK (response_processed IN (0, 1)),
    error_detail TEXT
);

CREATE TABLE IF NOT EXISTS findings_records (
    finding_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL REFERENCES work_orders(order_id),
    attempt_id TEXT NOT NULL REFERENCES send_attempts(attempt_id),
    target_id TEXT NOT NULL,
    issue_text TEXT NOT NULL,
    is_salvaged INTEGER NOT NULL DEFAULT 0 CHECK (is_salvaged IN (0, 1)),
    adopted INTEGER NOT NULL DEFAULT 0 CHECK (adopted IN (0, 1)),
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS salvaged_drafts (
    draft_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL REFERENCES work_orders(order_id),
    attempt_id TEXT NOT NULL REFERENCES send_attempts(attempt_id),
    raw_partial_json TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS order_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT,
    attempt_id TEXT,
    event_type TEXT NOT NULL,
    detail_json TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_work_orders_round_status ON work_orders(round_no, status);
CREATE INDEX IF NOT EXISTS idx_send_attempts_order ON send_attempts(order_id, sent_at);
CREATE INDEX IF NOT EXISTS idx_send_attempts_outcome ON send_attempts(outcome, response_processed);
CREATE INDEX IF NOT EXISTS idx_findings_order ON findings_records(order_id);
