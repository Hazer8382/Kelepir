"""IMAP input (owner: workstream F): Gmail IDLE client with catch-up, router, pass-through parser
(spec 4.2). Alert e-mail links are never followed; IDs are parsed from URL strings.

- ``imap_client``: ``ImapWatcher`` (IDLE + UID catch-up + exactly-once + polling fallback) and the
  36 h marketplace-silence helpers.
- ``router``: ``route`` / ``original_sender`` (unwraps Gmail forwards and rfc822 attachments).
- ``passthrough``: format-agnostic listing rows, MacroDroid push mails, ``parse_mail``.
- ``textutil``: private folding / mail-body helpers.
"""
