/**
 * Shared constants for the "Kelepir'e gönder" extension.
 * Pure data: safe to import from the service worker, the popup and the tests.
 */

/** Schema id written into meta.json (see FORMAT.md). */
export const CAPTURE_SCHEMA = 'kelepir-capture/1';

/** Default folder, relative to Chrome's download directory (spec 0.5: Downloads\Kelepir\gelen). */
export const DEFAULT_SUBFOLDER = 'Kelepir/gelen';

/** Port name used between the popup and the service worker. */
export const PORT_NAME = 'kelepir-capture';

/** Numeric limits. Tests may override some of them through `ctx.limits`. */
export const LIMITS = Object.freeze({
  maxTextChars: 300_000,
  maxHiddenChars: 60_000,
  /** A hidden container larger than this is split into its children. */
  hiddenBlockMaxChars: 4_000,
  /** A matching hidden container smaller than this grows to its parent (keeps context). */
  hiddenBlockMinChars: 60,
  maxReportCandidates: 5,
  maxPdfDownloads: 3,
  maxScreenshots: 10,
  scrollStepRatio: 0.85,
  /** Chrome allows about 2 captureVisibleTab calls per second; keep a safe gap. */
  minCaptureGapMs: 600,
  /** Wait after each scroll so the page can paint (and lazy images can start loading). */
  scrollSettleMs: 200,
  jpegQuality: 80,
  /** chrome.downloads data URLs must stay well below Chrome's 2 MB URL limit. */
  maxDataUrlChars: 1_800_000,
  maxJsonLdChars: 200_000,
  maxJsonLdBlocks: 20,
  maxFieldPairs: 150,
  captureIdMaxChars: 80,
  historySize: 20,
  historyShown: 5,
  dataDownloadTimeoutMs: 20_000,
  pdfDownloadTimeoutMs: 90_000,
  /** Calling any extension API resets the MV3 service worker idle timer (Chrome 110+). */
  keepAliveMs: 20_000,
  /** Listing photos: popup setting range and default, gap between download starts. */
  maxPhotos: 15,
  defaultPhotoCount: 8,
  maxPhotoCandidates: 40,
  photoStartGapMs: 150,
  photoDownloadTimeoutMs: 30_000,
  /** A photo is at least 400x300 (or 300x400) and not much wider than 2.6:1 (logos, banners). */
  minPhotoWidth: 400,
  minPhotoHeight: 300,
  minPhotoRatio: 0.4,
  maxPhotoRatio: 2.6,
  /** Smallest thumbnail side that may stand for a larger gallery variant. */
  minThumbSide: 40,
  /** Search-result pages: max rows kept, max text of one row, rows needed on unknown sites. */
  maxListRows: 100,
  maxRowChars: 2_000,
  minListRowsGeneric: 3,
});

/**
 * Listing detail paths (tested on the decoded URL path; group 1 = listing id). They are
 * host-agnostic on purpose: a result row is recognised by the shape of its link.
 * sahibinden: /ilan/<slug>-<id>/detay and /ilan/<id>; arabam: /ilan/<...>/<8+ digit id>.
 */
export const LISTING_PATH_SOURCES = Object.freeze([
  '^/ilan/[^/]*?(\\d{6,})/detay/?$',
  '^/ilan/(\\d{6,})/?$',
  '^/ilan/(?:[^/]+/)+(\\d{8,})/?$',
]);

/**
 * Image class/id/alt or URL path that is never a listing photo (tested case-insensitively;
 * tokens must start at a non-letter, so "logosu" matches but "catalog" does not).
 */
export const PHOTO_JUNK_SOURCE =
  '(?<![a-z])(?:logo|icon|ikon|avatar|sprite|badge|rozet|pixel|tracking|tracker|beacon|spacer|blank|placeholder|loading|loader|spinner|flag|bayrak|emoji|favicon|qr|captcha|banner|reklam|sponsor)';

/** Class/id of an image's ancestors (4 levels) that marks ads, logos and avatars. */
export const PHOTO_JUNK_CONTEXT_SOURCE =
  '(?<![a-z])(?:logo|avatar|reklam|sponsor|banner|adsense|adslot|ad-slot|ad_slot|ad-container|ad-wrapper|ad-banner|advertisement|dfp|gpt-ad|google_ads|doubleclick)';

