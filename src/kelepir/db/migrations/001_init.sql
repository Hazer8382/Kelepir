-- 001_init.sql: initial schema (docs/spec.md section 3, plus tables named in docs/contracts.md).
-- Conventions:
--   * Timestamps: ISO-8601 TEXT from kelepir.core.timeutil.to_db (fixed width, +03:00), so
--     lexical order = chronological order.
--   * *_json columns: compact UTF-8 JSON text. Money: whole TL INTEGER. km: INTEGER.
--   * Enum-like TEXT columns carry CHECK constraints matching kelepir.core.enums.
-- The migration runner wraps this file in a transaction and sets PRAGMA user_version.

CREATE TABLE vehicle (
    id          INTEGER PRIMARY KEY,
    plate_norm  TEXT UNIQUE,
    vin_mask    TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE listing (
    id                 INTEGER PRIMARY KEY,
    source             TEXT NOT NULL,
    source_listing_id  TEXT NOT NULL,
    url                TEXT,
    visibility         TEXT NOT NULL
        CHECK (visibility IN ('full_inventory', 'alert_only', 'user_submitted')),
    vehicle_id         INTEGER REFERENCES vehicle(id) ON DELETE SET NULL,
    title              TEXT,
    description        TEXT,
    make               TEXT,
    model              TEXT,
    body               TEXT,
    package_text       TEXT,
    engine_text        TEXT,
    fuel               TEXT,
    gearbox_raw        TEXT,
    gearbox_class      TEXT NOT NULL DEFAULT 'unknown'
        CHECK (gearbox_class IN ('torque_converter', 'cvt', 'e_cvt', 'dct_wet', 'dct_dry',
                                 'amt', 'manual', 'unknown')),
    model_year         INTEGER,
    first_reg_year     INTEGER,
    km                 INTEGER,
    color              TEXT,
    city               TEXT,
    district           TEXT,
    seller_type        TEXT NOT NULL DEFAULT 'unknown'
        CHECK (seller_type IN ('corporate_fixed', 'gallery', 'private', 'unknown')),
    listing_date       TEXT,
    family_key         TEXT,
    tsb_key            TEXT,
    provenance_json    TEXT NOT NULL DEFAULT '{}',
    extra_json         TEXT NOT NULL DEFAULT '{}',
    first_seen         TEXT NOT NULL,
    last_seen          TEXT NOT NULL,
    UNIQUE (source, source_listing_id)
);
CREATE INDEX ix_listing_family_year ON listing (family_key, model_year);
CREATE INDEX ix_listing_last_seen ON listing (last_seen);
CREATE INDEX ix_listing_vehicle ON listing (vehicle_id);

-- Append-only price/km history; a row is added only when price_cash/price_status/km change.
CREATE TABLE observation (
    id            INTEGER PRIMARY KEY,
    listing_id    INTEGER NOT NULL REFERENCES listing(id) ON DELETE CASCADE,
    observed_at   TEXT NOT NULL,
    price_raw     TEXT,
    price_status  TEXT
        CHECK (price_status IS NULL OR price_status IN ('nakit', 'kdv_haric', 'pesinat', 'kredili',
                                                        'takasli', 'placeholder', 'belirsiz')),
    price_cash    INTEGER,
    km            INTEGER,
    channel       TEXT NOT NULL
);
CREATE INDEX ix_observation_listing ON observation (listing_id, observed_at);

CREATE TABLE fact (
    id          INTEGER PRIMARY KEY,
    listing_id  INTEGER NOT NULL REFERENCES listing(id) ON DELETE CASCADE,
    field       TEXT NOT NULL,
    value_json  TEXT NOT NULL,
    source      TEXT NOT NULL
        CHECK (source IN ('listing', 'report', 'seller_phone', 'photo', 'user', 'corporate_json',
                          'alert_mail')),
    evidence    TEXT,
    confidence  REAL NOT NULL DEFAULT 1.0 CHECK (confidence >= 0.0 AND confidence <= 1.0),
    created_at  TEXT NOT NULL
);
CREATE INDEX ix_fact_listing ON fact (listing_id, field);

CREATE TABLE attachment (
    id          INTEGER PRIMARY KEY,
    listing_id  INTEGER NOT NULL REFERENCES listing(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL,
    path        TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    UNIQUE (listing_id, sha256)
);

CREATE TABLE evaluation (
    id                INTEGER PRIMARY KEY,
    listing_id        INTEGER NOT NULL REFERENCES listing(id) ON DELETE CASCADE,
    stage             TEXT NOT NULL CHECK (stage IN ('quick', 'deep')),
    filter_failed     TEXT CHECK (filter_failed IS NULL OR filter_failed IN ('F1', 'F2', 'F3', 'F4')),
    category          TEXT
        CHECK (category IS NULL OR category IN ('ALINIR', 'ARA', 'RISKLI_UCUZ', 'ALINMAZ',
                                                'DOLANDIRICILIK')),
    ai_category       TEXT
        CHECK (ai_category IS NULL OR ai_category IN ('ALINIR', 'ARA', 'RISKLI_UCUZ', 'ALINMAZ',
                                                      'DOLANDIRICILIK')),
    tier              TEXT CHECK (tier IS NULL OR tier IN ('P1', 'P2', 'P3', 'P4', 'X')),
    delivery          TEXT NOT NULL DEFAULT 'silent' CHECK (delivery IN ('loud', 'bundle', 'silent')),
    rule_row          INTEGER,
    reasons_json      TEXT NOT NULL DEFAULT '[]',
    questions_json    TEXT NOT NULL DEFAULT '[]',
    filter_json       TEXT NOT NULL DEFAULT '{}',
    fair_value_json   TEXT,
    negotiation_json  TEXT,
    scores_json       TEXT NOT NULL DEFAULT '{}',
    report_json       TEXT,
    created_at        TEXT NOT NULL
);
CREATE INDEX ix_evaluation_listing ON evaluation (listing_id, created_at);
CREATE INDEX ix_evaluation_category ON evaluation (category, created_at);
CREATE INDEX ix_evaluation_created ON evaluation (created_at);

-- Persistent Claude jobs. Lower priority value runs first. On startup running -> pending.
CREATE TABLE job (
    id            INTEGER PRIMARY KEY,
    listing_id    INTEGER REFERENCES listing(id) ON DELETE CASCADE,
    lane          TEXT NOT NULL CHECK (lane IN ('U', 'A')),
    kind          TEXT NOT NULL CHECK (kind IN ('extract', 'analyze', 'model_research', 'test')),
    priority      INTEGER NOT NULL DEFAULT 50,
    state         TEXT NOT NULL DEFAULT 'pending'
        CHECK (state IN ('pending', 'running', 'done', 'failed', 'parked')),
    idem_key      TEXT NOT NULL UNIQUE,
    attempts      INTEGER NOT NULL DEFAULT 0,
    park_until    TEXT,
    error         TEXT,
    payload_json  TEXT NOT NULL DEFAULT '{}',
    result_json   TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    started_at    TEXT,
    finished_at   TEXT
);
CREATE INDEX ix_job_claim ON job (lane, state, priority, created_at);
CREATE INDEX ix_job_started ON job (lane, started_at);

-- One row per claude invocation (quota accounting, Durum page).
CREATE TABLE claude_run (
    id                    INTEGER PRIMARY KEY,
    job_id                INTEGER REFERENCES job(id) ON DELETE SET NULL,
    kind                  TEXT NOT NULL,
    lane                  TEXT,
    model                 TEXT,
    started_at            TEXT NOT NULL,
    duration_ms           INTEGER,
    subtype               TEXT,
    num_turns             INTEGER,
    usage_json            TEXT,
    cost_usd              REAL,
    error_class           TEXT,
    credential_expires_at TEXT
);
CREATE INDEX ix_claude_run_started ON claude_run (started_at);

CREATE TABLE outbox (
    id                INTEGER PRIMARY KEY,
    dedupe_key        TEXT NOT NULL UNIQUE,
    channel           TEXT NOT NULL DEFAULT 'telegram',
    chat_id           TEXT,
    kind              TEXT NOT NULL,
    listing_id        INTEGER REFERENCES listing(id) ON DELETE SET NULL,
    payload_json      TEXT NOT NULL,
    state             TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'sent', 'failed')),
    attempts          INTEGER NOT NULL DEFAULT 0,
    error             TEXT,
    message_ids_json  TEXT,
    created_at        TEXT NOT NULL,
    sent_at           TEXT
);
CREATE INDEX ix_outbox_state ON outbox (state, created_at);

