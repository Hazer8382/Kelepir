# Capture format `kelepir-capture/1` (for the app's folder watcher)

Extension 1.6.0. The schema id is unchanged: 1.1 added the file kind `photo` (`foto-NN.*`),
the `Sayfa türü` header line and the `LİSTE SATIRLARI` section of search-result pages, and made
`meta.url` the canonical listing link. 1.2 adds the **Gözcü** (watcher) captures: result-page
captures written by the extension itself for the tabs the user chose to watch (header lines
`Gözcü: evet` / `Gözcü ilk tarama: evet`, only the new or re-priced rows, `foto-<listing id>.*` thumbnails,
an optional `rows.json`), the file kind `data`, and status-only captures `<stamp>_gozcu-durum`
(section "Gözcü (1.2)" below). 1.3 (decisions.md U20) adds **listing pages the Gözcü opens by
itself** (`Sayfa türü: ilan` + `Gözcü detay: evet`, section "Gözcü detay (1.3)"), result pages 2–3
when every row of page 1 is new, per-tab intervals in the status file, and drops two of the six
sites (four remain). 1.3.1 (decisions.md U22) drops two more: the Gözcü watches only sahibinden and
arabam; the files are unchanged. 1.3.2 adds two screenshots of each listing page the Gözcü opens,
saved in the photo range as `foto-91.jpg` (the top of the page) and `foto-92.jpg` (its damage
section), kind `photo` with a `screenshot` marker in `files[]`, so the app's current reader takes them
as photos; and the self-update of an unpacked copy, reported by the status field `updated_from`.
1.3.3 adds the optional `<all_urls>` host permission, granted once with the popup's "Ekran görüntüsü
iznini ver" (on the Gözcü computer only), so those screenshots need no click on the icon; the
status field `screenshot_permission` says whether it is granted. 1.4 (U29) adds **link requests**:
the app asks the Gözcü to open a listing link the user sent (section "Kelepir istekleri (1.4)"); the
listing-page capture gets the header line `Kelepir isteği: <token>` and the status file the field
`request_results`. meta.json still has exactly the same 14 keys. 1.5 (release 1.1) adds an optional
**HTTP transport** (section "App link (1.5)"): the same folder, file by file, is POSTed to the app,
which writes it into its watch folder itself; the files and meta.json are unchanged. 1.6 (user
request 2026-12-03, after a replaced hood shown only as a colour on an arabam page was missed): on a
listing page it opens the page's own section tabs with a click (Açıklama, "Boya, Değişen ve Tramer",
Ekspertiz, …; new `sayfa.txt` section `AÇILAN SEKMELER`), reads the per-part damage from the page
itself when the diagram has no CSS classes (colour legend, part rows; `HASAR ŞEMASI`), photographs
the ekspertiz part (`foto-93.jpg`, `screenshot: "ekspertiz"`) and saves the listing's own ekspertiz
report (PDFs `ekspertiz-N.pdf`, report pictures `foto-94` … `foto-96`, `report_image: true`). The
gallery photos are unchanged (Gözcü 6, manual capture as set in the popup).