/** img attributes that hold a larger version of the shown picture (zoom/lightbox galleries). */
export const PHOTO_LARGE_ATTRS = Object.freeze([
  'data-zoom-image', 'data-zoom', 'data-zoom-src', 'data-large', 'data-large-src', 'data-big', 'data-full',
  'data-full-src', 'data-fullsrc', 'data-hires', 'data-highres', 'data-image-large', 'data-original-src', 'data-source',
]);

/** img attributes of lazy loaders (the picture itself, not a larger one). */
export const PHOTO_LAZY_ATTRS = Object.freeze(['data-src', 'data-lazy', 'data-lazy-src', 'data-original', 'data-img', 'data-image']);

/** Turkish provinces (and common short names), ASCII-folded, for the il / ilçe column of result rows. */
export const TR_PROVINCES = Object.freeze([
  'adana', 'adiyaman', 'afyonkarahisar', 'afyon', 'agri', 'amasya', 'ankara', 'antalya', 'artvin', 'aydin',
  'balikesir', 'bilecik', 'bingol', 'bitlis', 'bolu', 'burdur', 'bursa', 'canakkale', 'cankiri', 'corum', 'denizli',
  'diyarbakir', 'edirne', 'elazig', 'erzincan', 'erzurum', 'eskisehir', 'gaziantep', 'antep', 'giresun', 'gumushane',
  'hakkari', 'hatay', 'isparta', 'mersin', 'icel', 'istanbul', 'izmir', 'kars', 'kastamonu', 'kayseri', 'kirklareli',
  'kirsehir', 'kocaeli', 'izmit', 'konya', 'kutahya', 'malatya', 'manisa', 'kahramanmaras', 'maras', 'mardin', 'mugla',
  'mus', 'nevsehir', 'nigde', 'ordu', 'rize', 'sakarya', 'samsun', 'siirt', 'sinop', 'sivas', 'tekirdag', 'tokat',
  'trabzon', 'tunceli', 'sanliurfa', 'urfa', 'usak', 'van', 'yozgat', 'zonguldak', 'aksaray', 'bayburt', 'karaman',
  'kirikkale', 'batman', 'sirnak', 'bartin', 'ardahan', 'igdir', 'yalova', 'karabuk', 'kilis', 'osmaniye', 'duzce',
]);

/** Car colours as listing sites write them, ASCII-folded (a row token equal to or starting with one). */
export const CAR_COLORS = Object.freeze([
  'beyaz', 'siyah', 'gri', 'gumus', 'gumus gri', 'fume', 'antrasit', 'kirmizi', 'mavi', 'lacivert', 'kahverengi',
  'kahve', 'bej', 'bordo', 'yesil', 'turuncu', 'sari', 'mor', 'pembe', 'turkuaz', 'altin', 'bronz', 'sampanya', 'krem',
  'sedef', 'haki', 'eflatun', 'inci beyazi',
]);

/** Seller type of a result row (ASCII-folded, apostrophes removed) -> label written to sayfa.txt. */
export const SELLER_TYPES = Object.freeze([
  ['sahibinden', 'Sahibinden'],
  ['galeriden', 'Galeriden'],
  ['yetkili bayiden', 'Yetkili Bayiden'],
  ['yetkili bayi', 'Yetkili Bayiden'],
  ['bayiden', 'Yetkili Bayiden'],
  ['rent a cardan', "Rent a Car'dan"],
  ['rent a car', "Rent a Car'dan"],
]);

/**
 * Keywords that make a hidden element worth keeping. Superset of the requested
 * /boya|değiş|lokal|orijinal|tramer|ekspertiz|hasar|kaput|tavan/i that also survives Turkish
 * upper case ("DEĞİŞEN", "ORİJİNAL"), ASCII spellings ("degisen") and "orjinal"/"expertiz".
 * JS /i folds with toUpperCase, so 'i' never matches 'İ' without the explicit classes.
 */
export const HIDDEN_KEYWORDS_SOURCE =
  'boya|de[gğ][iıİ][sş]|lokal|or[iıİ]?j[iıİ]nal|tramer|e[kx]s?per|hasar|kaput|tavan';

