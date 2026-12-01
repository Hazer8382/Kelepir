"""Compliant corporate sources (owner: workstream F): Renew, Toyota Xchange, Otokoç (spec 4.3).

First crawl of each source = baseline (store, no alerts, no AI); see ``base`` for the
``RawListing.extra`` flags (``baseline``, ``discovery``, ``source_url``) the pipeline must honour.
- ``base``: sitemap parsing, budgets, pacing, conditional requests, ``run_source``, ``source_url``;
  since 2026-11-30 also the initial phase (first-run budget until the whole current stock is
  ingested), the daily re-check of interesting listings, delivery in batches (``sink``) and
  removed / listed listing ids.
- ``renew`` (list pages carry the full car JSON: a full pass daily, cheapest-first up to the band
  otherwise), ``toyota`` (hidden state div, JSON-LD fallback), ``otokoc`` (JSON-LD + flight data +
  paint diagram labels).
- ``photos``: car photo URLs (``extra['photos']``: absolute, main first, max 8, no logos /
  placeholders / diagrams / avatars) shared by all adapters.
- ``registry``: ``build_source`` / ``enabled_sources`` from settings (CLI ``kaynak-tara``, scheduler).
- ``parts``: Turkish part / paint-status labels -> ``Part`` / ``PartStatus``.
- ``textutil``: small private text helpers.

Added 2026-11-29 (docs/research/more_sources.json, USE verdicts):
- ``b2el`` (shared B2EL dealer platform) + ``ford2el`` (Ford 2.El) and ``otoshops`` (Otoshops);
- ``intercity`` (Intercity 2.El JSON API) and ``nissan_nic`` (Nissan NIC, Konya list page, cookie-less);
- ``fieldmap``: shared field helpers (prices, gearbox/fuel labels, KVKK scrubbing, KZ tramer lines);
- ``blocking``: bot-challenge detection; a blocked source gets health 'blocked' and a >= 24 h back-off.
"""