The extension writes one folder per click into `<Chrome download dir>/<subfolder>/<capture-id>/`
(with the app link of 1.5: the app writes the same folder as `<watch_dir>/<capture-id>/`).
Default subfolder `Kelepir/gelen`, so on this PC: `%USERPROFILE%\Downloads\Kelepir\gelen\<capture-id>\`
(spec §0.5 watch folder). Chrome's download directory is the Windows Downloads folder by default.

## Page kinds

| `Sayfa türü` (sayfa.txt) | Page | Saved |
|---|---|---|
| `ilan` | one listing (detail page) | sayfa.txt with the listing sections, screenshots, up to N listing photos, ekspertiz PDFs |
| `liste` | search results (e.g. filtered to the last 15 days), favourites, a dealer's listings | sayfa.txt with `LİSTE SATIRLARI` (one row per listing) and full-page screenshots; no photos, no PDFs, no report links |
| `liste` + `Gözcü: evet` (1.2) | a watched search tab after the Gözcü reloaded it (1.3: also its result pages 2–3) | sayfa.txt with only the **new** (or re-priced) rows (empty page text), up to 10 row thumbnails `foto-<listing id>.*`, `rows.json`; no screenshots, no PDFs |
| `ilan` + `Gözcü detay: evet` (1.3) | a listing the Gözcü opened itself in the watched tab (a new row of the user's model list) | sayfa.txt with the listing sections (as a manual `ilan` capture; 1.6 plus `AÇILAN SEKMELER`), up to 6 listing photos `foto-NN.*`, 1.3.2 up to two page screenshots saved as photos `foto-91.jpg` / `foto-92.jpg` (1.6 a third, `foto-93.jpg`, of the ekspertiz part); no `ekran-*` files; before 1.6 no PDF download (report links only), 1.6 up to 2 report PDFs `ekspertiz-N.pdf` and up to 3 report pictures `foto-94` … `foto-96` |

Decision (`lib/list-rows.js` `decidePageKind`):
- sahibinden / arabam: a detail URL (listing id parsable from the URL, see `listing_id`) is `ilan`,
  even when it shows "similar listings". Any other page with at least one row whose link has a
  listing-detail path (`/ilan/<slug>-<id>/detay`, `/ilan/<id>`, `/ilan/<...>/<8+ digits>`) is `liste`.
- other sites: `liste` when at least 3 rows are found (listing-detail paths, or links with a 5+ digit
  id / UUID inside priced cards), unless the page URL itself carries a listing id and either has
  the same path shape as one of its rows (a detail page with similar listings) or its JSON-LD
  describes exactly one car.
- Rows come only from the main content: links in nav/aside and in page-level header/footer are ignored.

## Folder and files

- `<capture-id>` = `yyyyMMdd-HHmmss_<site>[_<listing_id>]`, Istanbul time, at most 80 chars,
  Windows-safe. Example: `20261129-213005_sahibinden_1310352887`. A results page has no listing id:
  `20261129-213005_sahibinden`.
- Files in write order:
  1. `sayfa.txt`: UTF-8 without BOM, LF line endings.
  2. `ekran-01.jpg` … `ekran-10.jpg`: JPEG screenshots, top of the page first (each < 1.35 MB).
     A results page always gets the full-page series. They stop early (warning in `errors`:
     "sekme değişti" / "sayfa değişti") when the user switches tabs or opens another page
     mid-capture, so they never show another tab or another listing.
  3. `foto-01.<ext>` … `foto-15.<ext>`: the listing's own photos (`ilan` pages only, popup option
     "İlan fotoğraflarını al", at most N, setting 0–15, default 8), in the page's photo order. The
     extension comes from the response MIME type (`.jpg`, `.png`, `.webp`, `.gif`, `.avif`, …), else
     from the URL, else `.jpg`. Downloads start 150 ms apart. A response that is not an image is
     deleted (warning in `errors`), a failed download is only a warning, so numbers can skip.
     Numbers 91–99 are reserved for the Gözcü's page screenshots (1.3.2, below), never a gallery photo.
  4. `ekspertiz-1.pdf` … `ekspertiz-3.pdf` (`ilan` pages only): report PDFs found on the page. Only
     links with a PDF signal are downloaded: path ends in `.pdf`, a sahibinden `/expertise/<digits>/…`
     attachment, or the element declares a PDF `type`. A response that is not a PDF (by Chrome's MIME
     type) is deleted and its URL goes to `report_links`, so numbers can skip.
  5. `meta.json`: written **last**, after every other download has completed or failed.
     It is the completion marker.
- Gözcü captures (1.2) write `sayfa.txt`, then `foto-<listing id>.<ext>` (row thumbnails), then
  `rows.json`, then `meta.json` last; status captures write `gozcu-durum.json`, then `meta.json`.
- Gözcü detail captures (1.3) write `sayfa.txt`, then `foto-01.<ext>` … `foto-06.<ext>` (kind
  `photo`, named as in item 3), 1.3.2 then `foto-91.jpg` (screenshot of the top of the page) and
  `foto-92.jpg` (screenshot of its damage section, only when the page shows one below the first
  screen), both JPEG (quality 70), kind `photo`, `screenshot` `"top"` / `"damage"` in `files[]`, then
  `meta.json` last. Folder name as a manual listing capture: `<yyyyMMdd-HHmmss>_<site>_<listing id>`.
- While a file downloads, Chrome keeps a `*.crdownload` file in the folder.
- Chrome may rename a file on a name conflict (`ekran-01 (1).jpg`); `meta.json.files[].name` holds
  the real name.

### Which pictures are listing photos

Candidates: `og:image`; JSON-LD `image` of the Car / Vehicle / Product / Offer (never the seller's or
brand's image); `<img>` elements of the main content (not in nav/aside or page-level header/footer).
Per `<img>` the largest variant is used: a zoom/large data attribute or a link to the image file,
the largest `srcset` entry, a lazy `data-src`, else the loaded picture. Kept when at least 400×300
(either orientation) with a width/height ratio of 0.4–2.6, or when it is the declared larger variant
of a photo-shaped thumbnail. Skipped: `logo`, `icon`, `avatar`, `sprite`, `badge`, `pixel`, `banner`,
`reklam`, `sponsor`, `placeholder`, … in class/id/alt or URL path; ad, logo and avatar containers;
SVG, `data:` and `blob:` URLs; pictures that link to another page (similar listings, ads).
De-duplicated by URL path (host ignored) without size/cache query parameters, image extension and
obvious size markers (`/thumbs/`, `x5_` / `x16_` prefixes, `-300x200`, `_thumb`, `@2x`); of two
copies the one with the larger known size is kept. Order: gallery (document order),
then JSON-LD; the `og:image` picture moves first when the page has it, else it comes last.

## Watcher rules (for `kelepir.ingest.watch_folder` and `kelepir.ingest.capture`)

1. Treat a subfolder as ready only when `meta.json` exists, parses, and `schema == "kelepir-capture/1"`.
   Once it does, a leftover `*.crdownload` must NOT block it: a PDF download that Chrome reports as
   interrupted (e.g. network failure) can leave its partial file behind, and the extension cannot
   delete it. Do not rely on a quiet period alone either: until a PDF server answers, Chrome has no
   file on disk, so a capture folder can sit unchanged for many seconds before more files arrive
   (each PDF may take up to 90 s).
2. Fallback: a subfolder without `meta.json`, unchanged for at least 2 minutes and without
   `*.crdownload`, is processed as is, with a warning (the browser may have closed mid-capture).
   The app waits **5 minutes** (`kelepir.ingest.watch_folder.CAPTURE_FALLBACK_S = 300`): three
   sequential report PDFs with a 90 s timeout each can leave a healthy capture unchanged for about
   270 s. Files that arrive after the folder was processed are moved next to the processed ones
   without a second analysis.
3. Never pick up `*.crdownload` files. Loose files (not in a subfolder) keep the 90 s grouping rule.
4. `Sayfa türü: ilan` (or no such line: a 1.0 capture) — one subfolder = one listing:
   `RawInput(files=[sayfa.txt, ekran-*.jpg, ekspertiz-*.pdf], text=<sayfa.txt>, links=[meta.url] +
   meta.report_links, note=meta.note, channel=watch_folder, source=<from meta.site>)`.
   `foto-*` files (meta.files kind `photo`) are the car's own photos: hand them over as photos (fact
   source `photo`), not as screenshots of the listing text (`ekran-*`, source `listing`). Never fetch
   `files[].url`; it is provenance only, the picture is already in the folder.
5. `Sayfa türü: liste` — one subfolder = many listings at alert-row level: one listing per
   `LİSTE SATIRLARI` line, keyed by the row URL (source and listing id parsed from that URL like
   `listing_id`), like the rows of a saved-search alert mail (`alert_only`, `row_level`). `meta.url`
   is the results page, not a listing; there are no photos or PDFs. The screenshots show the whole
   page (evidence, or a fallback when no row could be read).
6. `Sayfa türü: liste` with `Gözcü: evet` (1.2) — as rule 5, but the rows are listings that
   **appeared since the last refresh** of a watched search (newest first, page 1; 1.3: also pages
   2–3 when page 1 was all new, each page its own capture whose `meta.url` is that page) or **whose price
   changed** since the Gözcü last sent them, so they are handled like the rows of an instant
   saved-search alert: a new listing gets the normal delivery, a known listing whose price fell is
   re-evaluated and gets a card per the card policy (decisions.md U13), another change is
   re-evaluated quietly, an unchanged known row only refreshes `last_seen`. With
   `Gözcü ilk tarama: evet` the rows are the first scan of a newly watched search: evaluate them
   **quietly** (no Telegram card; panel and daily summary only). `foto-<listing id>.*` is the
   thumbnail of the row with that listing id (`rows.json` maps row URL -> file; the app matches by
   URL first, then by listing id, then by the `foto-<id>` name); it is a small picture the result
   page already showed, a photo of the car, never a seller avatar. There are no screenshots and no
   page text: when no row can be parsed the capture carries nothing else to read, so the app never
   falls back to EXTRACT. The app archives processed Gözcü folders under `data/raw/gozcu/<date>/`
   (14-day retention), never in the user's `islenen` folder.
7. `meta.site == "gozcu-durum"` (folder `<stamp>_gozcu-durum`, 1.2) — never a listing: read
   `gozcu-durum.json` (section "Gözcü status") and keep the Gözcü's state; it is processed as soon
   as it parses (also without `meta.json`, and as a loose `gozcu-durum*.json` file) and archived
   like rule 6 (no rapor.html, no analysis).
8. `Sayfa türü: ilan` with `Gözcü detay: evet` (1.3) — a listing page the Gözcü opened by itself
   after a row of rule 6 (section "Gözcü detay (1.3)"): read it like rule 4 (page text, hidden
   sections, 1.6 `AÇILAN SEKMELER`, `HASAR ŞEMASI`, fields, `foto-NN` photos, `report_links`, 1.6 the
   report PDFs `ekspertiz-N.pdf`; no `ekran-*` screenshots), but it is **not user-sent**: the listing (same source and listing id as its earlier row) gets
   its full evaluation and the normal card policy, never the "user sent it" card, and the folder is
   archived like rule 6 (`data/raw/gozcu/<date>/`, not `islenen`). A capture without the line is the
   user's. 1.3.2: `foto-91.jpg` / `foto-92.jpg` are screenshots of that page (its top; its damage
   section) named in the photo range, so the app's photo pattern `foto-<1-3 digits>` takes them as
   photos (they sort after the gallery, so the main photo stays the car's own one unless the page gave
   no photo); `files[].screenshot` (`top` / `damage`) tells them apart from the car's own photos.
   1.6: `foto-93.jpg` (`screenshot: "ekspertiz"`) shows the ekspertiz part of the page, `foto-94` …
   `foto-96` (`report_image: true`, with `url`) are pictures of the listing's own ekspertiz report;
   the whole range 91–99 is AI material, never a gallery photo (the AI gets 92, 93, 94–96, then 91).

## sayfa.txt

```
URL: <meta.url>
Başlık: <document.title>
Yakalama zamanı: 2026-11-29T21:30:05+03:00
Kullanıcı notu: <note on one line, lines joined with " / ", "-" when empty>
Site: sahibinden
İlan no: 1310352887            ("-" when unknown; always "-" on a results page)
Sayfa türü: ilan               (ilan | liste)
Gözcü: evet                    (1.2, Gözcü result-page captures only)
Gözcü ilk tarama: evet         (1.2, the first scan of a newly watched search only)
Gözcü detay: evet              (1.3, a listing page the Gözcü opened itself; never with "Gözcü: evet")
Satır URL: <row url>           (1.3, with "Gözcü detay": the result-row link it was opened from)
Kelepir isteği: r12-0          (1.4, with "Gözcü detay": opened for this request token; right after "Satır URL")