/** A URL is a report-link candidate when it ends with .pdf or matches this (case-insensitive). */
export const REPORT_LINK_SOURCE = 'e[kx]s?pertiz|expertise|rapor|report';

/**
 * Path patterns that look like a PDF file. sahibinden hosts attached reports under
 * image5.sahibinden.com/expertise/72/95/01/... (docs/research/sahibinden.json); requiring a digit
 * after /expertise/ keeps service pages (e.g. a hypothetical /expertise/talep) from being downloaded.
 */
export const PDF_PATH_SOURCE = '\\.pdf$|/expertise/\\d';

/**
 * Paint/damage diagram part keys used as CSS classes on sahibinden-like pages
 * (docs/research/verify_sahibinden.json: 13 parts, "<part-key> <status>" classes).
 */
export const DAMAGE_PARTS = Object.freeze({
  'front-bumper': 'Ön Tampon',
  'front-hood': 'Motor Kaputu',
  roof: 'Tavan',
  'front-right-mudguard': 'Sağ Ön Çamurluk',
  'front-right-door': 'Sağ Ön Kapı',
  'rear-right-door': 'Sağ Arka Kapı',
  'rear-right-mudguard': 'Sağ Arka Çamurluk',
  'front-left-mudguard': 'Sol Ön Çamurluk',
  'front-left-door': 'Sol Ön Kapı',
  'rear-left-door': 'Sol Arka Kapı',
  'rear-left-mudguard': 'Sol Arka Çamurluk',
  'rear-hood': 'Bagaj Kapağı',
  'rear-bumper': 'Arka Tampon',
});

/** Status classes of the diagram, checked in order (local-painted before painted). */
export const DAMAGE_STATUSES = Object.freeze([
  ['^local-?painted', 'Lokal boyalı'],
  ['^painted', 'Boyalı'],
  ['^changed', 'Değişmiş'],
  ['^original', 'Orijinal'],
]);

/**
 * Title of the damage section of a listing page (1.3.2: the Gözcü's second screenshot), tested on
 * the element's own short text in Turkish lower case: "Boya, Değişen ve Ekspertiz Bilgisi",
 * "Boya - Değişen", "Boyalı / Değişen / Lokal Boyalı Parçalar", "Hasar Bilgisi", "Ekspertiz Raporu",
 * "Expertiz Sonucu". Never "Ağır Hasar Kayıtlı" (a field of the info table at the top of the page).
 */
export const DAMAGE_SECTION_SOURCE =
  '(?:^|[^a-zçğıöşü])(?:boya\\W*(?:ve\\W*)?de[gğ][iı][sş]en|de[gğ][iı][sş]en\\W*(?:ve\\W*)?boya|(?:lokal\\W*)?(?:boyal[iı]|de[gğ][iı][sş]en)\\W*par[cç]a|hasar\\W*(?:bilgi|durum|ve\\W*boya)|e[kx]s?pertiz\\W*(?:rapor|bilgi|sonu[cç]))';

/**
 * 1.6: per-part damage read from the page itself when the diagram does not carry sahibinden's
 * classes (arabam's "Boya, Değişen ve Tramer" section: a car diagram coloured per part, a colour
 * legend "Orijinal / Lokal boyalı / Boyalı / Değişmiş / Belirtilmemiş" and the 13 part names; the
 * research names those labels, docs/research/arabam_and_others.json). Comparison forms are folded
 * (Turkish lower case, ASCII, one space): [label written to HASAR ŞEMASI, folded variants]. The
 * labels are DAMAGE_PARTS' (src/kelepir/ingest/capture.py _DIAGRAM_PARTS knows them and "Arka Kaput").
 */