CREATE TABLE intake_session (
    id          INTEGER PRIMARY KEY,
    chat_id     TEXT,
    channel     TEXT NOT NULL DEFAULT 'telegram',
    opened_at   TEXT NOT NULL,
    closed_at   TEXT,
    listing_id  INTEGER REFERENCES listing(id) ON DELETE SET NULL,
    items_json  TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE processed_email (
    uidvalidity   INTEGER NOT NULL,
    uid           INTEGER NOT NULL,
    message_id    TEXT,
    received_at   TEXT,
    kind          TEXT,
    processed_at  TEXT NOT NULL,
    PRIMARY KEY (uidvalidity, uid)
);
CREATE INDEX ix_processed_email_message_id ON processed_email (message_id);

CREATE TABLE tsb_file (
    rev            TEXT PRIMARY KEY,
    month          TEXT NOT NULL,
    downloaded_at  TEXT NOT NULL,
    sha256         TEXT NOT NULL
);

CREATE TABLE tsb_value (
    brand_code   INTEGER NOT NULL,
    type_code    INTEGER NOT NULL,
    model_year   INTEGER NOT NULL,
    amount       INTEGER NOT NULL,
    brand_name   TEXT NOT NULL,
    type_name    TEXT NOT NULL,
    file_rev     TEXT NOT NULL REFERENCES tsb_file(rev) ON DELETE CASCADE,
    PRIMARY KEY (brand_code, type_code, model_year, file_rev)
);
CREATE INDEX ix_tsb_value_lookup ON tsb_value (brand_code, type_code, model_year);

CREATE TABLE model_research_cache (
    key           TEXT PRIMARY KEY,
    content_json  TEXT NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE TABLE source_health (
    source          TEXT PRIMARY KEY,
    state           TEXT NOT NULL DEFAULT 'unknown',
    last_ok_at      TEXT,
    last_error      TEXT,
    last_error_at   TEXT,
    expected_gap_s  INTEGER,
    baseline_done   INTEGER NOT NULL DEFAULT 0,
    updated_at      TEXT
);

-- Sitemap/inventory URLs per corporate source (diffing, request budgets, lifecycle).
CREATE TABLE source_url (
    source      TEXT NOT NULL,
    url         TEXT NOT NULL,
    lastmod     TEXT,
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    fetched_at  TEXT,
    listing_id  INTEGER REFERENCES listing(id) ON DELETE SET NULL,
    PRIMARY KEY (source, url)
);

CREATE TABLE user_outcome (
    id          INTEGER PRIMARY KEY,
    listing_id  INTEGER NOT NULL REFERENCES listing(id) ON DELETE CASCADE,
    outcome     TEXT NOT NULL,
    note        TEXT,
    created_at  TEXT NOT NULL
);
CREATE INDEX ix_user_outcome_listing ON user_outcome (listing_id, created_at);

-- 'Takip' (tracked) listings.
CREATE TABLE tracked (
    listing_id  INTEGER PRIMARY KEY REFERENCES listing(id) ON DELETE CASCADE,
    note        TEXT,
    created_at  TEXT NOT NULL
);

-- 'Aranacaklar' (ARA call list) statuses.
CREATE TABLE call_list (
    listing_id  INTEGER PRIMARY KEY REFERENCES listing(id) ON DELETE CASCADE,
    status      TEXT NOT NULL DEFAULT 'aranmadi'
        CHECK (status IN ('aranmadi', 'mesaj_atildi', 'cevap_bekleniyor', 'elendi')),
    note        TEXT,
    updated_at  TEXT NOT NULL
);

CREATE TABLE settings_override (
    key         TEXT PRIMARY KEY,
    value_json  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

-- Small runtime state (lane parking, credential expiry, last digest times, ...).
CREATE TABLE app_state (
    key         TEXT PRIMARY KEY,
    value_json  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
