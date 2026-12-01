-- U29 (2026-11-30): listings the user asked the Gözcü to open (a sahibinden/arabam link pasted in
-- Telegram or the panel). The server never requests those sites: it writes the open tokens
-- ('r<id>-<rev>') to <dosyalar>/gozcu/istekler.json; the Gözcü opens them and sends a normal
-- 'Gözcü detay: evet' capture with 'Kelepir isteği: <token>' plus request_results in its status file.
CREATE TABLE gozcu_request (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    site            TEXT NOT NULL CHECK (site IN ('sahibinden', 'arabam')),
    listing_no      TEXT,                               -- NULL: share/short link without an id
    url             TEXT NOT NULL,
    source          TEXT NOT NULL CHECK (source IN ('telegram', 'panel')),
    chat_id         TEXT,                               -- Telegram chat / message to reply to
    message_id      INTEGER,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    rev             INTEGER NOT NULL DEFAULT 0,         -- bumped for every new visit (follow-up)
    kind_state      TEXT NOT NULL DEFAULT 'ilk' CHECK (kind_state IN ('ilk', 'takip')),
    waiting         INTEGER NOT NULL DEFAULT 1,         -- 1: the token is in istekler.json
    status          TEXT NOT NULL DEFAULT 'sirada'
        CHECK (status IN ('sirada', 'acildi', 'degerlendirildi', 'kaldirildi', 'acilamadi')),
    last_sent_token TEXT,
    last_sent_at    TEXT,
    last_result     TEXT,                               -- ok | gone | failed | no_tab
    last_result_at  TEXT,
    next_followup_at TEXT,
    follow          INTEGER NOT NULL DEFAULT 1,
    listing_id      INTEGER REFERENCES listing(id) ON DELETE SET NULL,
    open_note_at    TEXT,                               -- the one 'Gözcü henüz açmadı' note
    snapshot_json   TEXT NOT NULL DEFAULT '{}'          -- price / verdict / damage of the last read
);
CREATE INDEX ix_gozcu_request_listing_no ON gozcu_request (site, listing_no);
CREATE INDEX ix_gozcu_request_waiting ON gozcu_request (waiting, follow);
CREATE INDEX ix_gozcu_request_listing ON gozcu_request (listing_id);