export const DAMAGE_TEXT_PARTS = Object.freeze([
  ['Ön Tampon', ['on tampon', 'front bumper']],
  ['Motor Kaputu', ['motor kaputu', 'motor kaput', 'kaput', 'on kaput', 'front hood', 'hood', 'bonnet']],
  ['Tavan', ['tavan', 'roof']],
  ['Sağ Ön Çamurluk', ['sag on camurluk', 'on sag camurluk', 'front right mudguard', 'front right fender', 'right front fender']],
  ['Sağ Ön Kapı', ['sag on kapi', 'on sag kapi', 'front right door', 'right front door']],
  ['Sağ Arka Kapı', ['sag arka kapi', 'arka sag kapi', 'rear right door', 'right rear door']],
  ['Sağ Arka Çamurluk', ['sag arka camurluk', 'arka sag camurluk', 'rear right mudguard', 'rear right fender', 'right rear fender']],
  ['Sol Ön Çamurluk', ['sol on camurluk', 'on sol camurluk', 'front left mudguard', 'front left fender', 'left front fender']],
  ['Sol Ön Kapı', ['sol on kapi', 'on sol kapi', 'front left door', 'left front door']],
  ['Sol Arka Kapı', ['sol arka kapi', 'arka sol kapi', 'rear left door', 'left rear door']],
  ['Sol Arka Çamurluk', ['sol arka camurluk', 'arka sol camurluk', 'rear left mudguard', 'rear left fender', 'left rear fender']],
  ['Bagaj Kapağı', ['bagaj kapagi', 'bagaj kapak', 'arka kaput', 'bagaj', 'rear hood', 'trunk', 'tailgate']],
  ['Arka Tampon', ['arka tampon', 'rear bumper']],
]);

/**
 * 1.6: status labels of the damage section (folded variants), most severe last. "Belirtilmemiş" is
 * written as it is (the app keeps such a part unknown). A word in a class name / data attribute
 * counts as well ("part changed", "is-painted", "status-orijinal").
 */
export const DAMAGE_TEXT_STATUSES = Object.freeze([
  ['Belirtilmemiş', ['belirtilmemis', 'belirtilmedi', 'not specified', 'unspecified', 'notspecified', 'bilinmiyor']],
  ['Orijinal', ['orijinal', 'original', 'orjinal', 'orginal']],
  ['Lokal boyalı', ['lokal boyali', 'lokal boyanmis', 'lokal boya', 'local painted', 'locally painted', 'local paint', 'lokal', 'local']],
  ['Boyalı', ['boyali', 'boyanmis', 'boyanan', 'painted', 'paint']],
  ['Değişmiş', ['degismis', 'degisen', 'degisti', 'degistirilmis', 'changed', 'replaced']],
]);

/**
 * 1.6: tabs / accordions of a listing page the Gözcü opens like a person reading it (user request
 * 2026-12-03: "arabam'da da sekmelere bak"): a visible control of the main content whose short label
 * names one of these sections (tested on the folded label). Controls that lead to another page, and
 * every label of DETAIL_TAB_DENY_SOURCE (phone, message, favourites, offers, damage-history purchase,
 * similar listings, ...), are never clicked.
 */
export const DETAIL_TAB_SOURCE =
  '(?:^| )(?:aciklama|boya|degisen|degisim|tramer|hasar|e[kx]s?pertiz|eksper|arac bilgi|ilan bilgi|ilan detay|ozellik|donanim|teknik'
  // a shortened description's own "read on" control (a link of that name to another page is never clicked)
  + '|devamini (?:oku|goster|gor)|tamamini (?:oku|goster|gor))';

/**
 * 1.6: a picture of the listing's own ekspertiz report (user request 2026-12-03: "ekspertiz raporu
 * resmi varsa onu al"): an <img> or a link to a picture whose file name says ekspertiz, or whose
 * alt / title / caption / link text names the report itself ("Ekspertiz raporu", "ekspertiz
 * sonucu"; a listing title "... EKSPERTİZLİ" in every gallery picture's alt does not count).
 * Case-insensitive, on the plain and the folded text; never an advert for an ekspertiz service.
 */
export const REPORT_IMAGE_SOURCE = 'e[kx]s?pertiz|expertise|eksper[\\W_]*rapor|hasar[\\W_]*rapor|inspection[\\W_]*report';
export const REPORT_IMAGE_TEXT_SOURCE =
  'e[kx]s?pertiz\\W*(?:rapor|belge|sonu[cç]|formu)|expertise\\W*report|hasar\\W*rapor|inspection\\W*report';
export const REPORT_IMAGE_DENY_SOURCE =
  'kampanya|banner|reklam|yapt[iı]r|randevu|logo|ikon|icon|sorgu|paket|indirim|promo|avatar|sprite|placeholder|teklif';
