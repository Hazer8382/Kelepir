"""User inputs (owner: workstream F). See docs/contracts.md section 5.6.

- ``intake``: file classification, 90 s grouping, ``prepare_input`` (analysis material into the
  analysis folder, raw copies under ``data/raw/girdi`` with the 14-day retention), Telegram
  ``IntakeSessionManager``, ``intake_session`` records, ``apply_page_damage``; report PDFs routed
  to EXTRACT (``report_extract_text`` = scrubbed layout text, ``scrub_report_text``), capture
  photos (``PreparedInput.photos``) and result-page rows (``PreparedInput.list_rows``).
- ``capture``: Chrome extension captures (``kelepir-capture/1``, format 1.1: meta.json, sayfa.txt
  sections incl. 'Sayfa türü' and 'LİSTE SATIRLARI', ``foto-NN`` photos, the page's paint diagram
  as listing part statuses, ``list_raw_listings``).
- ``tiling``: tall screenshots -> overlapping tiles <= 1568 px at native width.
- ``pdf``: text layer with Turkish glyph repair; layout text (X-mark tables as 'Parça: Durum'),
  visual pages (picture diagrams); page rendering for scans.
- ``watch_folder``: ``Downloads/Kelepir/gelen`` poller -> ``islenen/<tarih>_<etiket>_<id>/``;
  extension captures wait for meta.json; moves are retried, never the analysis. Gözcü files go to
  ``gozcu_dir/<tarih>/`` (the app passes ``data/raw/gozcu``), status files need no meta.json.
- ``gozcu``: the Gözcü's files (extension 1.2+, decisions.md U12/U20/U22: sahibinden and arabam
  only): ``gozcu-durum.json`` reader, ``rows.json`` / ``foto-<id>`` row photos and the rows'
  ``detail_queued`` flags, detail captures (``Gözcü detay: evet``), the ``app_state`` keys and the
  Durum snapshot.
- ``links``: link classification; marketplace links and the hosts of the removed Gözcü sites are
  NEVER fetched (IDs parsed offline).
- ``textutil``: small private Turkish text helpers.
"""
