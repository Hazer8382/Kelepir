-- 2026-12-01: important news about the user's followed listings (sold/removed, price change,
-- verdict change) shown on every panel page until the user marks them read; the same news also
-- goes to Telegram (notify.notice, app.takip). dedupe_key: one notice per event.
CREATE TABLE notice (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at  TEXT NOT NULL,
    listing_id  INTEGER REFERENCES listing(id) ON DELETE SET NULL,
    kind        TEXT NOT NULL,                      -- kaldirildi | fiyat | karar | bilgi
    text        TEXT NOT NULL,                      -- plain Turkish text (escaped when shown)
    dedupe_key  TEXT UNIQUE,
    read_at     TEXT
);
CREATE INDEX ix_notice_unread ON notice (read_at, id);
