"""Generate the synthetic artifacts (ekspertiz.pdf, ilan.png) for golden cases with ``artifacts:``.

Usage (repo root)::

    .\\.venv\\Scripts\\python.exe samples\\golden\\tools\\make_artifacts.py           # all
    .\\.venv\\Scripts\\python.exe samples\\golden\\tools\\make_artifacts.py --case 027

Output: ``samples/golden/artifacts/<case-id>/ekspertiz.pdf`` and ``ilan.png``. After writing, each
file is re-opened and checked (page count, text layer present / absent as intended, Turkish
characters extractable, PNG size). Uses only PyMuPDF and Pillow; no network.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pymupdf
from PIL import Image

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from artifact_content import GOLDEN_DIR, discover_fonts, listing_content, report_content  # noqa: E402
from check_cases import load_case_files  # noqa: E402
from render_ekspertiz import render_ekspertiz_pdf  # noqa: E402
from render_ilan import render_listing_png  # noqa: E402

ARTIFACTS_DIR = GOLDEN_DIR / "artifacts"


def verify_pdf(path: Path, layout: str) -> str:
    doc = pymupdf.open(str(path))
    try:
        text = "".join(page.get_text() for page in doc)
        pages = doc.page_count
        images = sum(len(page.get_images()) for page in doc)
    finally:
        doc.close()
    if layout == "scanned":
        if text.strip():
            raise AssertionError(f"{path}: taranmış PDF'te metin katmanı olmamalı")
        if images < 1:
            raise AssertionError(f"{path}: taranmış PDF'te görüntü yok")
        return f"{pages} sayfa, metin katmanı yok, {images} görüntü"
    for needle in ("ARAÇ EKSPERTİZ RAPORU", "SENTETİK", "Şasi", "Motor kaputu", "Orijinal", "µm"):
        if needle not in text:
            raise AssertionError(f"{path}: metinde {needle!r} yok (Türkçe karakter sorunu?)")
    if "\xa0" in text or "\xad" in text:
        raise AssertionError(f"{path}: metin katmanında NBSP / yumuşak tire var")
    return f"{pages} sayfa, metin katmanı var ({len(text)} karakter)"


def verify_png(path: Path) -> str:
    with Image.open(path) as img:
        w, h = img.size
        if w < 800 or h < 800:
            raise AssertionError(f"{path}: beklenmedik boyut {w}x{h}")
        return f"{w}x{h} px"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Golden vakalar için sentetik ekspertiz PDF / ilan PNG üretir.")
    parser.add_argument("--case", action="append", default=[], help="yalnız bu id(ler)")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    fonts = discover_fonts()
    made = 0
    for path, case in load_case_files():
        spec = case.get("artifacts")
        if not spec or (args.case and str(case["id"]) not in args.case):
            continue
        out_dir = ARTIFACTS_DIR / str(case["id"])
        layout = spec.get("ekspertiz_pdf")
        if layout:
            pdf = render_ekspertiz_pdf(report_content(case), fonts, layout, out_dir / "ekspertiz.pdf")
            print(f"{case['id']}: {pdf.relative_to(GOLDEN_DIR)} [{layout}] — {verify_pdf(pdf, layout)}")
            made += 1
        if spec.get("ilan_png"):
            png = render_listing_png(listing_content(case), fonts, out_dir / "ilan.png")
            print(f"{case['id']}: {png.relative_to(GOLDEN_DIR)} — {verify_png(png)}")
            made += 1
    print(f"{made} dosya üretildi.")
    return 0 if made else 1


if __name__ == "__main__":
    raise SystemExit(main())