--- SAYFA METNİ ---
<document.body.innerText, max 300,000 chars; empty in a Gözcü result-page capture>
```

The header ends at the first blank line. Optional sections follow, each starting with its marker
line, in this order:

| Marker | Content |
|---|---|
| `--- LİSTE SATIRLARI ---` | `liste` pages only, and then the only section: one line per result row (below). |
| `--- AÇILAN SEKMELER ---` | 1.6, Gözcü listing pages: the text each section tab the Gözcü opened brought onto the page, `[<tab label>]` then that text (lines that were on the page before the click are left out; a tab whose whole text is already in the page text or a hidden block is left out); phones scrubbed; max 20,000 chars per tab, 60,000 in all. The description (Açıklama) is here as text when it sits behind a tab. A line `[telefon silindi]` is a scrubbed phone, never a label. |
| `--- GİZLİ BÖLÜMLER ---` | Hidden elements (display:none, closed tabs/details) whose text matches boya/değiş/lokal/orijinal/tramer/ekspertiz/hasar/kaput/tavan. Smallest matching container, de-duplicated, not already in the visible text. Blocks `[1]`, `[2]` …, max 60,000 chars. |
| `--- HASAR ŞEMASI (sayfa kodundan) ---` | `Motor Kaputu: Boyalı` lines read from the paint diagram's CSS classes (13 parts, `original` / `local-painted*` / `painted*` / `changed*`), only when ≥ 3 parts are found. 1.6: without such classes (arabam) `lib/page-damage.js` reads the page itself: a part's row text ("Motor Kaputu: Değişmiş"), grouped lists ("Değişen Parçalar" + parts), a table with one column per status, status words in a part's class / data-* / aria-label / picture name, else the colour of the part's marker (SVG fill, dot, ::before) matched to exactly one entry of the page's colour legend. Statuses `Orijinal`, `Lokal boyalı`, `Boyalı`, `Değişmiş`, `Belirtilmemiş` (the app keeps that part unknown); part labels as above (`Bagaj Kapağı` for "Arka Kaput"). |
| `--- ALANLAR ---` | `Label: Value` pairs from `dt/dd`, `li > strong + value` and 2-cell table rows (max 150). |
| `--- RAPOR BAĞLANTILARI ---` | Report-link candidates found on the page (max 5). |

### LİSTE SATIRLARI

```
--- LİSTE SATIRLARI ---
# url | başlık | fiyat | yıl | km | renk | il / ilçe | ilan tarihi | kimden
https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-1310352801/detay | 1.8 Hybrid Flame X-Pack - HATASIZ COROLLA HYBRID | 1.150.000 TL | 2020 | 85.000 km | Beyaz | Konya / Selçuklu | 29 Kasım 2026 | -
https://www.arabam.com/ilan/galeriden-satilik-renault-megane-1-3-tce-touch/temiz-megane-edc/45794801 | Renault Megane 1.3 TCe Touch EDC | 1.095.000 TL | 2020 | 92.400 km | Beyaz | İstanbul, Kadıköy | 29 Kasım 2026 | Galeriden
```

- One line per listing, in page order, at most 100. Row lines start with `http`; the `#` line names
  the columns. Separator `" | "` (space, pipe, space), always 9 columns; `-` = not shown on the row.
  Values never contain `|` (replaced by `/`) or line breaks.