/** The damage tabs among them: opened last, so their content stays on screen for the reader and the screenshot. */
export const DETAIL_TAB_DAMAGE_SOURCE = '(?:^| )(?:boya|degis|tramer|hasar|e[kx]s?pert|eksper)';
export const DETAIL_TAB_DENY_SOURCE =
  '(?:^| )(?:telefon|numara|ara(?= |$)|arayin|mesaj|whatsapp|sms(?= |$)|favori|takip et|paylas|sikayet|bildir|teklif|kredi|sigorta|kasko|giris|uye ol|uyelik|kayit ol|harita|konum|yol tarifi|takas|rezerv|satin al|hemen al|odeme|kampanya|sorgu|yaptir|randevu|satici|galeri|magaza|diger ilan|benzer|karsilastir|yazdir|indir|video|fotograf|resim|rapor al)';

/** Replacement for scrubbed phone numbers. */
export const PHONE_PLACEHOLDER = '[telefon silindi]';

/** sayfa.txt markers and header values for search-result ("liste") pages. */
export const PAGE_KIND = Object.freeze({ listing: 'ilan', list: 'liste' });
export const LIST_MARKER = '--- LİSTE SATIRLARI ---';
export const LIST_COLUMNS_LINE = '# url | başlık | fiyat | yıl | km | renk | il / ilçe | ilan tarihi | kimden';

// ------------------------------------------------------------------ Gözcü (watcher) mode, 1.2 / 1.3

/**
 * Gözcü numbers and names. The user's own visible Chrome reloads the user's own filtered search
 * tab at a fixed interval and, since 1.3, opens new listings of the user's model list in that same
 * tab one by one, like a person following a link (decisions.md U12, U20). Every wait is a fixed
 * number: nothing here randomises timing, and nothing in a page is typed (1.3.2: a listing page is
 * scrolled for its screenshots; 1.6: the listing page's own section tabs - description, damage,
 * ekspertiz - are clicked like a reader would, never a phone / message / offer control or a link to
 * another page).
 */
