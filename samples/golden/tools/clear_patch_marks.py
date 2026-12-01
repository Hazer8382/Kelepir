"""Removes the ``awaits_patch`` marker from golden cases whose code patch has landed.

The runner reports such a case as UYARI "awaits_patch (...) yazılı ama vaka geçiyor: işareti kaldırın".
The edit is text-based, so the rest of the case file keeps its formatting and comments.

Usage: .\\.venv\\Scripts\\python.exe samples\\golden\\tools\\clear_patch_marks.py 073 079 080
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

CASES_DIR = Path(__file__).resolve().parents[1] / "cases"
# The key line and its continuation lines (a wrapped scalar is indented deeper than the key).
_MARK = re.compile(r"^(?P<indent>[ ]*)awaits_patch:.*\n(?:(?P=indent)[ ]+\S.*\n)*", re.MULTILINE)


def _has_mark(data: dict) -> bool:
    expect = data.get("expect") or {}
    followup = (data.get("followup") or {}).get("expect") or {}
    return "awaits_patch" in expect or "awaits_patch" in followup


def clear_mark(path: Path) -> bool:
    """Drops the first ``awaits_patch`` key of the case file; False when it has none."""
    text = path.read_text(encoding="utf-8")
    new, count = _MARK.subn("", text, count=1)
    if not count:
        return False
    if _has_mark(yaml.safe_load(new) or {}):
        raise SystemExit(f"{path.name}: awaits_patch silinemedi (beklenmeyen biçim), dosya değişmedi")
    path.write_text(new, encoding="utf-8", newline="\n")
    return True


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    status = 0
    for case_id in argv:
        matches = sorted(CASES_DIR.glob(f"{case_id}-*.yaml"))
        if len(matches) != 1:
            print(f"{case_id}: vaka dosyası bulunamadı")
            status = 1
            continue
        print(f"{case_id}: {'işaret kaldırıldı' if clear_mark(matches[0]) else 'işaret yok'}")
    return status


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
