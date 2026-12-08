# Kelepir Radar — Technical Specification (single source of truth for implementers)

User-facing texts are Turkish. This spec is English for implementers. The approved user plan is short; this file holds
the detailed design. Research evidence lives in `docs/research/*.json` (read the relevant file before implementing a
module; cite it in code comments where a number comes from it).

## 0. Purpose and the user's pipeline (non-negotiable order)

Every new listing goes through:

| Step | Name | On failure |
|---|---|---|
| F1 | Make/model/engine/gearbox list (`config/models.yaml`) | NOT shown; Elenenler with the reason |
| F2 | Cash price inside the user's band (`price.band_min` – `price.band_max`, set by the profile; generic default 500,000 – 2,000,000 TL; after price_status normalisation) | NOT shown; Elenenler |
| F3 | Real automatic (torque converter, CVT, e-CVT, dual clutch). Single-clutch robotized AMT = manual | NOT shown; Elenenler |
| F4 | Heavy damage record (`Ağır Hasar Kayıtlı: Evet`, pert/çekme/hurda), **LPG of any kind**, taxi/commercial history, MA plate, ÖTV-exempt <5 yrs, sale by proxy (vekaletle) | NOT shown; Elenenler |
| F5 | General impression / buyability: damage rules, paint microns, tramer, km, the price vs the market (the typical ask of comparable listings, U17), P(final price ≤ budget), scam score | a **quick verdict** (Stage 1, seconds); an R-level hard-rule failure, a flood/fire record or a scam suspicion is hidden like F1–F4 (U15); a row-level listing is ⏳ İnceleniyor until its detail is read (U16) |
| F6 | Claude deep research: listing + ekspertiz (PDF/photo) + web research on that model/engine/gearbox (chronic issues, recalls, current prices) | **final verdict** replies to the Stage-1 message (Stage 2, minutes) |

**Hidden, never shown (U15):** every listing that fails F1–F4, every F5 hard-rule reject (R: hood painted or
replaced, roof work, any pillar replaced/repaired/welded, podye/chassis/floor/trunk floor/front bulkhead/roof rail
work, cutting/welding/sheet replacement, door replaced together with pillar work, a largely worked body (≥ 5 worked or
≥ 3 replaced panels, a full repaint), a flood/fire record), a scam suspicion and a car whose only defect is the
rear-pillar exception without the very low price stay out of the panel's main lists and out of Telegram; the
**Elenenler** page lists them with the reason. All other verdicts of listings that passed F1–F4 are shown, a price-only "❌ ALINMAZ — çünkü
pahalı …" included. A listing known only from a result row is never judged ❌ on its price or on unknown damage
(U16): it shows ⏳ İnceleniyor until the Gözcü reads its detail page (U20) or the user sends it. On Telegram only real
opportunities arrive by themselves (minimal mode, §8: ⭐ FIRSAT, ✅ ALINIR and qualifying 📞 / ⚠️); a ❌ is never a
card unless the user sent the listing himself. F6 is skipped for definitive hard-rule ALINMAZ (e.g. painted hood)
unless the user sent the listing; user-sent listings always get F6.

Hard user rules (F5): after negotiation ≤ the budget (`price.budget_after_negotiation`, set by the profile; car price only;
transfer costs shown separately; favourite groups (U19) may have their own ceiling); no hood
paint/replacement; no roof work (paintless hail dents on the roof are not roof work, only a note); no A/B/C/D pillar
replaced/repaired/welded; no podye, chassis, floor (incl. trunk floor), front bulkhead or roof-rail work; no
cutting/welding/sheet replacement; replaced doors OK but not together with pillar work; only exception: small
**local paint** on a C/D (rear) pillar while the car is ≥ 15 % under the market (⚠️ RİSKLİ AMA UCUZ); diesel
clutch/DPF/EGR costs are NOT reasons to reject (list as "yakın masraf"); never LPG. A missing ekspertiz report does
not block ✅ when hood, roof and pillars are known clean from the listing (U18). Always negotiate: every ⭐/✅/📞
carries an opening offer (🤝 Teklif, U17).

Later refinements (user decisions U1–U21, technical decisions D1–D17, golden-triage proposals K1–K12 with their
status) are logged in `docs/decisions.md`. They win over this file where they differ; the sections below were updated
to match on 2026-11-30 (U12 Gözcü and U13 simple card: §1, §4.3, §4.4, §8; in the afternoon U15–U21: hidden
listings, ⏳ İnceleniyor, price bands with ⭐ FIRSAT and the 🤝 Teklif line, report not a blocker, favourites,
Gözcü detail reading, the user's own verdict: §0, §0.5, §1, §4.3, §4.4, §6, §8, §10).

## 0.5 LOCAL-FIRST MODE (current target, decided 2026-11-29)

The user cannot provide the server yet. Build and run the app **on the user's Windows PC first**; server/Docker
deployment comes later with the same code (§9). Everything below must work on Windows 11 + Python 3.12 (venv at
`.venv`) AND stay Linux-compatible (no Windows-only imports at module top level; use `pathlib`, `sys.platform` checks).

- **Independent program (U11):** the app is its own process and needs neither VS Code nor a Claude Code session;
  only the `claude -p` calls use the local Claude Code login. One app per data folder: `data/kelepir.lock` (a second
  copy refuses to start).
  - `Kelepir-Baslat.cmd` (repo root, double-click): when `http://127.0.0.1:8765/saglik` answers it only opens the
    browser; otherwise it runs `python -m kelepir panel` and restarts it 30 s after a crash (any exit code other
    than 0/130). Closing the window stops the app.
  - Autostart: `deploy/windows/install-autostart.ps1` registers the per-user Scheduled Task "Kelepir Radar" (1 min
    after logon, minimized window, no admin rights). It runs the supervisor `deploy/windows/kelepir-run.ps1`
    (restart after 30 s, gives up after more than 5 crashes in 15 min, log `data/logs/supervisor.log`);
    `uninstall-autostart.ps1` removes it. Details: `deploy/windows/README.md`.
- **Persistence (U6):** every input, listing, observation, fact, evaluation, job, outbox item and runtime setting
  lives in `data/kelepir.db` (SQLite WAL); nothing exists only in memory or in the browser. Nightly backup
  `data/backups/kelepir_nightly_*.db.gz` (14 kept) and a `VACUUM INTO` copy before every migration.
- **Source control:** the repo is a git repository (since 2026-11-30; the main session commits). `data/`, secrets,
  databases and `.venv` are gitignored.
- **Data dir:** `<repo>/data/` (sqlite `kelepir.db`, `analiz/`, `raw/`, `foto/`, `tsb/`, `backups/`, `logs/`,
  `secrets.yaml`).
  Configurable via `KELEPIR_DATA_DIR`; the secrets file alone via `KELEPIR_SECRETS_FILE`.
- **Claude binary:** auto-discover the newest
  `%USERPROFILE%\.vscode\extensions\anthropic.claude-code-*\resources\native-binary\claude.exe`; on Linux use `claude`
  from PATH; override with `settings.yaml: claude.binary`. Auth = the user's existing local Claude Code login (verified
  2026-11-29: `claude -p --output-format json --json-schema … --model opus` returns `structured_output`, ~6 s, result
  JSON also has `credential_expires_at`, `usage`, `total_cost_usd` (client estimate), `permission_denials`). Always
  remove `ANTHROPIC_API_KEY` from the child env.
  - Windows: no `start_new_session`; use `creationflags=subprocess.CREATE_NEW_PROCESS_GROUP` and on timeout kill the
    tree with `taskkill /T /F /PID <pid>`. Pass JSON schema as a single argv element (never via a shell).
  - Keep the tool list minimal (`--tools Read` for EXTRACT; `Read,WebSearch,WebFetch` for ANALYZE / model research)
    to reduce usage.
- **UI = local web panel** (FastAPI + Jinja2, minimal CSS, no JavaScript), bound to `127.0.0.1:8765`; usable on a
  phone screen (one column, large touch targets) **and** on 1920×1080 / 2560×1440 desktops (fluid font sizes, wider
  containers on 2K, readable tables; U21):
  - **Panel:** latest verdicts in four groups (the default order): ⭐/✅ **Alınabilir** (⭐ FIRSAT and ✅ ALINIR,
    biggest discount first), 📞 **Aranacaklar** (📞 ARA and ⚠️), ⏳ **İnceleniyor** (row level, newest first), ❌
    **Alınmaz** (price/budget only); a listing the user marked sits in the group of his own verdict (U21), also a
    hidden one he wants back. Hidden listings (U15) never appear here. The corporate current-stock evaluations ("Mevcut stok", §4.3) and every listing of the last 15
    days ("Son 15 gün": the listing date, else the day the app first saw it; first-crawl stock only when its site
    gives a listing date) are reachable here (U7). Each row shows the car photo when one exists, the original
    listing link (U8), the province/city (never a distance), the 🤝 Teklif line (U17), the olur ihtimali (U19), the
    "🤖 AI incelemesi: yapıldı / bekliyor / yapılamadı" status (from the newest ANALYZE job and deep evaluation;
    "yapılmadı" with the reason when none was queued) and the "Benim kararım: Alınır / Ara / Alınmaz" buttons
    (`POST /ilan/{id}/kararim`, stored in `listing.extra.benim_kararim`), the user's mark next to the system
    verdict (U21).
  - **Değerlendirilemeyenler** (U21, `/degerlendirilemeyenler`): inputs that could not be evaluated (e.g. images
    while Claude is unavailable, a Gözcü detail page without listing data) with the link and pictures; each can be
    retried or dismissed (kept in `app_state`, at most 50 items, 15 days).
  - **İlan detayı:** report, facts with provenance, car photos, the listing link, a price/km chart of the stored
    listings of the same family (inline SVG, no scripts), the favourites' near-term maintenance reserve (U19),
    buttons (Benim kararım, Takip, Geç + reason, Sonuç, Yeniden analiz, Not ekle).
  - **Yeni analiz:** upload screenshots/PDF, paste listing text, paste link; corporate links fetched, marketplace links
    → checklist.
  - **Aranacaklar:** the call list of the last 14 days with statuses: ⭐ FIRSAT, ✅ ALINIR, 📞 ARA and ⚠️ (and what
    the user marked "Alınır" / "Ara"), never ⏳ İnceleniyor or hidden listings; offer and AI line on every row.
  - **Takip.**
  - **Durum:** sources (incl. `blocked`), inputs (last received per input), queue, quota, last errors, Claude
    credential expiry.
  - **Ayarlar:** presets, sources on/off, e-posta (IMAP), Telegram token/chat_id with "chat_id bul" and a test
    message. The user types the bot token here, never into a chat (U10).
  - **Elenenler:** every hidden listing with its reason (U15): F1–F4 rejects and the F5 hard-rule rejects (R,
    heavy damage, LPG, flood/fire, scam suspicion, excluded model/engine/gearbox), last 7 days by default (`?gun=`
    1–60), for transparency; a listing the user marked with "Benim kararım" moves back to the main lists.
  - **Remote access (U9, later over Tailscale):** off by default (this PC only, no login). The panel password
    (`panel.token`, at least 16 characters) is saved in Ayarlar → Uzaktan erişim (stored in the secrets file);
    `ui.allow_remote: true` turns remote access on (`ui.allowed_hosts` for extra Host names such as the PC's
    Tailscale name; `ui.host` / `--host` for another bind address). Then every device, this PC included, signs in
    once on the Turkish login page `/giris`: an HMAC session cookie (HttpOnly, SameSite=Strict, `ui.session_days`
    = 30 days; the raw token never sits in the browser; a new token ends every session; failed logins are limited
    per client; `/cikis` logs out). Scripts may send the token as Bearer or HTTP Basic password. Open without a
    session: `/giris`, `/static/`, and `GET /saglik` from loopback. Without both settings a non-loopback bind is
    refused at start and non-loopback clients get 403. Layout: phone widths (360–430 px) turn list tables into
    cards.