export const GOZCU = Object.freeze({
  /**
   * Interval of a site without its own default. The site defaults (decisions.md U20: sahibinden and
   * arabam 20 minutes) are GOZCU_SITES `intervalMin`; every watched tab can be set to its own value
   * (5–60) in the popup.
   */
  defaultIntervalMin: 30,
  minIntervalMin: 5,
  maxIntervalMin: 60,
  defaultActiveStart: '07:00',
  defaultActiveEnd: '24:00',
  /** Status capture while any tab is watched (inside active hours); the app alerts after 45 min of silence. */
  heartbeatMin: 30,
  /** Seen listing ids kept per site (oldest dropped first). */
  seenCap: 5000,
  /** Row thumbnails downloaded per refresh (the first new rows in page order). */
  maxThumbs: 10,
  /** "Şimdi yenile" is refused when the tab was refreshed less than this long ago. */
  minManualGapMs: 60_000,
  loadTimeoutMs: 45_000,
  /** Wait after the page reports "complete" (late scripts render the rows). */
  settleMs: 2_500,
  /** A page without rows is read again this many times in total, rowRetryMs apart. */
  rowAttempts: 3,
  rowRetryMs: 2_500,
  thumbTimeoutMs: 30_000,
  thumbStartGapMs: 150,
  dataTimeoutMs: 20_000,
  hitsWindowMs: 24 * 60 * 60 * 1000,
  /** After a browser start, tabs that are not restored yet are looked for again (1 min apart). */
  startupRetries: 3,
  startupRetryMin: 1,
  keepAliveMs: 20_000,
  // 1.3 (U20): listing pages and result pages 2-3, opened in the watched tab itself.
  /** Fixed gap between two pages the Gözcü opens in one refresh (listing pages, result pages 2-3, the way back). */
  visitGapMs: 20_000,
  /** Listing pages read per refresh on a site without its own number (GOZCU_SITES detailsPerRefresh). */
  detailsPerRefresh: 2,
  /** Listing pages read per site in any 60 minutes. */
  detailsPerHour: 8,
  detailsWindowMs: 60 * 60 * 1000,
  /** Photos saved from one listing page (foto-01 ... foto-06). */
  detailPhotos: 6,
  /** Result pages read in one refresh when every row of page 1 is new (page 1 included). */
  maxPages: 3,
  /** Listings still to read, per site (news first); entries older than the TTL are dropped. */
  detailQueueMax: 40,
  detailQueueTtlMs: 24 * 60 * 60 * 1000,
  /** A listing page that did not load is tried this many times in total. */
  detailAttempts: 2,
  // 1.3.2: screenshots of the listing pages the Gözcü opens, and the self-update of an unpacked copy.
  /** Two screenshots of each listing page the Gözcü opens: the top of the page and its damage section. */
  detailShots: true,
  /** JPEG quality of those screenshots (chrome.tabs.captureVisibleTab). */
  shotQuality: 70,
  /** Wait after a scroll (to the top, to the damage section) before the screenshot: paint, late pictures. */
  shotSettleMs: 600,
  /**
   * 1.3.3: wait after the Gözcü brought the watched tab / its window to the front (the Gözcü
   * computer's Chrome is the Gözcü's alone; Chrome captures only the tab in front): it paints again.
   */
  shotFrontMs: 1_000,
  /**
   * 1.3.3: a screenshot is blank (a minimized window, a locked screen, a page not painted) when at
   * least this share of a small sample of its pixels lies within blankSpread levels (per channel)
   * of its mean colour; it is dropped.
   */
  blankShare: 0.995,
  blankSpread: 16,
  // 1.6 (user request 2026-12-03): the listing page's own tabs, its damage / ekspertiz part.
  /** Open the page's section tabs / accordions (Açıklama, Boya-Değişen-Tramer, Ekspertiz, ...) before reading. */
  detailTabs: true,
  /** Section tabs opened per listing page at most. */
  maxTabClicks: 8,
  /** After a click: at least this long, then until the page text stops changing (at most tabWaitMs). */
  tabSettleMs: 800,
  tabWaitMs: 4_000,
  /** Text kept per opened tab, and for all of them together (sayfa.txt "AÇILAN SEKMELER"). */
  tabTextMax: 20_000,
  tabTextTotal: 60_000,
  /** A screenshot of the listing's ekspertiz part (foto-93) when the damage screenshot does not show it. */
  detailReportShot: true,
  /** Before the first screenshot: wait at most this long for the pictures in view that are still loading. */
  imageWaitMs: 2_500,
  /**
   * The listing's own ekspertiz report: PDFs (ekspertiz-N.pdf) and report pictures (foto-94 ...
   * foto-96: gozcu-plan.js REPORT_IMAGE_STEMS) the page links or shows, at most this many each (0: links only, as
   * before 1.6).
   */
  detailPdfs: 2,
  detailReportImages: 3,
  pdfTimeoutMs: 60_000,
  /** A new version in the extension folder is loaded only when an earlier check saw it at least this long ago. */
  updateSettleMs: 60_000,
  /** The same new version is not reloaded a second time within this time (never a reload loop). */
  updateRetryMs: 6 * 60 * 60 * 1000,
  // 1.4 (U29): listing links the user sent to the app (Telegram / panel), read from the request file.
  /** Request file in the extension folder (deploy/windows/sync-captures.ps1 copies it there from the server). */
  requestFile: 'istek/istekler.json',
  requestFormat: 'kelepir-istek/1',
  /** The request file is read this often (its own alarm, also outside the active hours). */
  requestMin: 2,
  /** `ilk` requests opened by that alarm in any 60 minutes (a `takip` one waits for a normal refresh). */
  requestsPerHour: 6,
  /** Request results kept until a status capture carries them (the oldest dropped beyond this). */
  requestResultsMax: 100,
  requestAlarm: 'gozcu-istek',
  statusSite: 'gozcu-durum',
  statusSchema: 'kelepir-gozcu/1',
  statusFile: 'gozcu-durum.json',
  rowsFile: 'rows.json',
  tabAlarmPrefix: 'gozcu-tab-',
  heartbeatAlarm: 'gozcu-heartbeat',
  startupAlarm: 'gozcu-startup',
});

/**
 * The only sites the Gözcü may watch (U12; U20 and U22 removed the others: sahibinden and arabam
 * remain). `origin` is the optional host permission requested on the user's click (manifest
 * optional_host_permissions); `domain` matches the host and its subdomains ("*." also covers the
 * bare domain, e.g. sahibinden.com). `intervalMin` is the default refresh interval of a newly
 * watched tab, `detailsPerRefresh` the listing pages read per refresh (U20). `paging` addresses
 * result pages 2-3 from the saved search URL, changing only the page parameter `param` (page number
 * or row offset by `step`, the page size from `sizeParam` in the URL, else `size`).
 */
