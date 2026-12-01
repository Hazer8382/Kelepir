"""Helpers for the valuation tests (owner: B).

- Synthetic TSB 'Smarka' workbooks in both encodings: :func:`write_inline_xlsx` reproduces the
  current TSB package byte layout (prefixed ``x:`` namespace, absolute relationship targets,
  inlineStr cells with codes as text, ``t="n"`` numbers, merged title A1:D1);
  :func:`write_shared_xlsx` writes the older style with openpyxl (sharedStrings, numeric codes
  and numeric year headers).
- Real type names/values from 202611R3 for a handful of rows (docs/research/valuation_market.json).
- Factories for listings and comps.
"""

from __future__ import annotations

import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from kelepir.core.enums import Channel, GearboxClass, ListingSource, PriceStatus, SellerType, Visibility
from kelepir.core.models import Listing, PriceInfo
from kelepir.core.timeutil import now
from kelepir.valuation.fair_value import Comp

TITLE = "Kasım 2026"
YEARS = list(range(2026, 2011, -1))  # 2026 ... 2012 (15 model years)

Row = tuple[int, int, str, str, dict[int, int]]

# (Marka Kodu, Tip Kodu, Marka Adı, Tip Adı, {model year: TL}) - values from 202611R3.
SAMPLE_ROWS: list[Row] = [
    (3, 210, "ALFA ROMEO", "MITO 1.4 TB (155) DISTINCTIVE 3 KAPI", {2012: 528128}),
    (53, 2228, "FORD", "ECOSPORT 1.0i ECOBOOST 125 ST-LINE OV", {}),  # all-zero row
    (100, 1383, "TOFAS-FIAT", "EGEA SEDAN URBAN 1.6 M.JET 130 E6D", {2021: 1064716}),
    (100, 1449, "TOFAS-FIAT", "EGEA SEDAN EASY 1.6 M.JET 130 DCT", {2022: 1130428, 2023: 1209000, 2024: 1329000}),
    (100, 1456, "TOFAS-FIAT", "EGEA CROSS URBAN 1.6 M.JET 130 DCT", {2022: 1307636, 2023: 1399000}),
    (122, 1218, "RENAULT (OYAK)", "CLIO HB ICON 1.3 TCE EDC 130", {2019: 1169000}),
    (122, 1239, "RENAULT (OYAK)", "CLIO TOUCH 1.0 TCE X-TRONIC 90", {2021: 1116000, 2022: 1162518, 2023: 1223000}),
    (122, 1243, "RENAULT (OYAK)", "MEGANE SEDAN JOY 1.3 TCE EDC 140 FAZ2", {2021: 1250812, 2022: 1302000}),
    (123, 2186, "RENAULT", "MEGANE HB TOUCH 1.3 TCE 140 EDC", {2019: 1148000, 2020: 1250000}),
    (123, 2270, "RENAULT", "MEGANE E-TECH TECHNO EV60 220", {2023: 1592000, 2024: 1957000}),
    (144, 1269, "TOYOTA", "COROLLA 1.6 VISION", {2019: 1083000, 2020: 1097000}),
    (144, 1270, "TOYOTA", "COROLLA 1.6 VISION MULTIDRIVE S", {2019: 1147163, 2020: 1205000}),
    (144, 1281, "TOYOTA", "COROLLA 1.8 HYBRID VISION E-CVT", {2019: 1377440, 2020: 1510089}),
    (144, 1282, "TOYOTA", "COROLLA 1.8 HYBRID DREAM E-CVT", {2019: 1481372, 2020: 1499955, 2021: 1573924,
                                                               2022: 1721407}),
    (144, 1283, "TOYOTA", "COROLLA 1.8 HYBRID FLAME E-CVT", {2019: 1434438, 2020: 1448925, 2021: 1461271,
                                                               2022: 1598196}),
    (144, 1284, "TOYOTA", "COROLLA 1.8 HYBRID FLAME X-PACK E-CVT", {2021: 1754569, 2022: 1918975}),
    (144, 1302, "TOYOTA", "COROLLA HB 1.8 HYBRID DREAM E-CVT", {2020: 1375785, 2021: 1861045, 2022: 2035000}),
    (144, 1361, "TOYOTA", "COROLLA CROSS 1.8 HYBRID FLAME E-CVT", {2022: 1984000, 2023: 2071000}),
]

_NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
_STYLES = (
    f'<?xml version="1.0" encoding="utf-8"?><x:styleSheet xmlns:x="{_NS_MAIN}"><x:fonts><x:font>'
    '<x:sz val="12" /><x:name val="Calibri" /></x:font><x:font><x:b /><x:sz val="14" />'
    '<x:name val="Arial Tur" /></x:font></x:fonts><x:fills><x:fill><x:patternFill patternType="none" />'
    '</x:fill><x:fill><x:patternFill patternType="gray125" /></x:fill></x:fills><x:borders><x:border>'
    "<x:left /><x:right /><x:top /><x:bottom /><x:diagonal /></x:border></x:borders><x:cellXfs><x:xf />"
    '<x:xf fontId="1" fillId="0" borderId="0" applyFont="1" /><x:xf fontId="1" fillId="0" borderId="0" '
    'applyFont="1" /></x:cellXfs></x:styleSheet>'
)