- `url`: the listing link as on the page (absolute, no `#hash`; spaces and `|` percent-encoded). It is
  never fetched; parse the listing id from it like `listing_id`.
- `başlık`: the row title; on table layouts with Marka / Seri / Model columns those come first,
  joined with `" - "` (left out when the title already contains them).
- `fiyat`: `1.150.000 TL` (digits grouped with dots, a crossed-out old price is ignored).
  `yıl`: 4 digits. `km`: `85.000 km`. `renk`: as shown.
- `il / ilçe`: as shown, lines joined with `" / "` (`Konya / Selçuklu`, `İstanbul, Kadıköy`).
- `ilan tarihi`: as shown (`29 Kasım 2026`, `Bugün`, `Dün`, `3 gün önce`, `28.11.2026`); relative
  to `captured_at`.
- `kimden`: `Sahibinden` | `Galeriden` | `Yetkili Bayiden` | `Rent a Car'dan` (only when the row shows
  it; a title saying "sahibinden" does not count).
- Phone numbers are scrubbed from every value except the URL. No seller-name column is extracted
  (a title may still contain a name).

## meta.json

Always these 14 keys, in this order:

| Key | Type | Notes |
|---|---|---|
| `schema` | string | `"kelepir-capture/1"` |
| `capture_id` | string | equals the folder name |
| `url` | string | `ilan`: the canonical listing link — `link[rel=canonical]`, else `og:url` — when it is http(s), on the same site, not the bare home page and keeps the listing id of `location.href`; otherwise `location.href`. `liste`: `location.href` (keeps the filters and the page number). |
| `site` | string | `sahibinden`, `arabam`, `letgo`, `renew`, `toyota`, `otokoc`; otherwise the domain label (`vavacars`, …); `yerel` for localhost/IPs; `gozcu-durum` for a Gözcü status capture (rule 7). Map unknown tags to `ListingSource.other`. A Gözcü capture (result page or detail) carries its watch's site: `sahibinden` or `arabam`. |
| `listing_id` | string \| null | Parsed from `url` only: sahibinden digits before `/detay` (or `/ilan/<id>`), arabam trailing 8+ digits, Toyota UUID, else the last 5+ digit run. Always `null` on a results page. |
| `title` | string | `document.title`, phones scrubbed (`Gözcü durumu` on a status capture) |
| `captured_at` | string | ISO-8601 with fixed `+03:00` |
| `note` | string | the user's note (multi-line kept), phones scrubbed; `""` on Gözcü captures |
| `files` | array | `{name, kind: "text"\|"screenshot"\|"photo"\|"pdf"\|"data", bytes, url?, screenshot?, report_image?}` in write order; `url` (source URL) for photos and PDFs; `data` = the Gözcü's `rows.json` / `gozcu-durum.json`; `screenshot` (1.3.2) `"top"` \| `"damage"` (1.6 also `"ekspertiz"`) on a Gözcü page screenshot saved as a photo (`foto-91.jpg` / `foto-92.jpg` / `foto-93.jpg`, no `url`); `report_image: true` (1.6) on a picture of the listing's ekspertiz report (`foto-94` … `foto-96`); `meta.json` itself is not listed |
| `report_links` | string[] | links not downloaded: non-PDF pages, PDFs over the limit of 3, PDFs when the option is off, failed or non-PDF downloads; in a Gözcü detail capture every report-link candidate except (1.6) the up to 2 PDFs it saved. Always `[]` on a results page. |
| `json_ld` | array | parsed JSON-LD blocks (`{"unparsed": "..."}` when invalid); `telephone`, `faxNumber`, `email` keys removed; phones scrubbed |
| `og` | object | `og:*` meta values, first occurrence wins |
| `errors` | string[] | Turkish warnings, e.g. `ekspertiz-1.pdf indirilemedi: zaman aşımı (TIMEOUT)` (Chrome's error code in parentheses), `foto-03.jpg: resim değil (text/html), silindi`, a screenshot that failed, a link that was not a PDF |
| `extension_version` | string | manifest version (`1.3.3`) |

The page kind is not in meta.json: read `Sayfa türü` from sayfa.txt. In a Gözcü result-page capture `url` is
the watched results page (pages 2–3: that page), `json_ld` is `[]` and `og` is `{}`; in a status capture `url` is `""`.

## Gözcü (1.2)

The user opens a filtered search (newest first, without logging in) on one of the two Gözcü
sites — sahibinden, arabam (1.3.1, decisions.md U22) — and clicks "Bu sekmeyi izle" (the extension
asks for that site's host permission on that click). Each watched tab is reloaded at its own fixed
interval (1.3, decisions.md U20: default 20 minutes, set per tab in the popup, 5–60; first
refreshes staggered) inside the active hours (default 07:00–24:00, Istanbul time). Page 1, plus
pages 2–3 and the listing pages of section "Gözcü detay (1.3)". Before reading rows the page is
checked for a challenge / CAPTCHA / login / access-denied / HTTP-error page and for "no rows on a
page that had rows before"; such a page stops that tab (state `dogrulama_bekliyor`) until the user
solves it by hand and restarts the watch. Nothing is clicked, typed or solved (1.3.2: a listing page
is scrolled only to bring its damage section into view for a screenshot).

- A capture is written only when a refresh finds rows not sent before on that site: a listing id
  never seen, or a seen listing whose price changed (the extension keeps the last 5,000
  `<listing id>|<price digits>` entries per site; a row without a price is kept as its bare id).
  The first scan of a newly watched search sends all its unseen rows once with
  `Gözcü ilk tarama: evet`. A restart after a wall is not a new baseline: rows that appeared
  meanwhile come as new rows.
- Folder `<yyyyMMdd-HHmmss>_<site>` (as a manual result page). `LİSTE SATIRLARI` holds only the
  new (or re-priced) rows, same 9 columns, page order. The listing id of a row is parsed from its URL like
  `listing_id` (sahibinden digits before `/detay`, arabam trailing 8+ digits).
- `foto-<listing id>.<ext>`: the thumbnail the result row shows, for at most the first 10 new rows
  that have one (extension from the response MIME type; a shared placeholder picture is skipped).
- `rows.json` (optional; may be missing when it could not be saved): one entry per new row, page
  order:

  ```json
  [{"url": "<row url, exactly as in LİSTE SATIRLARI>", "listing_id": "1310352801", "photo": "foto-1310352801.jpg",
    "detail_queued": true}]
  ```

  `photo` is the file name in this folder (Chrome may have renamed it on a conflict) or `null`.
  `detail_queued` (1.3): the row passed the Gözcü's model list and went into its queue, so a
  `Gözcü detay: evet` capture of that listing will follow when the caps allow (within 24 h, else the
  entry is dropped); `false` for every other row (not on the list, a 1.0-litre engine, outside the
  price band, above its model's km limit, or a re-priced listing seen before).
- Pages 2–3 (1.3): when every row of page 1 has a listing id never seen before (more listings
  appeared than one page holds), page 2 is read too, only up to its first row seen before; page 3
  only when page 2 was entirely new; never more. Only the page parameter of the saved URL changes
  (sahibinden `pagingOffset` by `pagingSize`, else 20; arabam `page`); every filter stays as the
  user saved it. Each page's new rows are their own capture as above (`meta.url` = that page). Then
  the tab goes back to the saved search. A restart that finds page 1 all new reads pages 2–3 at the
  next refresh.

### Gözcü detay (1.3)

After a refresh the Gözcü opens new rows of the user's model list in the watched tab itself, one
by one, like a person following the row's link (decisions.md U20: "bi aç bak açıklamasında ne yazıyor").

- Which rows: new listing ids (never re-priced ones) whose title or link names a model of
  `lib/models-whitelist.js` — generated by `tools/make_whitelist.py` from `config/models.yaml`: every
  P1/P2 family and the favourites of U19 (Corolla 1.8 Hybrid, Clio 5 1.3 TCe, Megane 4), with each
  family's model years; X model names ("Corolla Cross") and 1.0-litre engines ("1.0 TCe", "999 cc";
  decisions.md U23) are excluded — whose row price, when shown, is inside the F2 band
  (`config/settings.yaml` price.band_min/max), and whose row km, when shown, is not above the family's
  `kmMax` (U26: 220,000 for the Corolla 1.8 Hybrid, 180,000 for the Clio 5 / Megane 4 favourites,
  200,000 for the rest; such a car is hidden or a visible ❌ anyway, so its page is never opened; a
  row whose title names no engine gets the highest limit of the families it may be). They wait in a
  per-site queue (24 h, at most 40): news first, then the first scan's rows; favourites first, then
  P1, then P2; page order. `rows.json` says `detail_queued: false` for every row not taken.
- Caps: at most 3 listing pages per refresh, 8 per site in any 60 minutes; at least 20 s between
  two pages the Gözcü opens (listing pages, result pages 2–3, the way back), counted from the
  moment the previous one finished loading.
  Fixed numbers, no randomness. The first scan of a newly watched search opens nothing at once (its
  rows wait in the queue). The rest waits for the next refreshes.
- Each page: the wall check first (a strong signal stops the tab: state `dogrulama_bekliyor`, the
  error ends in "(ilan sayfasında)" or "(2. sonuç sayfası)", the tab is left on that page for the
  user, "Yeniden başlat" takes it back to the saved search; an HTTP 404/410 or a redirect away from
  the listing is a removed listing: skipped). Then the manual capture's readers: page text, hidden
  sections, `HASAR ŞEMASI`, `ALANLAR`, report links, up to 6 photos. No typing; before 1.6 no click and
  no PDF download. At the end the tab goes back to the saved search URL, whose page is checked for a
  wall as well.
- Section tabs (1.6, `lib/page-sections.js`), after the page text is read: the page's own visible
  tabs / accordions of the main content whose short label names a section (Açıklama, Boya, Değişen,
  Tramer, Hasar, Ekspertiz, Araç / İlan bilgileri, Özellikler, Donanım, Teknik; "Devamını oku" of a
  shortened description) are clicked one by one, at most 8, damage tabs last so their content stays
  on screen; each waits 0.8 s and then until the page text stops changing (at most 4 s). Never
  clicked: a control already open (`aria-selected` / `aria-expanded`, an open `<details>`, an
  active class), a link to another page (only listed), and any label about a phone, a message,
  WhatsApp, favourites, sharing, complaints, offers, credit / insurance, login, maps, exchange,
  buying, campaigns, damage-history queries ("sorgula"), booking an ekspertiz ("yaptır"), the seller,
  other / similar listings, printing, downloads, videos or photos. A click that leads to another page
  ends the tabs: the listing is read again later without them. The text each click brought goes to
  `AÇILAN SEKMELER`; then `lib/page-damage.js` reads the per-part damage (`HASAR ŞEMASI`, when the
  diagram had no classes). Fixed waits, no randomness, nothing typed or hovered.
- Ekspertiz report (1.6): up to 2 PDFs the page links (as the manual capture: `.pdf` paths and
  sahibinden's `/expertise/<n>/`) are downloaded as `ekspertiz-N.pdf` (60 s each; a non-PDF answer is
  deleted and stays a link); up to 3 pictures of the report — an `<img>` or a link to a picture whose
  file name says "ekspertiz" or whose alt / title / caption / link text names the report ("Ekspertiz
  raporu", "ekspertiz sonucu"; a title "… EKSPERTİZLİ" in a gallery picture's alt does not count; no
  adverts, logos, icons) — as `foto-94` … `foto-96` (`report_image: true`, the type from the answer).
  A report picture that is only the n-th gallery photo, with nothing naming it, is not recognised.
- Screenshots (1.3.2), after the readers and before the next page, with no page load: the page is
  scrolled to its top and `chrome.tabs.captureVisibleTab` takes `foto-91.jpg` (title, price box, main
  photo, info table; JPEG quality 70). Then the damage section the page shows is looked for with the
  readers' own signs — the paint diagram's part/status classes, else a visible damage title ("Boya,
  Değişen ve Ekspertiz Bilgisi", "Boya - Değişen", "Boyalı / Değişen Parçalar", "Hasar Bilgisi",
  "Ekspertiz Raporu"), else an embedded ekspertiz report — only visible elements of the main
  content: a closed tab stays closed and tab buttons and links are never targets. Found below the
  first screen, it is brought into view with `scrollIntoView` (0.6 s to paint) for `foto-92.jpg`; not
  found, or already on the first screen: no second screenshot. Chrome captures only the tab in front
  of its window, so before each screenshot (1.3.3) the Gözcü brings the watched tab and its window to
  the front (`chrome.tabs.update` active, `chrome.windows.update` focused; a minimized window comes
  back), waits 1 s for the paint and leaves them there: the Gözcü computer's Chrome is the Gözcü's
  alone, and its watched tabs may share one window. `captureVisibleTab` needs `<all_urls>` or the
  activeTab grant; the two sites' host permission is not enough. 1.3.3: `<all_urls>` is an optional
  host permission the user grants once with the popup's "Ekran görüntüsü iznini ver" (meant for the
  Gözcü computer only; the extension uses it for nothing else); it stays across browser restarts and
  updates, and status `screenshot_permission` says whether it is granted. Without it the activeTab
  grant of a click on the Kelepir icon in that tab still works (it lasts while the tab stays on the
  same site and ends with a browser restart or an extension reload). A picture that is essentially
  one colour (at least 99.5 % of a 96-pixel-wide sample within 16 levels of its mean colour: a
  minimized window, a locked screen, nothing painted) is dropped. With no grant, a tab that cannot
  be brought forward or a blank picture, the capture has no screenshot (no second one either) and
  says why in `errors` (`Ekran görüntüsü alınamadı: …`); nothing else changes. 1.6: before
  `foto-91.jpg` the Gözcü waits up to 2.5 s for the pictures in view still loading; the damage
  section `readDamage` read (its parts / legend, after the damage tab was opened) is the first target
  for `foto-92.jpg`; then the ekspertiz part (a report picture of the page, else an embedded report
  viewer, else a title "Ekspertiz Raporu / Bilgisi / Sonucu") is brought into view the same way for
  `foto-93.jpg` (`screenshot: "ekspertiz"`) unless the last screenshot shows it already.
- The capture: folder `<yyyyMMdd-HHmmss>_<site>_<listing id>`; `sayfa.txt` exactly as a manual
  `ilan` capture plus the header lines `Gözcü detay: evet` (never `Gözcü: evet`) and `Satır URL: <the
  row link it was opened from, as in LİSTE SATIRLARI>`; `foto-01.<ext>` …
  `foto-06.<ext>` (kind `photo`); 1.3.2 `foto-91.jpg` / `foto-92.jpg` (kind `photo`, `screenshot`
  `top` / `damage`, no `url`; 1.6 `foto-93.jpg` `ekspertiz`); 1.6 `foto-94` … `foto-96` (report
  pictures, `report_image: true`) and `ekspertiz-N.pdf` (kind `pdf`); `meta.json` last: `url` the listing link (canonical when on the
  same site and with the same listing id), `site` the watch's site, `listing_id` from that URL (else
  the row's id), `note` `""`, `report_links` every report-link candidate. The row of the same listing
  came earlier in a rule-6 capture; the app treats the detail as described in watcher rule 8.

### Gözcü status (`<stamp>_gozcu-durum`)

Written on every state change of a watched tab (start, stop, restart, wall, error, paused/resumed
by the active hours, settings) and as a heartbeat every 30 minutes while at least one tab is
watched, inside the active hours. Files: `gozcu-durum.json`, then `meta.json` (`site`
`gozcu-durum`, `url` `""`, `listing_id` null, `files` = `[{name: "gozcu-durum.json", kind: "data"}]`).

```json
{
  "schema": "kelepir-gozcu/1",
  "captured_at": "2026-11-30T07:30:05+03:00",
  "reason": "heartbeat",
  "active": true,
  "in_active_hours": true,
  "interval_min": 20,
  "active_hours": {"start": "07:00", "end": "24:00"},
  "heartbeat_min": 30,
  "tabs": [
    {"site": "sahibinden", "url": "https://www.sahibinden.com/...", "state": "izleniyor",
     "last_refresh": "2026-11-30T07:24:11+03:00", "new_rows_24h": 3, "error": null, "rows": 20,
     "state_since": "2026-11-30T07:00:02+03:00", "interval_min": 20,
     "next_refresh": "2026-11-30T07:44:11+03:00", "details_1h": 3, "details_waiting": 5}
  ],
  "extension_version": "1.4.0",
  "updated_from": null,
  "screenshot_permission": true,
  "request_results": [
    {"token": "r12-0", "result": "ok", "at": "2026-11-30T21:42:10+03:00", "landed_listing_id": "1234567890"},
    {"token": "r7-3", "result": "no_tab", "at": "2026-11-30T21:42:02+03:00", "landed_listing_id": null}
  ]
}
```

- 1.3: `interval_min` at the top is the shortest tab interval (`null` without tabs); per tab
  `interval_min` (its own interval), `next_refresh` (the time of its alarm, `null` when it has none),
  `details_1h` (listing pages of that site opened in the last 60 minutes) and `details_waiting`
  (listings of that site still in the queue).
- 1.3.2: `updated_from`: the version the extension ran before an update to another version (its own
  self-update below, or a reload in `chrome://extensions` after new files), in the first status
  after it (reason `installed`, `extension_version` the new one); `null` in every other status. Only
  a browser that watches tabs writes it (an update on the user's own PC writes no status file).
- 1.3.3: `screenshot_permission`: whether the optional `<all_urls>` permission for the listing-page
  screenshots is granted (`false`: screenshots only where the user clicked the icon in the tab).
  Granting or removing it writes a status capture at once while tabs are watched (reason `settings`;
  `state_change` when a watched site had its access only through it and loses it).
- 1.4: `request_results`: the outcomes of link requests since the previous status capture (always
  present; `[]` when none; each result is in exactly one status capture, in the order they happened;
  at most 100 wait for a status that could not be written). `result`: `ok` (read; a "Gözcü detay"
  capture with `Kelepir isteği: <token>` came before this status), `gone` (HTTP 404/410, or the link
  went to a page that is not that listing / not a listing), `failed` (load retries used up, a wall
  on the page (the tab then stops as usual), a closed tab, a save error, or an invalid request entry),
  `no_tab` (no watched tab for that site). `at`: when it happened. `landed_listing_id`: the listing id
  of the page read (`ok` only; for a short link the listing it landed on), else `null`. A status
  capture (reason `request`, or `state_change` etc. when something else changed too) is written at the end of the job that produced a result (within
  about 2 minutes of it; a failed write is retried by the next request alarm).

- `reason`: `start` | `restart` | `stop` | `state_change` | `settings` | `heartbeat` | `request` (1.4) | `startup` |
  `installed` (after an install, update or reload of the extension; like `startup`, written when it
  changed a watch, e.g. 1.3.1 deleting the watches of the sites U22 removed, and 1.3.2 after an update
  to another version: `updated_from`).
- `active`: false when no tab is watched any more (the user stopped them all): expect no heartbeat.
- `state`: `izleniyor` (watching) | `duraklatildi` (outside the active hours) | `hata` (an error;
  `error` says which; the tab is retried next round after a load/network error or an empty first
  page, otherwise it needs the user) | `dogrulama_bekliyor` (a wall: the tab is stopped until the
  user solves it in the browser and restarts it).
- `error`: Turkish text for the user (e.g. `Cloudflare doğrulama sayfası ("Bir dakika lütfen")`),
  `null` when fine. `new_rows_24h` counts rows sent in the last 24 h (the first scan not included);
  `rows` is the number of rows on the page at the last refresh.
- Alerting (app side): a tab entering `dogrulama_bekliyor` or `hata` -> one Telegram message that
  names the site and the error; no status capture for 45 minutes while `active` and inside
  `active_hours` -> "Gözcü sessiz" (the heartbeat interval is 30 minutes).

### Self-update (1.3.2)

The Gözcü browser runs the extension unpacked from a folder; an update only copies new files there.
At the end of every refresh of a watched tab (never in the middle of one: in that job's own turn of
the queue shared with the manual capture) the extension reads `manifest.json` of its folder
(`fetch(chrome.runtime.getURL('manifest.json'), {cache: 'no-store'})`). A version other than the
running one is first only noted (storage `gozcuUpdate`); a later check that finds the same version
at least 60 s after it was noted calls `chrome.runtime.reload()` when no other job waits (a manual
capture, another tab's refresh), so a folder that is still being copied is never loaded. Chrome
keeps `chrome.storage` (watched tabs, seen lists, queues, visit times) and clears the alarms; the new
version gets `onInstalled` (reason `update`), finds the tabs, sets their alarms again (staggered as
after any update) and writes a status capture with `reason` `installed`, `updated_from` and the new
`extension_version`. Its next refresh is a normal one (no new first scan). One reload per version
(not again within 6 h, so never a loop); an unreadable manifest changes nothing. A packed copy never
differs from its folder.

## Kelepir istekleri (1.4)

The app asks the Gözcü to open listing links the user sent (Telegram, panel). The server never
requests the sites; the Gözcü opens the link in its watched tab like any listing it reads.

- Channel: the app writes `<dosyalar>/gozcu/istekler.json` atomically; on the Gözcü computer
  `deploy/windows/sync-captures.ps1` pulls it every pass into `<extension folder>\istek\istekler.json`
  (`-RequestRemote`, `-ExtensionDir`; `.tmp` then `Move-Item -Force`; a missing remote file keeps the
  local one). The extension reads it with `fetch(chrome.runtime.getURL('istek/istekler.json'),
  {cache: 'no-store'})`; a missing or unreadable file, or one whose `format` is not `kelepir-istek/1`,
  means "no requests" (nothing is forgotten then). The folder `istek\` must survive extension updates
  (robocopy `/MIR` needs `/XD istek`).

```json
{
  "format": "kelepir-istek/1",
  "generated_at": "2026-11-30T21:40:00+03:00",
  "requests": [
    {"token": "r12-0", "site": "sahibinden", "listing_id": "1234567890",
     "url": "https://www.sahibinden.com/ilan/vasita-otomobil-toyota-...-1234567890/detay", "kind": "ilk"},
    {"token": "r7-3", "site": "arabam", "listing_id": null,
     "url": "https://www.arabam.com/...", "kind": "takip"}
  ]
}
```

- Entry rules: `token` matches `^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$` (the app uses `r<id>-<rev>`; a
  repeated token in one file: the first entry counts); `site` `sahibinden` | `arabam`; `url` an
  **https** link on that site's domain or a subdomain (a link on another host, e.g. a URL shortener, is
  not opened); `listing_id` digits (5-15) or `null`; `kind` `ilk` | `takip`. An entry with a good token
  but any other bad field is reported `failed` once. At most 200 entries are read.
- Each token is opened once: the extension keeps the tokens it took (storage `gozcuRequestsHandled`)
  and forgets those the file no longer lists. A new visit of the same listing needs a new token (`rev`+1).
- A 2-minute alarm (`gozcu-istek`, while any tab is watched, also outside the active hours) reads the
  file. A new token for a site without a watched tab (none, or only closed / lost tabs) -> `no_tab`. Every
  other one goes to the **front** of its site's listing queue (`ilk` before `takip`, file order; it
  replaces a queued row of the same listing).
- `ilk`: opened by that alarm at once in the site's watched tab (state watching or paused; a tab that
  waits for the user (wall, error) keeps the request queued until its restart), as its own job at the
  front of the queue shared with refreshes and manual captures (never in parallel with them), at most 6
  in any 60 minutes, with the usual 20 s between pages; then back to the saved search. They count in
  the site's `details_1h` too.
- `takip`: read by the site's next refresh (`readDetails`), inside the active hours and the usual
  caps (3 per refresh, 8 per hour), before the rows the Gözcü found itself.
- `listing_id: null` (a short / share link the app could not parse): whatever listing page of that site
  the link lands on is read (no id compared); its id is `landed_listing_id` and the capture's
  `listing_id`/folder name.
- Result: the usual "Gözcü detay" capture plus `Kelepir isteği: <token>`; every outcome in the next
  status file's `request_results` (section "Gözcü status").

## App link (1.5)

Release 1.1 (docs/release/CONTRACT-1.1.md section 4). Optional: the popup's "Uygulama bağlantısı"
stores the app address (an origin: `http://127.0.0.1:8765`, `http://192.168.1.20:8765`) and the
pairing code the app shows (`gozcu_token` in the app's `data/secrets.yaml`, 24+ url-safe characters),
and asks Chrome for the host permission of exactly that origin (`http://192.168.1.20:8765/*`, which
lies inside the manifest's optional `<all_urls>`: no new manifest entry) on the "Bağlantıyı test et"
click. The link is used only while that permission is granted. **Not configured (or not permitted):
everything above works exactly as in 1.4** (downloads folder, `istek/istekler.json`, the popup's
active hours).

Every call carries the header `X-Kelepir-Token: <code>`; the app compares it in constant time. No
token configured in the app: 403 with a Turkish `detail` ("Gözcü bağlantısı kapalı…"); a wrong code:
401; repeated wrong codes: 429 for 10 minutes. These routes need no panel session and no CSRF/Origin
check (the extension sends `Origin: chrome-extension://<id>`), but the panel's Host check and the
declared size cap apply. Answers are JSON with `Cache-Control: no-store`.

- `GET /api/gozcu/ping` -> `{"app": "kelepir-radar", "version": "1.1.0", "mode": "local"|"server",
  "platforms": ["sahibinden", "arabam"], "active_hours": {"start": "07:00", "end": "24:00"},
  "days": ["mon", …, "sun"]}`. The popup's test shows it; the Gözcü pings at every request alarm (2 min,
  while a tab is watched) and takes `active_hours` as its own (stored, applied to the tabs at once,
  status reason `settings`; the popup's hour fields are locked meanwhile). `days` is informative in 1.5.
  An unreachable app changes nothing.
- `POST /api/gozcu/capture`, `multipart/form-data`: one file part per capture file, the part's
  filename = the file name of this format (field name `files`, any field name is accepted; no other
  form fields), `meta.json` as the last part. The app checks:
  - names only from this format: `sayfa.txt`, `ekran-NN.jpg`, `foto-NN.<ext>` (01–15, 91–99),
    `foto-<listing id>.<ext>`, `ekspertiz-N.pdf`, `rows.json`, `gozcu-durum.json`, `meta.json`
    (`<ext>`: jpg, png, webp, gif, avif, bmp, heic, heif; no `" (1)"` variants, no paths);
  - at most 30 files (meta.json included), 15 MB per file, 60 MB per request;
  - `meta.json`: UTF-8 JSON, `schema` `kelepir-capture/1`, all 14 keys, `capture_id`
    `yyyyMMdd-HHmmss_<site>[_<listing id>]` (≤ 80 characters), and `files[].name` exactly the
    uploaded files (no file missing, none extra).
  It writes the files in `meta.json` order into a hidden temp folder `<watch_dir>/.gozcu-<capture-id>-<random>.tmp`
  (the watcher skips dot folders), `meta.json` last, then renames it to `<watch_dir>/<capture-id>/` in
  one step: the folder watcher sees a complete capture (rule 1) and ingests it as usual. 201
  `{"ok": true, "capture_id", "files"}`; 409 `{"ok": true, "duplicate": true}` when that folder already
  exists (the extension counts it as sent); 400 / 413 with a Turkish `detail` otherwise.
- `GET /api/gozcu/istekler` -> the request file of section "Kelepir istekleri (1.4)" as it is
  (`kelepir-istek/1`); 404 while the app has none, 503 when it is unreadable. The Gözcü reads it
  instead of `istek/istekler.json` (same rules; an error = no requests, nothing forgotten).

Sending. The extension collects the files of one capture in memory instead of downloading them:
generated files (sayfa.txt, screenshots, rows.json, status, meta.json) from their data URLs; photos,
thumbnails and PDFs by reading the page's link with `fetch()` in the browser, as Chrome's download
would (no extra headers; cookies only for a site the extension has the host permission of; a
response over 15 MB is a failed file, `dosya çok büyük (FILE_TOO_LARGE)`). The response type names
the photo (`foto-04.png`), a non-picture / non-PDF answer is dropped with the usual warning, exactly
as with downloads. Then one POST. **Fallback**: when the POST fails (network, timeout, 4xx/5xx other
than 409, or over the limits), the same files are written to the downloads folder after all, in the
same order, `meta.json` last, with `errors` +=
`Uygulamaya gönderilemedi: <reason>; İndirilenler klasörüne kaydedildi`. Status captures and Gözcü
captures follow the same path. The popup shows the last send and ping result.

## Privacy notes for the app (KVKK, spec §1.6)

- Phone numbers are removed from all text and JSON, result rows included. Seller **names are not**
  (the page text has them); the app must still drop them at ingestion.
- Screenshots and photos are not scrubbed (a phone, plate or name can be visible in an image).
- The app link (1.5) changes none of this: the app only receives files; it never proxies or fetches.
- URLs are kept as is. `listing_id` comes from the URL string; the app never fetches marketplace URLs
  (row URLs and photo URLs included). The Gözcü sites are browser-only: the app never requests
  them either (row URLs, thumbnail URLs, listing pages and the watched search URL included).