export const GOZCU_SITES = Object.freeze([
  Object.freeze({
    tag: 'sahibinden', label: 'sahibinden', domain: 'sahibinden.com', origin: 'https://*.sahibinden.com/*', intervalMin: 20,
    detailsPerRefresh: 3, paging: Object.freeze({ param: 'pagingOffset', step: 'offset', sizeParam: 'pagingSize', size: 20 }),
    // 1.4.1: the app's share links (https://shbd.io/...) redirect to the listing page; a request on
    // one of these hosts is opened like a short link (no listing id: the page it lands on is read).
    shortHosts: Object.freeze(['shbd.io']),
  }),
  Object.freeze({
    tag: 'arabam', label: 'arabam', domain: 'arabam.com', origin: 'https://*.arabam.com/*', intervalMin: 20,
    detailsPerRefresh: 3, paging: Object.freeze({ param: 'page', step: 'page', sizeParam: 'take' }),
  }),
  /* GOZCU_TEST_SITES (tools/run_real_browser_check.py adds a 127.0.0.1 entry here in its temporary copy) */
]);

/**
 * 1.3.3: the optional host permission for the Gözcü's page screenshots, asked once on the user's
 * click in the popup ("Ekran görüntüsü iznini ver", meant for the Gözcü computer only).
 * chrome.tabs.captureVisibleTab needs <all_urls> or the activeTab grant of a click on the icon in
 * that tab; the two sites' own host permission is not enough (checked in Edge 158, 2026-11-30).
 */
export const SCREENSHOT_ORIGINS = Object.freeze(['<all_urls>']);

/**
 * 1.5 (release 1.1, docs/release/CONTRACT-1.1.md section 4): the optional HTTP link to the app
 * ("Uygulama bağlantısı" in the popup: address + pairing code). Configured, captures are POSTed to
 * the app (the downloads folder is the fallback), link requests come from the app and the Gözcü's
 * active hours from its ping; not configured, everything goes through the downloads folder as
 * before. The host permission of exactly that origin is asked on the user's click (it lies inside
 * the optional <all_urls> of the manifest, so the manifest needs no new entry).
 */
export const APP_LINK = Object.freeze({
  /** storage.local: {url: origin, token, savedAt} and the last ping / send results. */
  storageKey: 'appLink',
  statusKey: 'appLinkStatus',
  tokenHeader: 'X-Kelepir-Token',
  pingPath: '/api/gozcu/ping',
  capturePath: '/api/gozcu/capture',
  requestsPath: '/api/gozcu/istekler',
  /** 1.5.1: the app's model list ({format, rev, whitelist}); cached in storage.local under whitelistKey. */
  whitelistPath: '/api/gozcu/whitelist',
  whitelistFormat: 'kelepir-whitelist/1',
  whitelistKey: 'appWhitelist',
  whitelistTimeoutMs: 15_000,
  /** Without a cached list, a failed fetch is tried again at the earliest after this long. */
  whitelistRetryMs: 10 * 60_000,
  /** Pairing codes: 24-128 url-safe characters (the app generates 32). */
  tokenPattern: /^[A-Za-z0-9_-]{24,128}$/,
  /** The app's limits per capture (meta.json included). */
  maxFiles: 30,
  maxFileBytes: 15 * 1024 * 1024,
  maxTotalBytes: 60 * 1024 * 1024,
  pingTimeoutMs: 10_000,
  requestsTimeoutMs: 15_000,
  postTimeoutMs: 120_000,
});

/** Watch states: stable ids (gozcu-durum.json) and the popup's Turkish labels. */
export const GOZCU_STATES = Object.freeze({
  watching: 'izleniyor',
  verify: 'dogrulama_bekliyor',
  error: 'hata',
  paused: 'duraklatildi',
});
export const GOZCU_STATE_LABELS = Object.freeze({
  izleniyor: 'izleniyor',
  dogrulama_bekliyor: 'doğrulama bekliyor',
  hata: 'hata',
  duraklatildi: 'duraklatıldı',
});