def col_letter(index: int) -> str:
    """0 -> 'A', 18 -> 'S', 26 -> 'AA'."""
    out = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        out = chr(65 + rem) + out
    return out


def _inline(ref: str, text: str, style: str = "") -> str:
    return f'<x:c r="{ref}"{style} t="inlineStr"><x:is><x:t>{escape(text)}</x:t></x:is></x:c>'


def write_inline_xlsx(path: Path, rows: list[Row] = SAMPLE_ROWS, *, title: str = TITLE,
                      years: list[int] = YEARS, sheet_name: str = "Smarka") -> Path:
    """Current TSB encoding (inlineStr, codes as text), written byte by byte."""
    headers = ["Marka Kodu", "Tip Kodu", "Marka Adı", "Tip Adı", *[str(y) for y in years]]
    xml_rows = [
        '<x:row r="1" ht="50" customHeight="1">' + _inline("A1", title, ' s="1"')
        + '<x:c r="B1" s="1" /><x:c r="C1" s="1" /><x:c r="D1" s="1" /></x:row>',
        '<x:row r="2">' + "".join(_inline(f"{col_letter(i)}2", h, ' s="2"') for i, h in enumerate(headers))
        + "</x:row>",
    ]
    for n, (brand_code, type_code, brand_name, type_name, values) in enumerate(rows, start=3):
        cells = [
            _inline(f"A{n}", str(brand_code)),
            _inline(f"B{n}", str(type_code)),
            _inline(f"C{n}", brand_name),
            _inline(f"D{n}", type_name),
        ]
        for i, year in enumerate(years, start=4):
            cells.append(f'<x:c r="{col_letter(i)}{n}" t="n"><x:v>{values.get(year, 0)}</x:v></x:c>')
        xml_rows.append(f'<x:row r="{n}">' + "".join(cells) + "</x:row>")
    sheet = (
        f'<?xml version="1.0" encoding="utf-8"?><x:worksheet xmlns:x="{_NS_MAIN}"><x:sheetData>'
        + "".join(xml_rows)
        + '</x:sheetData><x:mergeCells><x:mergeCell ref="A1:D1" /></x:mergeCells></x:worksheet>'
    )
    workbook = (
        f'<?xml version="1.0" encoding="utf-8"?><x:workbook xmlns:x="{_NS_MAIN}"><x:sheets>'
        f'<x:sheet name="{escape(sheet_name)}" sheetId="1" r:id="Rsheet1" xmlns:r="{_NS_REL}" /></x:sheets>'
        "</x:workbook>"
    )
    workbook_rels = (
        f'<?xml version="1.0" encoding="utf-8"?><Relationships xmlns="{_NS_PKG}">'
        f'<Relationship Type="{_NS_REL}/styles" Target="/xl/styles.xml" Id="Rstyles" />'
        f'<Relationship Type="{_NS_REL}/worksheet" Target="/xl/worksheets/sheet1.xml" Id="Rsheet1" />'
        "</Relationships>"
    )
    root_rels = (
        f'<?xml version="1.0" encoding="utf-8"?><Relationships xmlns="{_NS_PKG}">'
        f'<Relationship Type="{_NS_REL}/officeDocument" Target="/xl/workbook.xml" Id="Rdoc" /></Relationships>'
    )
    content_types = (
        '<?xml version="1.0" encoding="utf-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/'
        'content-types"><Default Extension="xml" ContentType="application/vnd.openxmlformats-officedocument.'
        'spreadsheetml.sheet.main+xml" /><Default Extension="rels" ContentType="application/vnd.openxmlformats-'
        'package.relationships+xml" /><Override PartName="/xl/styles.xml" ContentType="application/vnd.'
        'openxmlformats-officedocument.spreadsheetml.styles+xml" /><Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml" /></Types>'
    )
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/styles.xml", _STYLES)
        zf.writestr("xl/worksheets/sheet1.xml", sheet)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        zf.writestr("[Content_Types].xml", content_types)
    return path