- **CLI** (`python -m kelepir …`):
  - `panel [--host --port --no-browser]` (starts everything: web panel + scheduler + watchers + optional Telegram;
    no command = `panel`; release 1.1: a new install without `profile.yaml` opens the first-run wizard `/kurulum`)
  - `kurulum` (release 1.1: the first-run wizard in the terminal, same questions as `/kurulum`)
  - `analiz <files…> [--metin "…"] [--link URL] [--derin | --hizli]`
  - `tsb-import [--file X.xlsx]`
  - `durum`
  - `test-claude`
  - `kaynak-tara <renew|toyota|otokoc|ford2el|otoshops|intercity|nissan_nic> [--fotografsiz]`
  - `stok-degerlendir [--kaynak K] [--limit N] [--fotografsiz]` (quiet "Mevcut stok" verdicts for stored corporate
    listings that never got one; idempotent; also runs after every first crawl and once after start)
  - `stok-degerlendir --hepsi [--kaynak K] [--limit N]` (every stored listing re-evaluated with the current rules,
    silently: no Telegram, no AI, no photos; an unchanged verdict gets no new row; run after a rules change such as
    U15–U21 to clean the panel)
- **Watched folder input:** `%USERPROFILE%\Downloads\Kelepir\gelen\`.
  - A subfolder = one listing. Loose files arriving within 90 s of each other = one listing.
  - Chrome extension capture folders (`<capture-id>\` with `meta.json`) follow §4.4; a result-page capture holds
    many listings.
  - After processing, files move to `Downloads\Kelepir\islenen\<tarih>_<marka-model-yil>_<id>\` together with
    `rapor.html` (and the ekspertiz PDF if any). This folder belongs to the user; the app never prunes it (D12).
  - Create the folders on first run.
- **Notifications:** panel always. Telegram if `telegram.enabled` and the token + `chat_id` (entered in Ayarlar) are
  configured (api.telegram.org is reachable from the PC; verified). Windows toast is optional (skip if it needs extra
  deps).
- **Connectivity verified from the PC (2026-11-29):** api.telegram.org, tsb.org.tr JSON endpoints,
  renewturkiye.com, toyota.com.tr, otokocikinciel.com, fordikinciel.com, otoshops.com, intercity2.com,
  ikinciel.nissan.com.tr (`docs/research/more_sources.json`, 65 requests with the app's own client), hc-ping.com,
  imap.gmail.com:993 (TLS 1.3), PyPI.
- **Scheduler runs only while the app runs** (PC on). Missed digests and backups are caught up at start. Server
  migration: §9.
- **Secrets locally:** `data/secrets.yaml` (gitignored, created from `config/secrets.example.yaml`); never logged,
  never passed to claude. `KELEPIR_SECRETS_FILE` may point elsewhere (server: `/run/secrets/kelepir_secrets.yaml`);
  the app never creates or rewrites such an external file.

## 1. Non-negotiables

1. **Never send any request to sahibinden.com, arabam.com or their subdomains** (Cloudflare + ToS), nor to shbdn.com
   (sahibinden's static CDN), nor to the other browser-only Gözcü sites borusannext.com and spoticar.com.tr
   (decisions.md U12, U20). The shared HTTP client (`kelepir.net.http`,
   `NEVER_FETCH_DOMAINS`) raises `ForbiddenDomainError` for these hosts, also on a redirect hop; unit-tested; the
   claude WebFetch deny rules list them too. Alert e-mail links, extension row links and photo URLs are never
   followed; IDs are parsed from the URL string.
2. Compliant inputs only: IMAP (saved-search alerts, MacroDroid push mails, favourite notifications); the **7
   corporate sources** whose robots.txt and terms allow it (Renew, Toyota Xchange, Otokoç 2. El, Ford 2.El,
   Otoshops, Intercity 2.El, Nissan İkinci El Konya; §4.3), polite and stopped for ≥ 24 h on any bot challenge;
   Telegram, panel, CLI and watched-folder user submissions; the Chrome extension (user-triggered, one page per click,
   never navigates or fetches by itself; §4.4); exception (U12, U20): the extension's Gözcü mode, in the user's
   own visible Chrome on a separate Windows VM, reloads only the search tabs the user chose to watch on the four
   browser-only sites (sahibinden, arabam, Borusan Next, Spoticar), at a fixed interval inside the active hours;
   it reads pages 2–3 only while every row of the page before was new, and opens a capped number of new
   model-list listings in the same tab and navigates back (at most 3 per refresh on sahibinden/arabam, 2
   elsewhere, 8 per site per hour, ≥ 20 s apart, fixed timing). It never clicks, types or solves anything, checks
   every page for a wall and stops at any challenge/login wall until the user solves it by hand.
   No stealth browsers, proxies, CAPTCHA solvers, signed mobile APIs, no fingerprint changes, randomised timing
   or simulated user input, no work-around of a block.
3. Rules decide R (reject) deterministically. **The AI can never upgrade a verdict**; it may only downgrade or add
   flags. Final category = stricter of rule verdict and AI verdict.
4. Keyword matching is phrase-based on token boundaries with Turkish suffix lists and **negation detection**
   ("ağır hasar kaydı yoktur", "LPG yok", "-sız/-siz", "değildir", "bulunmamaktadır" must NOT trigger). Never raw
   substrings ("pert" ⊄ "ekspertiz", "sel" ⊄ "bireysel"/"Selçuklu", "direk" ⊄ "direksiyon"/"direkt", "şasi no").
5. Telegram is the only notification channel; the bot answers only the configured chat_id.
6. Personal use only; KVKK: drop seller names/phones/staff GSM/motor numbers at ingestion, mask VINs (last 3
   characters), store photos of the car only (never seller avatars or profile pictures); keep no raw page copies
   under `data/` beyond 14 days (the user's own `Downloads\Kelepir\islenen` is not pruned, D12).
7. Secrets only in `data/secrets.yaml` on the PC and in `/data/secrets.yaml` or `/run/secrets/*` on the VM (never in
   the repo, never in the env passed to `claude`; `claude` is denied Read on them).
8. `ANTHROPIC_API_KEY` must never be set for the claude subprocess (it would bill the API instead of the
   subscription). Never use `--bare` (it ignores OAuth).

## 2. Runtime architecture

Single Python 3.12 process, `asyncio.run(main())`:
- python-telegram-bot v21+, started manually (`app.initialize(); app.start(); app.updater.start_polling()`), not
  `run_polling()`. AIORateLimiter.
- APScheduler `AsyncIOScheduler(timezone="Europe/Istanbul")`, coalesce=True, misfire_grace_time=3600, startup
  catch-up for missed 07:45/21:30 messages. (Do not also use PTB JobQueue.)
- `aioimaplib` IDLE task (Gmail).
- Corporate source pollers (one scheduler job each; one fetch at a time per source).
- Job workers: 2 lanes for `claude` (lane U = user submissions/replies, lane A = automatic). Lanes U + A together use
  at most `claude.max_concurrent` (2) processes and lane A never takes the last one. Inline EXTRACT of user material
  has **one extra slot of its own** (D10), so a screenshot verdict never waits for deep analyses: at most 3 claude
  processes at once.
- uvicorn task for the panel. The Chrome extension needs no API (folder drop, §4.4).
- Folder watcher task (restarted with back-off if it dies; its state, e.g. files that could not be moved yet, shows
  on Durum).
- Blocking/CPU work (PyMuPDF, openpyxl, image tiling) via `asyncio.to_thread`.
- DB: SQLite WAL via a single writer (aiosqlite connection + write queue), `busy_timeout=5000`,
  `synchronous=NORMAL`; never hold a transaction across an `await`.
- Watchdog: event loop writes a heartbeat every 10 s; a thread checks; stale >120 s → `faulthandler.dump_traceback`
  + `os._exit(1)` (Docker / `Kelepir-Baslat.cmd` / the Windows supervisor restarts).
- Instance lock `data/kelepir.lock` (one app per data folder); running jobs hold a lease (refreshed every 30 s,
  orphaned after 120 s, swept every 5 min).
- Container: `TZ=Europe/Istanbul`, tzdata installed.

## 3. Data model (SQLite, migrations `src/kelepir/db/migrations/NNN_*.sql`, `PRAGMA user_version`, auto `VACUUM INTO` backup before migrating)

- `vehicle(id, plate_norm UNIQUE NULL, vin_mask NULL, created_at)`
- `listing(id, source, source_listing_id, url, visibility CHECK IN ('full_inventory','alert_only','user_submitted'), vehicle_id NULL, make, model, body, package_text, engine_text, fuel, gearbox_raw, gearbox_class, model_year, first_reg_year NULL, km, city, district, seller_type CHECK IN ('corporate_fixed','gallery','private','unknown'), first_seen, last_seen, UNIQUE(source, source_listing_id))`
- `observation(id, listing_id, observed_at, price_raw, price_status, price_cash, km, channel)` — append only when changed
- `fact(id, listing_id, field, value_json, source CHECK IN ('listing','report','seller_phone','photo','user','corporate_json','alert_mail'), evidence, confidence REAL, created_at)`
- `attachment(id, listing_id, kind, path, sha256, created_at)` — kind = `gorsel` (screenshots/tiles), `pdf`,
  `ekspertiz`, `metin` (PII-scrubbed text), `dosya`, `photo` / `photo_thumb` (the car's own photos, U8); `path`
  relative to the data dir (POSIX). Photos: `data/foto/<listing_id>/NN.jpg` (≤ 1280 px, re-encoded JPEG, EXIF/GPS
  dropped; `01` = main photo) + thumbnail `NN_k.jpg` (≤ 480 px). Corporate listings that pass F1–F4: the main photo
  and up to 3 more, downloaded by a background worker only from the source's own hosts through `kelepir.net.http`
  (a bot challenge starts the source's 24 h back-off); extension captures: the `foto-NN` files. Photos are the car
  only: never seller avatars, logos or ads; marketplace photos only ever arrive as extension files.
- `evaluation(id, listing_id, stage CHECK IN ('quick','deep'), filter_failed NULL, category, reasons_json, fair_value_json, negotiation_json, scores_json, created_at)`
- `job(id, listing_id, lane CHECK IN ('U','A'), kind CHECK IN ('extract','analyze','model_research','test'), priority, state CHECK IN ('pending','running','done','failed','parked'), idem_key UNIQUE, attempts, park_until NULL, error NULL, created_at, updated_at)` — on startup the instance-lock owner fails jobs already claimed 3 times and puts the other `running` jobs back to `pending`; a running job holds a lease (30 s refresh, orphaned after 120 s)
- `outbox(id, dedupe_key UNIQUE, chat_id, kind, payload_json, state CHECK IN ('pending','sent','failed'), message_ids_json, created_at, sent_at)`
- `intake_session(id, chat_id, opened_at, closed_at NULL, listing_id NULL, items_json)`
- `processed_email(uidvalidity, uid, message_id, received_at, kind, PRIMARY KEY(uidvalidity, uid))`
- `tsb_value(brand_code, type_code, model_year, amount, brand_name, type_name, file_rev, PRIMARY KEY(brand_code,type_code,model_year,file_rev))` + `tsb_file(rev, month, downloaded_at, sha256)`
- `model_research_cache(key PRIMARY KEY, content_json, created_at)` — 7-day TTL
- `source_health(source, state, last_ok_at, last_error, expected_gap_s)`
- `user_outcome(listing_id, outcome, note, created_at)` — "satılmış / cevap yok / X'e iner / ekspertiz gönderecek", "Geç" reasons
- `settings_override(key PRIMARY KEY, value_json, updated_at)`

Fuzzy matching only proposes `vehicle` links with a confidence; it never merges listings. A km decrease is R only on
documented evidence (report/TÜVTÜRK/user), otherwise F2 + question, and only when the plate matches.

## 4. Inputs

### 4.1 Telegram intake session (Phase 1a)
- Opened by a link or the first media item; collects items by `media_group_id`, replies, files arriving within 90 s;
  closes on 90 s inactivity, `/bitti`, or the inline "Analiz et" button.
- Link handler: allowlisted corporate domains → fetch & parse with the matching source (§4.3): renewturkiye.com,
  toyota.com.tr, otokocikinciel.com, fordikinciel.com, otoshops.com, intercity2.com, ikinciel.nissan.com.tr
  (subdomains included; `settings.http.corporate_domains` may narrow the list, never widen it). robots-disallowed
  paths are never fetched, even when the user sends such a link; Ford 2.El, Otoshops, Intercity and Nissan links are
  fetched without query string or fragment. Any other site → "desteklemiyorum" + the supported list.
  sahibinden/arabam/shbdn links → **never fetched**: parse listing ID + slug words, look up DB ("09:12 arabam
  e-postası, ön karar …"), reply within 10 s with a checklist: bilgi tablosu, boya/değişen şeması, açıklama,
  ekspertiz — "dosya olarak gönder" (Telegram compresses photos) or "eklentiyle gönder" (§4.4).
- Image auto-classification by Claude EXTRACT: ilan_bilgi / boya_semasi / aciklama / ekspertiz / arac_foto /
  sonuc_listesi.
- Scrolling screenshots: slice at native width into overlapping tiles ≤1568 px tall (Pillow).
- PDFs: PyMuPDF text layer first (normalise split Turkish glyphs); render pages to PNG when no text layer.
- Result-list screenshots: extract rows → triage reply ("bu ekrandaki 8 ilandan 2'sine bak: …"); store rows as comps
  with channel `user_screen`.

### 4.2 IMAP (Phase 1b)
- Dedicated Gmail (app password). User forwards sahibinden/arabam mails there (original From + HTML kept).
- MacroDroid push mails (`docs/kurulum/04-macrodroid.md`): subject `[PUSH] {not_app_name}`, body two lines
  `{not_title}` / `{notification}`. An optional third time line and the older labelled body (`uygulama:`, `başlık:`,
  `metin:`, `zaman:`) are read too; unreplaced MacroDroid placeholders (`{not_title}`) count as missing.
  - Routed **by the subject prefix only (D6)**: `[PUSH]` or `[KELEPIR-PUSH]`, any case, also behind forward/reply
    prefixes (`Fwd:`, `İlt:`, `TR:`, `RE:` …); never by sender (MacroDroid sends from the user's own account).
  - Only sahibinden/arabam saved-search and favourite notifications (new listings, price drop, removed) become rows
    (row-level, `alert_only`, channel `imap`). Chat messages and campaigns are dropped without keeping their text
    (KVKK). A push without a price or a listing link only counts ("3 yeni ilan").
- aioimaplib IDLE; on every connect `UID SEARCH UID <last+1>:*` catch-up before IDLE; re-issue IDLE every 20–25 min;
  fallback polling every 5 min; `processed_email` for exactly-once.
- Router: push subject first (above), then original sender/subject: arabam alert, sahibinden alert, favourite
  price-drop/removed, unknown.
- "Pass-through" parser first (format-agnostic): regex all sahibinden/arabam listing URLs/IDs + nearest title/price
  text → rows. Specific parsers later from real samples (fixtures). Compare "N yeni ilan" counts with parsed rows
  (truncation warning).
- Alert when no marketplace mail for 36 h (learned later).

### 4.3 Corporate sources (Phase 2, 7 sources) — first crawl = CURRENT STOCK, evaluated quietly (U7)

| Source (`ListingSource`) | Site | Discovery | Detail data | Every |
|---|---|---|---|---|
| `renew` Renew | renewturkiye.com | cheapest-first list pages (`sort=priceasc`) up to the F2 ceiling `price.band_max`; the list pages carry the full car JSON, so no detail request is needed (the sitemap cannot drive a diff: no removals are reported) | `__remixContext` JSON: plaka, masked şasi, km, vites, satisfiyati, hasaradedi, hasartutari (= tramer), ekspertizdosya PDF, eksper* panel codes → part statuses, rehin/haciz, `binek_ticari`; personelgsm etc. dropped | 120 min |
| `toyota` Toyota Xchange | toyota.com.tr | `sitemap-cars.xml` diff | HTML-escaped JSON state div on `/ikinci-el/arac-detay.*` (JSON-LD as fallback); `vehicleStatus` Rezerve/Satıldı → `extra.reserved` / `sold`; never `/api/` or `/search` | 240 min |
| `otokoc` Otokoç 2. El | otokocikinciel.com | `sitemap/adverts.xml` diff | JSON-LD + page data + paint-diagram labels (Plaka No, Boya/Değişim Özeti); unmarked diagram parts = "Belirtilmemiş" (unknown, never original); "Rezerve Edildi" badge → `extra.reserved`; `/api/` disallowed | 120 min |
| `ford2el` Ford 2.El (B2EL platform) | fordikinciel.com | `sitemap.xml` (~1,200 URLs, no lastmod) diff on new ids; the URL slug prefilter skips light-commercial bodies, EVs, non-car makes and old model years without a request | JSON-LD Car, "Model Tipi" table, plate, site-masked VIN, 13-region `#EkspertizTable` (paint status + minor marks); no tramer block (tramer stays unknown) | 240 min |
| `otoshops` Otoshops (ALJ, B2EL) | otoshops.com | `sitemap-araclar.xml` (~300 URLs, slow server: longer timeout) diff | hidden data div (price, km, `data-situation` STOKTA/REZERVE), info table, rehin/haciz, TRAMER claim lines (`KZn: dd.mm.yyyy <amount> TL`, `BEDELSİZ` = 0 TL), 13-region map; price 0 = hidden → price unknown (asked, never an F2 reject) | 240 min |
| `intercity` Intercity 2.El | intercity2.com | public JSON search `/api/search/?fiyatMin=&fiyatMax=&siralama=fiyat-artan&sayfa=N`, filtered by the F2 band; with `sources.intercity.makes` (U33) `/api/search/?marka=<slug>&siralama=fiyat-artan&sayfa=N`, every page (cap 25), no band, plus `/api/filter/` to confirm an empty brand | `/api/detail/?no=`: 13-part ekspertiz, tramer free text (`HASAR KAYDI: …`); every car is the company's ex-rental fleet → `fleet_rental` fact (a note, U1); the HTML page `/arac/{no}/{slug}` is the listing link, only the API is requested | 180 min (U33: 15), ≤ 10 details |
| `nissan_nic` Nissan İkinci El (Konya, Çelik) | ikinciel.nissan.com.tr | one server-rendered list page `/ikinci-el/konya`, requested cookie-less | `/ikinci-el-detay/{slug}-{id}`: 15-part damage map (CSS sprite codes); no plate, VIN or tramer (de-dup by make/model/year/km/price) | 240 min, ≤ 10 details |

Not used: 2plan, SUV Market, Ayvens (settings sections exist, `enabled: false`, no reader yet). Never crawled by
the app: Borusan Next (Cloudflare challenge even on robots.txt), Spoticar, letgo, fiat.com.tr's used-car pages
(bot protection), ikinciyeni (terms forbid copying), araba.com (robots.txt), aggregators that copy
sahibinden/arabam listings (research: `docs/research/more_sources.md`). Since U12 (2026-11-30) Borusan Next and Spoticar are **browser-only sources** like
sahibinden/arabam (`ListingSource` `borusannext`, `spoticar`; the Gözcü site list of U20): only the user's own
Chrome reads them (extension click or the Gözcü, §4.4); the server never requests them.

Common rules (`sources/base.py`, `sources/blocking.py`, `sources/registry.py`):
- Every request goes through `kelepir.net.http` (UA `KelepirRadar/1.0 (kisisel kullanim)`, per-host minimum interval
  2.5 s, denylist checked on every hop) and only to the source's own domains (`allowed_domains`, plus a document host
  such as a PDF CDN where needed). robots.txt `Disallow` paths are never requested; Ford 2.El, Otoshops, Intercity and
  Nissan URLs never carry a query string other than the documented search API.
- **Budget per run:** at most `max_details_per_run` detail requests (20; Intercity and Nissan 10), `delay_s` apart
  (2.5–3 s), conditional sitemap requests (ETag / Last-Modified, a 304 keeps working through the backlog). Order:
  new → changed → never-processed backlog (newest first). A run stops after 3 consecutive errors or on any
  403/429/503. A 404/410 detail page means the car is gone (sold).
- **Bot challenge → at least 24 h without a single request:** a Cloudflare challenge (`cf-mitigated` on
  403/429/503), a "Just a moment..." page, a Cloudflare block page, Akamai "Access Denied" (403/429/503) or Akamai
  "Challenge Validation" stops the run at once. `source_health.state = blocked`, back-off until
  `app_state sources.<name>.blocked_until` (≥ 24 h); listings fetched before the challenge are kept. A block is never
  worked around: no User-Agent rotation, cookies, proxy or retry.
- **Redirects:** the shared client checks every hop; a hop to a denylisted host raises `ForbiddenDomainError` (the
  target is never requested). The B2EL sources never follow a redirect by themselves: a hop is taken only when its
  target passes the source's own URL rules (same site, query-less, not robots-disallowed; at most 3 hops), otherwise
  the detail page counts as gone.
- **First crawl = current stock (U7; replaces the old "baseline: store only, no evaluation").** Every listing that is
  already online when a source is first crawled (`extra.baseline = true`, also for backlog items discovered in that
  crawl) is stored **and evaluated quietly**: F1–F5 run as for any listing and the verdict is saved with
  `scores.extra["current_stock"] = true` and delivery silent, so the panel shows it as "Mevcut stok"; nothing goes to
  Telegram (no loud alert, no bundle) and no automatic F6 runs (the user can request one). Listings that appear after
  the first crawl are new and follow the normal delivery rules. `kelepir stok-degerlendir` (also after every first
  crawl and once after start) catches up stored listings that never got a verdict. An empty first list never
  completes the first crawl (it would turn the whole stock into "new" listings next time).
- **First-run budget (initial phase):** until every URL of the current listing has been processed once
  (`app_state sources.<name>.initial_done_at`), a run may fetch up to 400 detail pages (`FIRST_RUN_BUDGET`,
  overridable per source with `first_run_max_details`; never below `max_details_per_run`), still `delay_s` ≥ 2.5 s
  apart and with the same stop rules; listings are handed to the pipeline in batches during the run, and a URL counts
  as processed only after its listing was delivered. Sources whose discovery already carries the full data (Renew
  list pages, Intercity search rows) need no detail requests. A parser upgrade (`parser_version`, e.g. photos added)
  puts the processed URLs of the current listing back into the backlog once.
- **Daily re-check:** tracked listings and listings whose latest verdict is ✅/📞/⚠️ are fetched again once a day
  (at most 6 per run) when the discovery cannot see their changes (sources without a version marker while still
  listed; partial discoveries such as Renew below the price ceiling or Intercity's band when not seen); a price-only
  ❌ (row 10) every 3 days on the unversioned sources. A changed data fingerprint makes the listing `changed`
  (alert-worthy), otherwise `recheck`. Listings that left a complete listing or answered gone are marked removed and
  drop out of "Mevcut stok". Listings still listed get `listing.last_seen` refreshed every run (they stay in the
  45-day comps window and the price/km chart although their unchanged pages are not fetched again).
- **Photos (U8):** each source stores up to 8 car-photo URLs in `extra.photos` (main photo first; logos, avatars,
  advisor pictures, banners and damage diagrams dropped, size variants counted once, marketplace hosts never kept);
  the pipeline downloads the main photo and up to 3 more for listings that pass F1–F4 (§3).
- `seller_type=corporate_fixed` for all seven (negotiation prior 0–2 %). Detail URLs are linked to listings in table
  `source_url`, which also keeps the version marker (sitemap lastmod or a data fingerprint).
- KVKK: staff names/GSM, dealer phones and e-mails and engine numbers are never read; VINs keep only the last 3
  characters (or the site's own mask), plates only their normalised form.

### 4.4 Chrome extension (built: extension 1.3.0, folder drop)
Design: the extension never talks to the app or to any server. One click ("Kelepir'e gönder", toolbar button or
Alt+Shift+K) saves the open tab through `chrome.downloads` into the watched folder; the app's folder watcher picks it
up (§0.5). It never navigates, refreshes or fetches a page by itself (the Gözcü below is the only exception); it
only reads the page the user has open, and downloads only that page's report PDFs and the car photos it already
shows. Install: `docs/kurulum/06-eklenti.md`; format (binding for both sides): `extension/FORMAT.md`
(`kelepir-capture/1`, format 1.3).
- **Gözcü mode (U12, U20):** in a separate Windows VM the user opens a filtered search (newest first, no login) on
  one of the four browser-only sites (sahibinden, arabam, Borusan Next, Spoticar) and clicks "Bu sekmeyi izle"
  (host permission asked on that click). Each watched tab is reloaded at a fixed interval inside the active hours
  (07:00–24:00); default per site: sahibinden 20 min, arabam 20 min, Borusan Next 45 min, Spoticar 45 min,
  adjustable per tab in the popup (5–60); first refreshes staggered; no randomness.
  - **Pagination (U20):** when every row of page 1 is new, page 2 (page 3 at most) is read as well, stopping at the
    first already-seen row; then the tab returns to the saved search. Only the page parameter of the saved URL
    changes (every filter stays); each page's new rows are their own capture.
  - **Detail reading (U20):** new listing ids (never re-priced ones) whose title or link names a model of the
    user's list (`extension/lib/models-whitelist.js`, generated by `extension/tools/make_whitelist.py` from
    `config/models.yaml`: every P1/P2 family and the favourites of U19 with their model years, X model names
    excluded) and whose row price, when shown, is inside the F2 band wait in a per-site queue (24 h, at most 40;
    news first, favourites first, then P1, then P2). After a refresh the Gözcü opens them in the watched tab one by
    one, captures each like a manual `ilan` capture without screenshots or PDF downloads (page text, `GİZLİ
    BÖLÜMLER`, `HASAR ŞEMASI`, `ALANLAR`, up to 6 photos `foto-01…06`, every report link) with the header lines
    `Gözcü detay: evet` and `Satır URL: <row link>` (folder `<stamp>_<site>_<listing id>`), and navigates back to
    the saved search URL. Caps: at most 3 listing pages per refresh on sahibinden/arabam and 2 on Borusan Next /
    Spoticar, at most 8 per site in any 60 minutes, ≥ 20 s between two pages it opens; the first scan of a new
    watch opens nothing at once (its rows wait in the queue). It never clicks, types or scrolls (no "telefonu
    göster") and runs the wall check on every page; an HTTP 404/410 or a redirect away from the listing counts as a
    removed listing (skipped).
  - A challenge/CAPTCHA/login/access-denied/HTTP-error page (search or listing) stops the tab
    (`dogrulama_bekliyor`) until the user solves it and clicks "Yeniden başlat".
  - Result captures carry only rows not sent before (a new listing id, or a known listing whose price changed),
    `Gözcü: evet`, row thumbnails `foto-<listing id>.*` and `rows.json`; the first scan of a new watch is marked
    `Gözcü ilk tarama: evet` and evaluated quietly ("Mevcut stok"). Status captures `<stamp>_gozcu-durum`
    (`gozcu-durum.json`) report every state change and a heartbeat every 30 min.
  - App side: `kelepir.ingest.gozcu`, `Pipeline.process_gozcu`, `kelepir.app.gozcu` (alerts: one per
    verification/error incident, reminders every 2 h, a recovery note, "Gözcü sessiz" after
    `gozcu.silence_alert_min` = 45 min without news inside the active hours; minimal mode keeps only the wall and
    silence alerts, U14). A detail capture (`Gözcü detay: evet`, channel `gozcu`) is read like a manual listing
    capture but is **not user-sent**: it is merged with the listing of its row (`Satır URL`), gets the full
    evaluation and the normal card policy (§8), never makes a listing "Mevcut stok"; a page whose text gives no
    listing goes to "Değerlendirilemeyenler" (U21); `app.gozcu.record_detail` keeps the last detail time and the
    daily count per site for Durum. Captures and tabs of the two removed sites are ignored. Processed Gözcü folders
    go to `data/raw/gozcu/<date>/` (14 days), never to `islenen`. Setup: `docs/kurulum/07-gozcu.md`; format: `extension/FORMAT.md` "Gözcü".
- Folder `Downloads\Kelepir\gelen\<capture-id>\`, `<capture-id>` = `yyyyMMdd-HHmmss_<site>[_<ilanNo>]` (Istanbul time):
  `sayfa.txt` (header incl. `URL:`, `Site:`, `İlan no:`, `Sayfa türü: ilan|liste`; page text; marked sections),
  `ekran-01.jpg` … (≤ 10 screenshots, top of the page first; they stop if the user switches tab or page),
  `foto-01.*` … (`ilan` only: the listing's own photos, popup option, default 8, 0–15; never logos, icons, avatars,
  ads or similar-listing pictures; the app stores them as `photo` attachments, §3), `ekspertiz-1.pdf` … (`ilan` only, ≤ 3, real PDFs only; other report links go to
  `meta.report_links`), and **last** `meta.json` (completion marker: schema `kelepir-capture/1`, 14 keys, `url` =
  canonical listing link, `files[]` with kind `text|screenshot|photo|pdf`).
- `sayfa.txt` sections: `GİZLİ BÖLÜMLER` (hidden boya/değişen/tramer/ekspertiz tab texts), `HASAR ŞEMASI (sayfa
  kodundan)` (13 parts read from the paint-diagram CSS classes `original*`, `local*painted*`, `painted*`,
  `changed*`; trusted as listing-sourced part statuses, they override EXTRACT's reading of the same parts), `ALANLAR`
  (`Label: Value`), `RAPOR BAĞLANTILARI`; on result pages only `LİSTE SATIRLARI`.
- **Page kinds.** `ilan` (detail page) → one listing: `RawInput(files=sayfa.txt + ekran-* + ekspertiz-*, text,
  links=[meta.url] + report_links, note)`; `foto-*` files are the car's photos (attachment kind `photo`, fact source
  `photo`), never treated as listing-text screenshots; `files[].url` is provenance only and never fetched.
  `liste` (search results, favourites, a dealer's list) → one row-level listing per `LİSTE SATIRLARI` line
  (`url | başlık | fiyat | yıl | km | renk | il / ilçe | ilan tarihi | kimden`, ≤ 100 rows), keyed by the row URL
  (source + listing id parsed from the URL string; "ilan tarihi" resolved to a date relative to the capture; make
  and model come from the row URL's slug words when the row title leaves them out, as sahibinden's table does for
  a search filtered by make/series), like
  result-list screenshot rows (`alert_only`, `row_level`, channel `user_screen`); they are comps and are judged
  with the row thresholds (decision row 5 "ilanı aç, ekran görüntüsü at" → the user opens the listing and captures
  it as `ilan`).
- **"Son 15 gün" workflow (U7):** on sahibinden/arabam the user opens the saved search, selects the listing-date
  filter "son 15 gün" (plus price/gearbox filters, 50 rows per page where offered), scrolls to the bottom and clicks
  once per result page. Nothing is ever requested from those sites by the app.
- **Watcher rules:** a capture folder is ready only when `meta.json` parses with the right schema (a leftover
  `*.crdownload` then no longer blocks it); without `meta.json` it is processed after 5 minutes without change and
  without partial downloads, with a warning; files that arrive later are moved next to the processed ones without a
  second analysis.
- KVKK: phone numbers are scrubbed from all text by the extension; seller names are dropped at ingestion by the app
  (personal `ALANLAR` labels are skipped); screenshots and photos are not scrubbed, so only car photos are kept:
  re-encoded without EXIF/GPS under `data/foto/` (no automatic retention yet).
- Not built (superseded by the folder drop): the HTTP POST to the panel over Tailscale with a bearer token
  (`secrets.extension.bearer_token` exists, unused; the panel's POST guard would need an exemption for it).

## 5. Normalisation

1. `price_status`: nakit | kdv_haric (×1.20) | pesinat | kredili | takasli | placeholder (1.111.111, 1.234.567,
   999.999, 1 TL …) | belirsiz. Only nakit/corrected prices enter F2. "Takas olur" is NOT a flag; "fiyat takasla
   geçerlidir" is takasli.
2. Text: Turkish folding (ı→i, ş→s, ğ→g, ç→c, ö→o, ü→u) for matching only; fix "1,5", "MULTIDRIVES", "XTRONIC",
   run-together words; "AT" only as a whole word (STATION, LAUREATE traps).
3. Gearbox classification: primary = `models.yaml` variant table (family + engine + model-year range →
   options ⊆ {torque_converter, cvt, e_cvt, dct_wet, dct_dry, amt}); then tokens; the listing gearbox field is the
   weakest signal ("Yarı Otomatik" is NOT an AMT signal; "Otomatik" may be an AMT).
   - Accept tokens: e-CVT, HYBRID (Toyota), MDS, Multidrive(S), CVT, X-Tronic, XTRONIC, IVT, AT, A/T, AT6, 6AT, AT8,
     8AT, AT9, 6S AT, 8S AT, EAT6, EAT8, EDC, EDC6, EDC7, DCT, 7DCT, DDCT, TCT, DSG, S tronic, Tiptronic, e:HEV.
   - Reject (AMT) tokens: M/M, MM, M-M, MMT, MultiMode, i-Shift, Auto6R, 2-Tronic, BMP, BMP6, ETG, ETG5, ETG6, EGS,
     MCP, MCP6, Sensodrive, Easy-R, Easy R, ESASY-R, Quickshift, Easytronic, Dualogic, Selespeed, Durashift, ASG,
     AGS, AMT, 5AMT, Softouch, Softip, Allshift, MTA, SMG.
   - Mild hybrids are classified by tokens only (Fiat 500/Panda Hybrid, Suzuki SHVS, Hyundai/Kia iMT, Ford mHEV are
     manual).
   - Only AMT exists for the variant → F3 fail. Only AT/CVT exists → accept without token. Ambiguous → `unknown` +
     question (does not fail F3).
4. LPG (F4): tokens LPG, LPG'li, LPG takılı, ruhsata işli, ECO-G, Bi-Fuel, otogaz, BRC, Prins, Landi Renzo, Atiker,
   Tomasetto, Lovato, Stag, KME, Zavoli, Romano, LPGTEC, fuel field "Benzin & LPG"/"LPG-Benzin", Honda "Eco" trims
   (factory LPG). Negation-aware. "LPG söküldü/iptal" → reject (configurable). For petrol non-hybrid cars, ALINIR
   requires fuel exactly "Benzin" and no LPG cue (text or photo); otherwise ARA "LPG var mı / oldu mu?".
5. Keyword engine: see §1.4. Scan only title + description. Keyword alone → F2 flag + Claude verification; direct R
   only for unambiguous positive phrases ("pert kayıtlı", "çekme belgeli", "ağır hasar kayıtlıdır", "sel hasarlı").
   Suffix lists per keyword (e.g. sel|selden|sel hasarlı|sel görmüş).
6. Generation/variant: variant×model-year availability derived from TSB (a type code with a value in that year
   existed). Generation needs ≥2 agreeing signals (model year, TSB type/package names, km/year plausibility, Claude
   photo cues). ±1 year mismatch → "yıl teyit" flag (never silent drop). Separate `model_year` vs `first_reg_year`;
   re-run valuation with model_year−1; if that fails the threshold → ARA "model yılı/ilk tescil?". If the generation
   decision changes tier or X status → no ALINIR until confirmed. Known traps: 2021 automatic Egea does not exist
   (verify with TSB); Egea 1.3 Multijet automatic never existed; Clio 6 (1.2 TCe EDC, MY2025+) vs Clio 5; Megane 3 vs
   4 in 2016; Corolla E170 vs E210 1.6 MDS in 2019.
   - **Price refutes a generation (K3, adopted 2026-11-30):** r ≤ −20 % (tunable in rules.yaml `extensions`) while
     another generation or an X entry of the same model lies within ±1 model year → F2 "nesil/model yılı teyit" +
     question; no ✅ until confirmed (golden 069 "CLIO 1.2 TCE EDC 2025 @ 950k").
   - Package (trim) names (K4, not in the adopted list D9; implemented by the round-2c rules code, pending the main
     session's confirmation): a trim of models.yaml `generation_hints` that only the stated generation has is one
     more agreeing signal; a trim of another generation keeps that generation open (F2 "nesil teyit", no ✅). The
     known trim traps are also models.yaml data entries (`impossible: corolla_e170_trim_after_2018`, X
     `megane3_2016_touch_plus`).
   - Only an engine-matched variant asks TSB whether it existed that year. When every variant of a family is excluded
     by its tokens, the car is unlisted (P4, flag `variant_not_listed`) and the family's gearbox table is not
     applied.

## 6. F5 rules

### 6.1 Damage table (`config/rules.yaml`, data not code)
Levels: R reject · X exception (only small C/D pillar work) · F2 → ARA with an exact question · F1 note + price
penalty · A accept. Structural set = SEDDK 2025/12 Ek-1 (şasi kolları, taban ile marşpiyel, tavan sacı ve
traversleri, orta direk, ön göğüs sacı, airbags/safety systems, main wiring, EV battery) + user rules.

| Part | A | F1 | F2 (→question) | X | R |
|---|---|---|---|---|---|
| Hood (motor kaputu) | original | PDR | declared original but 160–250 µm; sökülüp takılmış; belirtilmemiş | — | declared/reported paint/local paint/replaced; ≥250 µm; ≥ base+50 AND ≥40 µm above both front fenders |
| Roof | original; paintless hail dents (PDR) = a note, not roof work (U15) | — | glass roof replaced; belirtilmemiş | — | any paint/replacement/repair |
| Doors (4) | any | — | door replaced + B-pillar unknown; door replaced + same-side sill only painted (U4: ask whether the podye was repaired) | — | door + B-pillar work; door + same-side sill replaced/cut/welded/straightened |
| Front fenders | paint, local | replaced | replaced + same-side podye unconfirmed | — | — |
| Rear fenders (welded) | local | painted | ≥400 µm | replaced + report says C-pillar & roof rail untouched | replaced otherwise |
| Trunk lid | removed-refitted, local paint, PDR | painted, putty, straightened, replaced (note + question: rear panel and trunk floor original? the ekspertiz checks the trunk area; user calibration #9) | — | — | — |
| Bumpers | any (ignore microns) | front bumper + headlights + front panel | — | — | — |
| A/B pillars | — | — | — | — | any work |
| C/D pillars | — | — | — | small **local paint** only (⚠️ RİSKLİ AMA UCUZ when ≥ 15 % under the market, U15) | paint, putty, repair, weld, replaced |
| Podye, chassis, front bulkhead, roof rails, floor, trunk floor (bagaj havuzu) | — | — | — | — | any work |
| Sill (marşpiyel) | plastic trim | — | outer paint | — | replaced, cut, weld, straightened |
| Front/rear panel | — | removed-refitted | replaced, straightened | — | — |
| Full repaint (komple boya) | — | — | — | — | always (U15: hidden, even when a report shows the hood original) |
| Records | — | fleet/rental history (U1/D8: note + high-km warning, never a reject) | tramer F2 band; system-inferred km drop (plate match) | — | heavy damage, pert/çekme/hurda, flood/fire (D4/K9: F5 row 1, shown as ALINMAZ with the reason, not hidden at F4), airbag deployed/fake, documented km rollback, MA plate |

Patterns: 3–4 painted panels → F1 (a favourite's first 3 painted bolt-on panels are its normal state, U19); a
largely worked body is R and hidden for every model, favourites included (U15, `config/rules.yaml`
`extensions.damage`): ≥ 5 worked body panels (painted + locally painted + replaced, `hide_worked_min`) or ≥ 3
replaced body panels, doors included (`hide_replaced_min`), and a listing text naming ≥ 5 painted parts (keyword
`cok_parca_boyali`); same-side cluster (front fender + doors + rear fender) → F2, with pillar/sill work → R. Listing
vs report conflict → maximum severity wins. "Belirtilmemiş" = unknown, never original.

Every R is **hidden** (U15): the listing leaves the panel's main lists and Telegram and is listed on Elenenler with its
reason; so are a heavy-damage, LPG or flood/fire record, a scam suspicion and every excluded brand/model/engine/
gearbox. Favourites (U19: Toyota 1.8 Hybrid of every body, Clio 5, Megane 4): up to 3 painted bolt-on panels and a
tramer up to 10 % of the kasko value with bolt-on damage only are fine (no block, no question); paintless roof hail
is a note (`rules.yaml patterns.hail_pdr_roof: F1` for every car; "tavanda dolu düzeltmesi" without "boyasız" stays
an F2 question). A replaced rear fender (welded: cutting and sheet replacement) is R since U15, even with a clean C
pillar; C/D pillar straightening or refitting is R, only local paint / PDR stays X.

Listing text (title + description) is a damage source too:
- Part statements ("sol ön kapı boyalı", "sağ arka çamurluk değişen") become listing-sourced damage facts (K5,
  `normalize/damage_text.py`). A painted-panel count without parts ("2 parça lokal boya") that exceeds the parts
  known from the diagram/text, while the text does not declare hood and roof original → F2 + question "hangi
  parçalar, kaput/tavan dahil mi?" (K5, adopted 2026-11-30).
- Roof-rail, front-bulkhead and floor work named in the text ("sol tavan rayında kaynak") is R like the other
  structural phrases (K6, adopted); a vague mention → F2 + question.
- Ekspertiz evidence (K12): a report document (PDF, report photos, a corporate platform's report file, or facts read
  from a report) or a corporate platform's structured inspection that covers hood, roof and the A/B pillars
  (`config/rules.yaml` gate options) counts as an ekspertiz; seller or user statements and the seller's own paint
  diagram on a marketplace listing do not. **Since U18 a missing ekspertiz no longer blocks ✅** when hood, roof and
  pillars are known clean from the listing itself (damage diagram / description); the first action is then
  "📄 Ekspertiz raporu iste". Hood, roof or pillar status unknown → 📞 ARA (row 7 questions). "Known clean" = hood
  and roof original/PDR in the listing's diagram or text, no pillar unknown or under question (a pillar no source
  mentions is no finding: marketplace diagrams never show pillars) and no structural keyword question
  (`rules.yaml extensions.gate.report_optional_when_listing_clean`).
- Diesel clutch / DPF / EGR wear is a near-term cost line, never a reason to block ALINIR (U5, D13).

### 6.2 Paint microns (single function, non-overlapping bands)
Base = median of panels marked original (prefer roof) **that are steel (`config/panel_material.yaml`) and read below
`local_max` (250 µm)** (K7, adopted 2026-11-30: an aluminium out-of-range or a putty reading marked "orijinal" never
enters the base); too few such readings → brand priors: Toyota 70–120, Renault/Fiat 100–145, Hyundai/Kia 90–140, VW
group 120–180. Bands: factory ≤ max(160, base+45); local ≤250; panel 250–400; putty 400–800;
heavy ≥800 or out of range. Panel material table (`config/panel_material.yaml`): out of range on aluminium = unknown.
Ignore plastic. Sills can read ~430 µm from factory. Uniform 170–210 µm with "PPF/kaplama" = film. Microns only
upgrade a status, never clear a reported finding. Tests at 145/160/170/180/250/400/800.

### 6.3 Tramer
ratio = Σ tramer_i / K(same TSB type, model year, claim month) using the TSB archive; CPI fallback multipliers
(year-end → Nov 2026 TL): 2019 ×10, 2020 ×8.9, 2021 ×6.5, 2022 ×3.9, 2023 ×2.4, 2024 ×1.65, 2025 ×1.26. Unknown claim
year → compute for oldest (model year) and newest; straddles a band → ARA "tramer yılı / PARCA sorgusu?". Bands:
<3 % A; 3–10 % F1 + PARCA suggestion; 10–25 % F2 if PARCA/ekspertiz shows bolt-on parts only, else ARA; >25 % X if
bolt-on only, else R. "Tramer yok" ≠ accident-free. Favourites (U19): up to 10 % with bolt-on damage only is fine.

### 6.4 Scores
- Scam (weighted): one decisive signal (deposit request, foreign number, external payment link, "yurt dışında /
  askerde" + shipping/çekici teslim, "güvenli kapora", "noter onayı için kapora") or ≥2 soft signals. Low price alone
  → only a "çok ucuz — doğrula" banner. Same photo + same plate/attributes = duplicate, not scam.
- Motivated seller (no price input): re-listing, price cuts, cues (acil, tayin, taşınma, nakit ihtiyacı, borç).

### 6.5 Valuation (v1)
- TSB import: `GET https://www.tsb.org.tr/InsuranceData/GetMonthList` → `GetInsuranceDataArchiveFile?Year=&MonthId=`
  (MonthId is NOT the calendar month) → `/content/InsuranceExcelFiles/YYYYMMR{n}.xlsx`, sheet "Smarka", title row 1,
  headers row 2 (Marka Kodu | Tip Kodu | Marka Adı | Tip Adı | 2026…2012), whole TL, 0 = n/a. Two encodings
  (sharedStrings and inlineStr). Poll only current + previous month weekly; keep dated snapshots + sha256; accept an
  XLSX sent to the bot; alert if newest month >45 days old. Catalog key `brand_code-type_code`; brands:
  RENAULT (OYAK)=122 (Bursa: Clio, Megane Sedan), RENAULT=123 (imports: Megane HB; exclude E-Tech EV),
  TOFAS-FIAT=100 (Egea), TOYOTA=144. Determine body type first (Corolla sedan vs HB/TS vs Cross). Smooth noisy cells
  across trims/years. Variants map to TSB types through models.yaml `tsb_type_patterns` (token patterns; regex syntax
  is also understood, K10).
- Fair value: y = log(price_cash / K) per family × model year cell + km spline (knots 50k/100k/150k/200k) + seller type
  (corporate_fixed/gallery/private). Shrink toward `config/kasko_ratio_prior.yaml` (per family and model year,
  `by_model_year`; models.yaml `extensions.family_key_aliases` maps prior keys to family keys).
- **Prior seed (calibrated 2026-11-29, `samples/market/calibration/CALIBRATION.md`):** fitted on 1,295 corporate
  listings (Renew, Toyota Plaza, Otokoç; fleet batches counted once: 959) with the app's own TSB match and year
  smoothing; reference = 100k km, clean, damage data present, average corporate seller; cells shrunk family → brand
  group → overall curve, fitted in price space (newer model year at most 3 %/year cheaper at equal km). Applied to
  `config/kasko_ratio_prior.yaml` on 2026-11-30 (proposal `samples/market/calibration/kasko_ratio_prior.proposed.yaml`,
  previous file `kasko_ratio_prior.before.yaml` for a rollback). Examples, ask/K at 100k km:
  - Corolla 1.8 Hybrid sedan 2019–2022: 0.92–0.98 (the old seed said 15–30 % under K);
  - Clio 5 1.0 TCe X-Tronic 2020–2024: 0.92–1.03;
  - Egea 1.6 Multijet 130 DCT 2022–2024: 0.88–0.97;
  - Megane 4 1.3 TCe EDC 2021–2022: 1.01–1.07.
  - km: pooled slope −1.5 % per 10k km (log; family slopes shrunk to the pool), segment factors (1.0, 1.0, 1.0, 0.8,
    0.6) for the segments split at the knots 50k/100k/150k/200k.
  - Seller offsets 0 for every seller type: private asks sit at the corporate level (+1.5 % ± 2 % measured); the
    private discount lives in the negotiation prior below and is never deducted twice.
  - Consistency bands (tests): Corolla Hybrid 2020 at 150k km 0.80–0.90 × K; Clio X-Tronic 2022 0.95–1.05; Egea 130
    DCT 2022 at 120k km 0.90–0.98.
  - Backtest (prior only, 1,295 listings): MAPE 8.6 % → 5.4 %, within ±10 % 66 % → 84 %. Demo Corolla (2020,
    148k km, 1.199.000 TL): fair value 1.171.000 → 1.279.000 TL (r +2.4 % → −6.2 %). Re-run the calibration
    scripts in mid-January 2027 (TSB revision, asks typically +3–4 % in January).
- Damage/tramer effects as fixed priors until ≥ 30 detail rows per family (calibrated): painted bolt-on (hood, door,
  front fender, trunk lid) −1.5 %, replaced bolt-on −3.5 %, painted rear quarter −1.0 %, local paint −0.8 %, roof
  −20 %; tramer without part data −½ of the tramer ratio (at most −5 %). Corporate listings without any damage data
  ask ~4 % less; the app does not deduct that (their hood/roof are unknown, so they become 📞 ARA anyway). Since U17
  the cosmetic work (paint, local paint, PDR, refit) of up to 3 bolt-on panels is not deducted
  (`fair_value.COSMETIC_ALLOWANCE`): the typical asking price of the cohort already carries that much paint; replaced
  panels, rear-quarter and roof work and further painted panels still are.
- σ = max(5 %, pooled shrunk MAD). Output p25/p50/p75 + n + confidence (low if n<8 or TSB-only). Unknown
  package/body → cheapest plausible variant's K + question.
- Comps: alert rows, corporate rows, user list screens. Exclude single user submissions; a fleet batch counts as one
  comp. Row-level (no damage data) r uses the unconditional median.
- **Market and price bands (U17, `config/rules.yaml` `extensions.bands`).** The market = p50 = the typical **asking**
  price of comparable listings (same family/generation, model year, km-adjusted): what the user sees on sahibinden,
  never lowered by a private-seller discount (seller offsets 0; the bargaining margin lives only in the negotiation
  model). r = price_cash / p50 − 1 (linear). Detail-level bands: **⭐ FIRSAT** r ≤ −8 % (`firsat_max`, price
  confidence ≥ medium) · **✅ ALINIR** −8 % < r ≤ −3 % (`alinir_max`) · **📞 ARA** −3 % < r ≤ +5 % (`ara_max`,
  "ara, teklif ver") · **📞 ARA, low priority** +5 % < r ≤ +10 % (`ara_low_max`) only for P1/P2 (`ara_low_tiers`)
  and the favourites (U19) · **❌ ALINMAZ** above, or the budget out of reach even with negotiation. P3/P4 (not the
  user's list): every edge 7 points stricter (`tier_shift`). Low price confidence (n < 8 / TSB-only): never ✅/⭐ on
  price alone (row 9, 📞 "fiyatı teyit et"), the upper edges widen by 2.5 points (`low_confidence_widen`). A listing
  within 1 point above an edge (`edge_tolerance`) takes the better band only when everything else is clean and the
  price is confident. All of Turkey is searched, with no distance cut-off (U2): the distance term (pp from
  `config/cities.yaml`, KGM road distance to the base city chosen in the profile (none = no distance term); same city 0, ≤300 km +2, ≤600 km +4, >600 km +6, unknown
  +4) makes r at most 2 points dearer (`max_distance_pp`) and is never shown (U21); the travel cost stays in the
  cost line. Extension years (models.yaml `extension_years`) keep the normal bands; the reason names the year (D1).
  A row-level listing gets no price verdict (U16: ⏳ İnceleniyor). settings.yaml `thresholds.detail` / `row` are no
  longer used by the decision list (kept for the API); `very_cheap_banner_pp`, `p_budget_alinir` (0.5) and
  `p_budget_ara_min` (0.2) still are.
- Negotiation (separate from r): prior by source/seller (corporate_fixed 0–2 %, gallery 3–5 %, private 5–8 % with a
  2–4 % floor); + re-listing/price cuts/"acil", − "son fiyat/pazarlık yok". Uncertainty band →
  P(final ≤ budget): the budget is `price.budget_after_negotiation` or a favourite group's own ceiling (U19;
  `negotiation.with_budget`). A low price never cuts the
  margin: no 0–3 % cap for r ≤ −10 % and no "never below p25" cap (K1/D3); they survive only as a lever note
  ("piyasanın altında, satıcı az pazarlık yapabilir — hemen arayın"). Calibrate from user outcome taps.
- **Always negotiate (U17):** every ⭐/✅/📞/⚠️ verdict carries `🤝 Teklif` (`valuation.negotiation.offer_plan`,
  `scores.extra.offer`): opening offer = price − max(25,000 TL, 3 %), rounded down to 5,000 TL; target = the expected
  final price kept between the opening offer and the price. "Pazarlığa gerek yok" never appears (the panel and
  Telegram texts replace such a phrase with "pazarlık yine de yapılır").
- **Favourites (U19, models.yaml `extensions.favourites`):** besides the ceiling, no km penalty in the verdict or the
  olur score up to 220,000 km (Toyota 1.8 Hybrid) / 180,000 km (Clio 5, Megane 4), up to 3 painted bolt-on panels,
  a documented bolt-on-only tramer up to 10 % of K and paintless roof hail are fine. Detay shows the near-term
  maintenance reserve of the family for the listing's km (models.yaml `extensions.knowledge.<family>
  .maintenance_reserve`, e.g. Corolla Hybrid from 150k km: engine + inverter antifreeze, e-CVT oil, 12 V battery,
  brake fluid ≈ 30–50k TL, plus the hybrid-battery note: covered by the Toyota Hybrid Health Check until age 10).
- **Olur ihtimali (U19, `rules.olur`, weights rules.yaml `extensions.olur`):** 0–100 for every shown verdict = base
  40 + favourite 20 + condition (25 − 3 per painted − 6 per replaced panel) − open questions − hood/roof unknown −
  tramer + price band (⭐ +20, ✅ +15, 📞 +8, 📞 low 0, ❌ −35; at most +8 with an unconfirmed price) − budget (−10
  tight, −30 out of reach) ± km (favourites free up to their limit); 🟢 ≥ 70, 🟡 40–69, 🔴 < 40.
- Costs line: noter ~4–4.5k (≈+28 % on 1 Jan 2027), GÖS 244 TL, independent ekspertiz ~10–12k, trafik sigortası
  9–38k by step, kasko ~13k, MTV (December purchase: both 2027 instalments; January: one), travel by distance.
- Resale ease: tramer ratio, painted/replaced counts, km at resale, fleet/taxi history, colour, gearbox reputation,
  family liquidity, owner count → "Satış: kolay/orta/zor — engeller: …".

### 6.6 Category decision list (first match wins; grid test asserts exactly one category)

Rules as of 2026-11-30 afternoon (U15–U19, `rules/decision.py`). "Band" = the U17 price band of §6.5; "budget" = the
after-negotiation budget (a favourite's own ceiling, U19). No new `Category` value: ⭐ FIRSAT is an ✅ ALINIR with
`scores.extra.firsat`, ⏳ İnceleniyor a 📞 ARA with `scores.extra.pending_detail`, and a hidden verdict carries
`scores.extra.hidden` + `hidden_reason` (keys: `rules/verdict.py`).

| # | Condition | Category | Shown |
|---|---|---|---|
| 1 | any R (§6.1, U15) | ❌ ALINMAZ | **hidden**: Elenenler "kesin kural: …" |
| 2 | detail level, price_status bait/placeholder | ❌ (quiet) or 📞 "nakit fiyatı sor" (user-sent) | shown |
| 3 | scam score high | 🚨 DOLANDIRICILIK ŞÜPHESİ | **hidden**: Elenenler "dolandırıcılık şüphesi: …" |
| 4 | only X (small local paint on a C/D pillar) and r ≤ −15 % vs the clean market (−capped distance), budget reachable | ⚠️ RİSKLİ AMA UCUZ | shown, silent card |
| 5 | row level only (result row, damage unknown; a row-level placeholder price too) | 📞 ARA = **⏳ İnceleniyor** (U16; question "İlanı açıp … gönderir misiniz?") | shown in its own group, never a card, never ❌ for price or unknown damage |
| 6 | detail known + gate (heavy damage = Hayır; hood & roof original/PDR; no LPG cue for petrol; an ekspertiz (K12) **or**, since U18, hood, roof and pillars known clean from the listing, first action "📄 Ekspertiz raporu iste"; no reserved/sold badge (D11); generation/model year not in doubt (K3)) + band ⭐/✅ + price confidence ≥ medium + P(final ≤ budget) ≥ 0.5 | ✅ ALINIR; **⭐ FIRSAT** in the FIRSAT band | shown |
| 7 | band ⭐/✅ + confidence ≥ medium + P ≥ 0.5 (K11) but a gate item is unknown/F2: hood/roof/podye/pillars; door replaced + B-pillar unknown; door replaced + same-side sill painted (U4); LPG unknown; no report while hood/roof/pillars are not known clean (K12 as limited by U18); reserved/sold badge (D11: "Araç hâlâ satışta mı?"); generation/model year to confirm (K3) | 📞 ARA (exact questions) | shown |
| 8 | band 📞 ARA / 📞 low priority with P ≥ 0.2, or band ⭐/✅ (confidence ≥ medium) with 0.2 ≤ P < 0.5 | 📞 ARA "ara, teklif ver" / "pazarlıkla bütçeye girebilir" | shown |
| 9 | low price confidence and band ⭐/✅ with P ≥ 0.2, or no market value for a P1/P2 car | 📞 ARA "fiyatı teyit et" | shown |
| 10 | otherwise (r above the 📞 bands, budget out of reach, no market value for P3/P4) | ❌ ALINMAZ ("pahalı", "bütçe dışı", …) | shown in ❌; **hidden** when the car has only-X defects (not cheap enough for ⚠️) |

Every shown ⭐/✅/📞/⚠️ verdict carries the 🤝 Teklif (§6.5) and the olur ihtimali; favourites also the maintenance
reserve. Telegram cards follow §8 (the rules' `delivery` is advisory). Quiet hours 23:00–08:00 for everything except
✅ ALINIR (D5). Corporate current-stock evaluations (§4.3, first crawl) and the silent re-evaluation of
`stok-degerlendir --hepsi` are always silent, whatever the row: panel only (U7). The AI never upgrades; final category
= stricter of the rule category and the AI category (§1.3).

## 7. Claude (subscription via `claude -p`)

- Jobs: persistent `job` table, idempotency key = listing + content hash, priorities (user lane first; then ALINIR/ARA
  candidates; then others), caps: automatic ≤10/day during development, then ≤60/day (settings); user lane rate
  limited but not capped. Quota accounting from result JSON usage. Usage-limit error → park lane A, alert once,
  probe every 30 min.
- Two calls for image inputs: **EXTRACT** (strict schema `ai/schema/extract.json`: listing fields, per-part damage
  status, microns, tramer, LPG cues, price text, İlan Tarihi, image class; each field has "görünmüyor" + confidence)
  → normalise → rules → valuation → **ANALYZE** (`ai/schema/analyze.json`: facts with provenance + verdict + Turkish
  report sections: özet, hasar yorumu, ekspertiz özeti, kırmızı bayraklar, eksik bilgiler, satıcıya sorular,
  pazarlık (açılış/hedef/tavan + kozlar + "satıcı X derse → Y"), senaryolar, yakın masraflar, satış kolaylığı,
  model araştırması özeti with sources). Text-layer ekspertiz PDFs go to EXTRACT as their PII-scrubbed layout text
  plus only their visual pages (one call per report, lane U, concurrent with the listing EXTRACT, also for a
  report sent later for a known listing; decision 2026-11-30, D14); printed listing PDFs and corporate JSON skip
  EXTRACT.
- F6 web research: ANALYZE may use WebSearch and WebFetch. WebFetch is default-deny: only hosts in
  `settings.claude.webfetch_allow` (brand sites, tsb.org.tr, şikayetvar, forums, Wikipedia) are pre-approved, and
  sahibinden/arabam/shbdn stay denied by permission rules. Model-level research (family+engine+gearbox+generation)
  cached 7 days in `model_research_cache` (separate `model_research` job). The ANALYZE prompt also gets the
  models.yaml knowledge block (chronic issues, checklist, seller questions, near-term costs).
- Process slots (D10): lanes U + A share `claude.max_concurrent` (2) processes and lane A never takes the last one;
  inline EXTRACT of user material has one extra slot of its own (`EXTRACT_EXTRA_SLOTS`), taken first, and may also
  use a free lane slot, so it never waits for a deep analysis (at most 3 claude processes at once).
- Invocation (all flags in one place: `ai/claude_cli.py`): `asyncio.create_subprocess_exec(<claude>, "-p",
  "--output-format", "json", "--json-schema", <schema>, "--model", <opus default>, "--tools", <"Read" for EXTRACT |
  "Read,WebSearch,WebFetch">, "--allowedTools", "Read(./**)", "Read(//<absolute cwd>/**)", "WebSearch",
  "WebFetch(domain:<allowlisted host>)"…, "--disallowedTools", "WebFetch(domain:[www.|m.]sahibinden.com|arabam.com|
  shbdn.com)"…, "Read(//**/secrets.yaml)", "Read(~/.claude/**)", "Read(~/.claude.json)", "Read(~/.ssh/**)",
  "Read(//proc/**)", "Read(//run/secrets/**)", "Read(<resolved secrets file>)", "--permission-mode", "dontAsk",
  "--permission-prompts", "none", "--append-system-prompt-file", <extract.md | uzman.md>, "--no-session-persistence",
  "--strict-mcp-config", "--safe-mode", "--restricted", "--disable-slash-commands", "--max-turns", N,
  cwd=data/analiz/<id>)`.
  - Flags newer than the binary are left out after one `claude --version` probe per binary: `--restricted` needs
    2.1.248, `--permission-prompts` 2.1.259 (the server pins 2.1.228, §9); an unreadable version gets the full set.
    The Read deny rules are always sent. Never `--bare` or any skip-permissions flag.
  - Child env: allowlisted variables only (PATH, HOME, profile/temp, proxy/CA, `CLAUDE_CODE_OAUTH_TOKEN` on the
    server) + `DISABLE_AUTOUPDATER=1`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`; every `ANTHROPIC_*` variable and
    cloud-provider switch is removed.
  - Windows: `CREATE_NEW_PROCESS_GROUP`, every child in one kill-on-close Job Object, `taskkill /T /F /PID` on
    timeout; Linux: `start_new_session=True` + `os.killpg`. On Windows only a real `claude.exe` is accepted (never
    npm's `claude.cmd`).
  - Task text + all text inputs via stdin; only images/PDF pages are read with Read from cwd. Parse
    `structured_output`; absent → error. Log subtype, num_turns, usage, permission_denials (kept per run and per
    job), CLI version.
- Error classes: auth/401 → pause all + alert; usage limit → park A; max_turns/schema → one retry with fewer images;
  overloaded/network → backoff.
- Facts merge: maximum severity wins; a lower-trust source cannot clear a higher-severity finding; low-confidence
  image-read facts on hard-rule parts count as unknown; recompute category deterministically after every merge;
  edit/reply the Telegram message with the delta ("ARA → ✅: kaput orijinal (satıcı, telefon)").
- Daily test call (one-field schema) → alert on failure. Fallback API backend (`anthropic` SDK, `claude-opus-5-5`,
  structured outputs) exists but is enabled only with the user's explicit consent.
- `prompts/uzman.md` (Turkish): the user's rules, damage table, micron/tramer bands, LPG photo cues (switch on dash,
  filler valve near fuel cap/rear bumper, toroidal tank in spare well, LPG on ruhsat photo), generation cues, scam
  patterns, model notes, valuation outputs (AI must not invent prices; may object with reasons), output schema.

## 8. Telegram UX

- Setup `docs/kurulum/05-telegram.md`: the bot token and chat_id are entered in Ayarlar ("chat_id bul", test message),
  never in a chat (U10); the bot answers only the configured chat_id. Verdicts go to Telegram only when it is enabled
  and configured; the panel always shows everything.
- **Minimal mode (U14, `telegram.minimal: true`, the default; card policy of decisions.md "Telegram policy after
  U15–U21"): Telegram carries only real opportunities.** Automatic cards: ⭐ FIRSAT and ✅ ALINIR (loud);
  ⚠️ RİSKLİ AMA UCUZ (silent); 📞 ARA (silent) only when the model is P1/P2 and r ≤ −3 %, or the car is a favourite
  (U19) with olur 🟢 (`telegram.firsat`: `tiers` [P1, P2], `min_discount_pct` 3; the optional extra conditions
  `min_confidence` and `min_budget_p` are off by default: low / 0; Ayarlar → Telegram bildirimleri; the reasons for
  no card are stored in `scores.extra["card_skip"]`). ⏳ İnceleniyor never gets a card (the card waits for the detail); hidden
  listings (U15), ❌ ALINMAZ and 🚨 never get an automatic card. One automatic card per listing; a second one on an
  upgrade (📞 → ✅/⭐) or when its cash price is ≥ 3 % below the price on its last card and it still qualifies (D16
  re-evaluates every lower Gözcü price). Listings the user sent always get their card. Off: 07:45 / 21:30
  digests, bundles, the nightly backup file, Gözcü recovery notes and tab-error alerts, status / 409 notices, TSB /
  IMAP / source notices and the Claude usage-limit / resume notices. Kept (once per incident, repeats ≥ 6 h apart):
  Gözcü stopped on a verification wall, Gözcü silent, Claude login expired / invalid (`runtime.CRITICAL_ALERT_KINDS`).
  Commands answer on demand. `telegram.minimal: false` restores the U13 behaviour below (minus D17).
- **Simple card (U13, layout U14):** one message per listing: the car photo (stored photo, Gözcü row thumbnail, or
  the user's screenshot for a listing he sent) with the card as its caption (≤1024 UTF-16 units), or the card alone
  without a photo (no link preview). One item per line: `✅ <b>ALINIR</b>` (`⭐ FIRSAT`, 📞 ARA, ⚠️ RİSKLİ AMA UCUZ;
  ❌ ALINMAZ / 🚨 only for the user's own listings, "(derin analiz)" on a deep result); `<b>make model package</b>`;
  `year · km`; `💰 <b>price</b>`; `🤝 Teklif: 1.050.000 TL` (the opening offer of U17, on every ⭐/✅/📞 card);
  for a favourite (U19) the line `⭐ Favori · Olur: 🟢 yüksek` (🟡 orta / 🔴 düşük); `🎨 Boya: …`;
  `🔧 Değişen: …` (at most 3 short part names, then "+N"; "yok" only when all 13 diagram parts are known);
  `🧾 Tramer: …`; unknown values read "bilinmiyor", and a row-level listing without any damage data gets the single
  line `🎨 Boya / değişen / tramer: ilanda bak`; a 🚨 card adds one warning line. No link line, no city, no
  distance, no reasons. Under it one row of inline buttons **🔗 İlana git** (URL
  button, left out without an http(s) URL) and **📋 Detay**, which sends the full analysis on demand as a reply to
  the card (lock-screen line, bütçe senaryoları, hasar özeti, fiyat, teyit edilecekler, sorular, copyable seller
  message, masraf satırı, satış kolaylığı) with the action buttons under it: ⭐ Takip · 💬 Not · ❌ Elendi · 🙈 Geç ▾ ·
  📞 Sonuç ▾ · 🔁 Yeniden · 📄 Ekspertiz. HTML-escape all external strings; on a parse error resend as plain text.
  Outbox with dedupe key (listing, category, price, stage); store message_ids. Only the production process polls;
  tests use a separate bot token; log on 409 Conflict (a chat notice only outside minimal mode).
- **Delivery (U13, `telegram.minimal: false`):** ⭐ FIRSAT and ✅ ALINIR loud (at any hour, D5); 📞 ARA and ⚠️ RİSKLİ
  AMA UCUZ silent and at once (no hourly bundles); ⏳ İnceleniyor, hidden listings (U15, 🚨 included) and ❌ ALINMAZ
  no card (21:30 summary only) except for listings the user sent himself (the silent reply correcting an earlier
  card is gone since D17). The pipeline records the
  policy in `scores.extra["card"]`; `rules.decision` delivery values are advisory. The automatic deep result is sent
  only when it changes the category (always for the user's own listings).
- Lock-screen line of the 📋 Detay answer = verdict + car + price + city + action, e.g.
  `✅ ALINIR · Corolla Hybrid 2020 · 1.199.000 TL · Konya · piyasanın %10 altı → HEMEN ARA` (`⭐ FIRSAT · …` in the
  FIRSAT band). The Detay answer also carries the 🤝 Teklif with its target, the olur ihtimali, a favourite's
  maintenance reserve and the "🤖 AI incelemesi" line (U21). The distance to the base city is never shown (cards,
  Detay, panel, reasons: no "uzaklık +N puan"; it only makes r at most 2 points dearer, U2/U17/U21).
- Replies to a card or to its 📋 Detay answer = user note → facts (source `seller_phone`/`user`) → re-evaluation.
- Messages (outside minimal mode; `/rapor` sends the evening report on demand in both modes): 07:45 "Gece gelenler —
  ilk iş bunları ara"; 21:30 (1) yarın aranacaklar (`/ara`), (2) en iyi 5 yeni aday, (3) takiptekilerde fiyat
  değişimleri, (4) tek satır sağlık + a Gözcü line, (5) "bugün N ilan filtre 1–4'te elendi" counts, (6) today's
  ❌ ALINMAZ (model · year · price · main reason, at most 15 lines).
- Gözcü alerts (U12, `kelepir.app.gozcu`): "🧩 Gözcü: <site> doğrulama bekliyor" / "⚠️ Gözcü: <site> sekmesinde
  hata" (once per incident, reminders every 2 h at most 3 times, inside the active hours; an error the Gözcü retries
  by itself only after 30 min), "✅ Gözcü: <site> yeniden izleniyor." (silent), "🔕 Gözcü sessiz" (no status or
  capture for 45 min inside the active hours; at most every 2 h) and "✅ Gözcü yeniden haber veriyor". In minimal
  mode only "doğrulama bekliyor" (reminders at most every 6 h, at most 3) and "Gözcü sessiz" (at most every 6 h).
- Commands: /bugun (today's ⭐/✅/📞/⚠️, plus the count of ⏳ İnceleniyor; hidden listings never), /aranacaklar
  (= /ara), /stok (best current-stock candidates), /takip (U29: the followed Gözcü requests with their No, then the
  other ⭐ Takip listings), /birak &lt;No&gt; (stop following a Gözcü request),
  /karsilastir, /piyasa, /durum, /rapor, /yardim, /ekspertizler, /ayar (presets), /kaynak (buttons to switch sources
  on/off), /sessiz, /duraklat, /devam, /aldim, /eklenti, /bitti. setMyCommands + reply keyboard (Bugün · Aranacaklar
  · Stok · Takip · Rapor · Durum).
- U29 user link requests: a sahibinden/arabam listing link in a message → one reply line "👁 Gözcü'ye gönderildi,
  inceleyince buraya yazacağım." (no checklist, no intake session); the Gözcü opens it (`<dosyalar>/gozcu/istekler.json`)
  and the verdict card arrives as a reply to that message (also ❌ ALINMAZ + reason for a hidden car); follow-ups
  every 4 h report only price changes, removal and verdict changes (decisions.md U29).
- Ekspertiz files sent with descriptive names: `2026-12-03_Corolla-Hybrid-2020_148bin_Konya_<ilanNo>.pdf`.
- ✅ purchase checklist: own independent ekspertiz (+ Toyota Plaza hybrid check for hybrids), SBM query (TRAMER360
  660 TL / SMS 5664), muayene barcode & km, trafik sigortası before noter, payment only via GÖS ("TB…"), no deposit by
  havale, no non-owner IBAN, no under-declared price.

## 9. Operations

Installers: `deploy/install/` (Windows Setup.exe / `kur.ps1`, Linux `kur.sh` + docker compose; guide
`docs/kurulum/README-kurulum.md`); PC autostart `deploy/windows/`. The server notes below describe the original
single-server (Docker on a VM) deployment; its owner-specific scripts are not part of the public repository.

> **CPU warning (AVX2).** Claude Code 2.1.231 and later need a CPU with AVX2 (SIGILL on older CPUs such as
> Sandy Bridge Xeons). On such hardware pin **2.1.228**, the newest baseline build (no Opus 5.5, `opus` = Opus 5).

- Image `python:3.12-slim-trixie` (Debian 13; `PYTHON_IMAGE` may switch to bookworm), non-root user with the VM user's
  UID/GID, **tini as PID 1** (so no compose `init: true`), healthcheck `GET http://127.0.0.1:8765/saglik` (200/503,
  asks the running app), `mem_limit: 3g`, json-file logs 10m×5, `stop_grace_period: 45s`, `cap_drop: ALL`,
  `no-new-privileges`.
- **Network: host networking, no published port.** The panel binds `ui.host` = 127.0.0.1, i.e. the VM's own
  loopback, and is opened from the PC with `ssh -N -L 18765:127.0.0.1:8765 kelepir@VM_IP`. `--host 0.0.0.0` is
  refused unless `ui.allow_remote` + `panel.token` (§0.5).
- Claude CLI pinned from Anthropic's signed apt repo (`claude-code=2.1.228-1`, signing-key fingerprint checked);
  `DISABLE_AUTOUPDATER=1`, `DISABLE_UPDATES=1`. The image is built **on the VM**: the last step runs `claude --version`
  and `deploy/smoke_test.py` on the target CPU (every compiled package, plus the app's real claude command line with an
  empty prompt and no token). SIGILL or a rejected flag stops the build; the running release is untouched. Then ask
  the user (older baseline release, other hardware, or the API fallback only with consent).
- Claude login: `claude setup-token` (1-year OAuth token, run once in a container on the VM) →
  `/opt/kelepir/secrets/claude_oauth_token` (600) → compose secret `/run/secrets/claude_oauth_token` →
  `kelepir-entrypoint` exports `CLAUDE_CODE_OAUTH_TOKEN` and removes every `ANTHROPIC_*` variable. `set-token.sh` stores
  the token date; `preflight.sh` warns on day 330.
- App secrets: `/data/secrets.yaml`, or a Docker secret via `KELEPIR_SECRETS_FILE=/run/secrets/kelepir_secrets.yaml`
  (the app never writes that file; Telegram settings are then edited in the file, not in the panel).
- healthchecks.io ping every 5 min, only when Telegram polling, scheduler and DB writes are healthy.
- Nightly `VACUUM INTO` → gzip → keep 14 locally + `sendDocument` to the user's chat (not in Telegram minimal mode,
  U14; never include secrets). Copy to the PC: `deploy/backup-data.ps1`.
- Retention: `data/analiz` 30 days (starred kept), raw documents under `data/raw` 14 days (D7, sha256);
  `Downloads\Kelepir\islenen` is never pruned (D12).
- Source health as open/resolved state; one message per transition; expected cadence learned; `blocked` = bot
  challenge, no request for ≥ 24 h (§4.3).
- Drift: per-run field completeness vs 7-day baseline; >30 pp drop → quarantine run + alert. `/kaynak kapat|ac`.
- Runtime overrides in `settings_override` (validated with pydantic; last-known-good on error); deploys never write
  under `/data`.

## 10. Testing

Table tests (pytest): denylist; intake grouping; tiling; gearbox ("COROLLA 1.4 D-4D MM" → amt; "500 1.0 HYBRID" →
manual; "YARIS 1.5 HYBRID COOL" → e_cvt; "STATION"/"LAUREATE" no AT); generation ("CLIO 1.2 TCE EDC 2025 @ 950k" →
confirm, not ALINIR; 2021 automatic Egea → data error); price_status ("+KDV 1.050.000" → 1.26M; "Takas olur" → none);
keywords ("ağır hasar kaydı yoktur", "LPG yoktur", "ekspertiz", "Selçuklu", "direksiyon" → no R); LPG tokens;
microns boundaries; tramer bands with K; gate ("kaput belirtilmemiş + r −15 %" → ARA; "2 same-side doors replaced +
pillar unknown" → ARA); AI says ALINIR but hood painted → ALINMAZ; note "kaput orijinal, tramer 2023 12k, LPG yok" →
ARA→ALINIR when price qualifies; decision grid exactly-one; Telegram length/escape; IMAP catch-up; current-stock
(first crawl) mode evaluates but never alerts; drift quarantine; restart resumes queue. Golden set:
`samples/golden/run_golden.py` (about 100 cases; triage and case ↔ decision map in
`samples/golden/results/triage.md`). F1–F4 examples from the user: Peugeot 1.6 THP → not shown; 1.4M →
not shown; manual → not shown; heavy damage / LPG → not shown; painted hood → hidden, Elenenler "kaput boyalı" (U15);
clean Corolla Hybrid 1.2M → ALINIR. Replay harness over captured inputs reports FP/FN and alerts per category per day.

Acceptance tests of 2026-11-30 afternoon (the user's own examples, decisions.md U15–U19):
- Clio 5 1.3 TCe EDC Touch 2020, 100,000 km, red, only two doors locally painted, no tramer, no report, market
  ~1.12 M: 1,100,000 → 📞 ARA (teklif ~1,070,000); 1,080,000 → ✅ ALINIR ("ekspertiz raporu iste"); ≤ 1,030,000 →
  ⭐ FIRSAT.
- Corolla 1.8 Hybrid Dream 2019, 180,000 km, right rear door + right rear fender painted, tramer 35,000 TL: asking
  1,220,000 → 📞 ARA, favourite, olur 🟢, teklif ~1,170,000; at 1,190,000 with a normal report (a few scratches, tiny
  paintless roof hail) → ✅ ALINIR (over the general budget, inside the favourite's ceiling; reference profile of the tests).
- Painted/replaced hood, a replaced or welded pillar, cutting/welding/sheet replacement, heavy damage, LPG, flood/
  fire, scam, an excluded engine (1.2 PureTech, 1.6 THP, PowerShift, AMT) → hidden: Elenenler with the reason, no
  card. Small local paint on a C/D pillar at ≥ 15 % under the market → ⚠️ RİSKLİ AMA UCUZ (shown).
- A row-level listing (no detail) → ⏳ İnceleniyor, never ❌ for its price or unknown damage; outside the band /
  manual / LPG or heavy damage in the title → Elenenler.
- Golden cases: 103–105 (Clio), 106–107 (Corolla), 108–114 (U15 hidden, U16 row level), 115–131 (the user's
  calibration answers).

## 11. Phases and Definition of Done

Status 2026-11-30: Phases 1a, 1b and 2 are built and integrated in local mode (7 corporate sources, extension 1.3
with the Gözcü, panel, Telegram ready for the user's token; the user rules U15–U21 of the afternoon). Open: Phase 3 measurements, the server move (CPU, §9), live claude
permission checks.

- Phase 0 (user): VM (6 GB reserved, 40 GB thick, autostart, Debian 13), SSH key + alias, BotFather prod +
  test bot, Gmail + app password + forwarding + filters, saved searches, MacroDroid macro, healthchecks.io,
  `claude setup-token` in container, fixtures (3 long screenshots, 1 print-PDF, 1 result list, 1 ekspertiz).
- Phase 1a (today): contracts → bot + intake + link handler + tiling + job queue/lanes/caps + EXTRACT/ANALYZE + facts
  merge + F1–F4 + basic F5 hard rules + outbox + watchdog + backup + healthchecks + TSB import. Done when: 4-image album →
  quick verdict <30 s, report <3 min; sahibinden link → checklist in 10 s (no fetch, tested); restart resumes queue;
  backup arrives; healthchecks green.
- Phase 1b (tomorrow): IMAP + pass-through parser + push mails; list-screen triage; valuation v1 + negotiation;
  decision list + grid test; keyword engine + 200-text labelled set; loud budget/bundles; /ara, 07:45, 21:30; outcome
  buttons; 24 h [TEST] on automatic alerts. Done when: forwarded e-mail → Stage 1 ≤2 min; push → ≤1 min; zero false R on the
  text set.
- Phase 2 (day 2–3): real mail parsers; Renew/Toyota/Otokoç (baseline, budgets); full damage table, microns, tramer,
  resale, scenarios; identity/re-listing; drift; overrides; restore drill; Chrome extension.
- Phase 3 (day 3): measure latency (mail cadence, push vs mail, sold-on-call share) → user decides on the watcher
  (home PC 08–18); calibrate thresholds from 48 h of labels/outcomes; family feasibility snapshot; /karsilastir.