/**
 * Wall (challenge / block / login) markers for the injected detectWall (lib/page-wall.js).
 * Text patterns are tested on folded text: Turkish lower case, ASCII letters, single spaces.
 */
export const WALL_PATTERNS = Object.freeze({
  /** document.title of a challenge interstitial (Cloudflare "Just a moment..." / "Bir dakika lütfen..."). */
  challengeTitle:
    '^(?:just a moment|bir dakika|bir saniye|lutfen bekleyin|attention required|checking your browser|one more step|please wait|please verify|verifying|dogrulaniyor|guvenlik kontrolu|security check|ddos-guard)',
  /**
   * document.title or a main heading of an access-denied / HTTP error page. A bare number is not
   * enough ("500.000 TL - 1.300.000 TL arası ..." is a normal results title): an HTTP code needs
   * its reason phrase.
   */
  deniedTitle:
    '(?:access denied|access to this page has been denied|erisim engellendi|erisim reddedildi|erisiminiz engellendi|you have been blocked|request blocked|request unsuccessful|^forbidden$|too many requests|cok fazla istek|service (?:temporarily )?unavailable|bad gateway|gateway time-?out|internal server error|^error \\d{3,4}\\b|^hata \\d{3}\\b|^[45]\\d\\d\\s*[-:|]?\\s*(?:bad request|unauthorized|forbidden|not found|bulunamadi|method not allowed|request timeout|gone|not implemented|error|hata)\\b)',
  /**
   * Elements of a challenge interstitial (Cloudflare, PerimeterX, Imperva). Not "cf-chl-*" ids:
   * an embedded Turnstile widget (a login box) has those too; widgets are judged by visibility.
   */
  challengeSelector:
    '#challenge-form, #challenge-running, #challenge-stage, #challenge-error-text, #challenge-body-text, #cf-challenge-running, .cf-browser-verification, #cf-please-wait, #trk_jschal_js, form[action*="__cf_chl"], #px-captcha, iframe[src*="_Incapsula_Resource"]',
  /** Script of a challenge page (Cloudflare's orchestrator; its JS-detection script on normal pages is not one). */
  challengeScript: '/cdn-cgi/challenge-platform/(?:[^?#]*/)?orchestrate/',
  /** Visible CAPTCHA / verification boxes (the reCAPTCHA v3 badge is skipped by the detector). */
  captchaBoxSelector:
    '.cf-turnstile, [data-sitekey], .g-recaptcha, .h-captcha, #captcha, .captcha, [id*="captcha" i], [class*="captcha" i]',
  /** Login / verification paths (folded URL path). */
  loginPath:
    '(?:^|/)(?:giris|giris-yap|uye-girisi|uye-giris|uyelik-giris|login|log-in|signin|sign-in|oturum-ac|auth|dogrulama|verify|verification)(?:/|$)',
  /** Verification phrases (folded). In the title or a heading they are a wall; in the page text only with no rows. */
  verifyPhrases: Object.freeze([
    'robot olmadiginizi', 'robot olmadigini', 'robot degilim', 'guvenlik dogrulamasi', 'guvenlik dogrulama',
    'insan oldugunuzu', 'verify you are human', 'verifying you are human', 'are you a robot', "i'm not a robot",
    'i am not a robot', 'unusual traffic', 'olagan disi trafik', 'olagandisi trafik', 'baglantinizin guvenli',
    'checking if the site connection is secure', 'checking your browser', 'press & hold',
    'press and hold', 'basili tutun', 'devam etmek icin dogrulayin', 'dogrulama gerekiyor',
  ]),
  /** Page text read for the phrases (characters). */
  maxTextChars: 20_000,
});

/** Turkish descriptions of a detected wall (popup, gozcu-durum.json `error`). */
export const WALL_MESSAGES = Object.freeze({
  cloudflare: 'Cloudflare doğrulama sayfası ("Bir dakika lütfen")',
  turnstile: 'Doğrulama kutusu (Cloudflare Turnstile)',
  captcha: 'Robot doğrulaması (CAPTCHA)',
  'access-denied': 'Erişim engellendi sayfası',
  http: 'Hata sayfası',
  login: 'Giriş / doğrulama sayfası',
  'verify-text': 'Doğrulama sayfası',
  'no-rows': 'Sonuç satırı kalmadı (önceki yenilemede vardı)',
});