def write_shared_xlsx(path: Path, rows: list[Row] = SAMPLE_ROWS, *, title: str = TITLE,
                      years: list[int] = YEARS) -> Path:
    """Older TSB encoding: sharedStrings (title as rich-text runs), numeric codes and numeric year
    headers; default namespace and relative relationship targets (written by hand because
    current openpyxl writes inline strings)."""
    strings: list[str] = []
    index: dict[str, int] = {}

    def sidx(text: str) -> int:
        if text not in index:
            index[text] = len(strings)
            strings.append(text)
        return index[text]

    def s_cell(ref: str, text: str) -> str:
        return f'<c r="{ref}" t="s"><v>{sidx(text)}</v></c>'

    def n_cell(ref: str, value: int) -> str:
        return f'<c r="{ref}"><v>{value}</v></c>'

    title_index = len(strings)
    strings.append(title)  # stored as rich text below
    xml_rows = [f'<row r="1"><c r="A1" t="s"><v>{title_index}</v></c></row>']
    header = [s_cell("A2", "Marka Kodu"), s_cell("B2", "Tip Kodu"), s_cell("C2", "Marka Adı"),
              s_cell("D2", "Tip Adı")]
    header += [n_cell(f"{col_letter(i)}2", year) for i, year in enumerate(years, start=4)]
    xml_rows.append('<row r="2">' + "".join(header) + "</row>")
    for n, (brand_code, type_code, brand_name, type_name, values) in enumerate(rows, start=3):
        cells = [n_cell(f"A{n}", brand_code), n_cell(f"B{n}", type_code), s_cell(f"C{n}", brand_name),
                 s_cell(f"D{n}", type_name)]
        cells += [n_cell(f"{col_letter(i)}{n}", values.get(year, 0)) for i, year in enumerate(years, start=4)]
        xml_rows.append(f'<row r="{n}">' + "".join(cells) + "</row>")
    head, _, tail = title.partition(" ")
    items = []
    for i, text in enumerate(strings):
        if i == title_index and tail:
            items.append(f'<si><r><t>{escape(head)}</t></r><r><t xml:space="preserve"> {escape(tail)}</t></r></si>')
        else:
            items.append(f"<si><t>{escape(text)}</t></si>")
    sst = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><sst xmlns="{_NS_MAIN}" '
           f'count="{len(items)}" uniqueCount="{len(items)}">' + "".join(items) + "</sst>")
    sheet = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="{_NS_MAIN}"><sheetData>'
             + "".join(xml_rows) + '</sheetData><mergeCells count="1"><mergeCell ref="A1:D1"/></mergeCells>'
             "</worksheet>")
    workbook = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="{_NS_MAIN}" '
                f'xmlns:r="{_NS_REL}"><sheets><sheet name="Smarka" sheetId="1" r:id="rId1"/></sheets></workbook>')
    workbook_rels = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{_NS_PKG}">'
        f'<Relationship Id="rId1" Type="{_NS_REL}/worksheet" Target="worksheets/sheet1.xml"/>'
        f'<Relationship Id="rId2" Type="{_NS_REL}/sharedStrings" Target="sharedStrings.xml"/>'
        f'<Relationship Id="rId3" Type="{_NS_REL}/styles" Target="styles.xml"/></Relationships>'
    )
    root_rels = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{_NS_PKG}">'
        f'<Relationship Id="rId1" Type="{_NS_REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>'
    )
    sml = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/'
        'package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-'
        'package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/xl/workbook.xml" ContentType="{sml}.sheet.main+xml"/>'
        f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{sml}.worksheet+xml"/>'
        f'<Override PartName="/xl/sharedStrings.xml" ContentType="{sml}.sharedStrings+xml"/>'
        f'<Override PartName="/xl/styles.xml" ContentType="{sml}.styles+xml"/></Types>'
    )
    styles = _STYLES.replace("x:", "").replace(' xmlns:x="', ' xmlns="')
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet)
        zf.writestr("xl/sharedStrings.xml", sst)
        zf.writestr("xl/styles.xml", styles)
    return path


def listing(**kwargs: Any) -> Listing:
    """A user-submitted listing with sensible defaults; ``price=`` sets a cash price."""
    price = kwargs.pop("price", None)
    base: dict[str, Any] = {
        "source": ListingSource.USER,
        "source_listing_id": kwargs.pop("source_listing_id", "t1"),
        "visibility": Visibility.USER_SUBMITTED,
    }
    base.update(kwargs)
    if price is not None:
        base["price"] = PriceInfo(raw=str(price), status=PriceStatus.NAKIT, amount=price, cash=price)
    return Listing(**base)


def corolla(**kwargs: Any) -> Listing:
    defaults: dict[str, Any] = {
        "make": "Toyota", "model": "Corolla", "package_text": "1.8 Hybrid Dream", "fuel": "Hibrit",
        "body": "Sedan", "model_year": 2020, "km": 100_000, "gearbox_class": GearboxClass.E_CVT,
        "seller_type": SellerType.GALLERY,
    }  # fmt: skip
    defaults.update(kwargs)
    return listing(**defaults)


def comp(listing_id: int, price: int, *, k: int | None = 1_500_000, km: int | None = 100_000,
         model_year: int | None = 2020, seller: SellerType = SellerType.GALLERY, batch: str | None = None,
         text: str = "Corolla 1.8 Hybrid Dream", make: str = "Toyota", fuel: str = "Hibrit",
         observed_at: datetime | None = None) -> Comp:
    return Comp(
        listing_id=listing_id, family_key="corolla_e210_sedan", model_year=model_year, km=km, price_cash=price,
        k=k, seller_type=seller, channel=Channel.CORPORATE, observed_at=observed_at or now(), batch_key=batch,
        make=make, text=text, fuel=fuel,
    )
