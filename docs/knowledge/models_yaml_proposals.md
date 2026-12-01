# config/models.yaml önerileri (K-REVIEW, 29.11.2026)

Integrator note, in English. Source of every change: `docs/knowledge/*.json` (merged in `models_kb.json`), TSB 202611R3 rows re-read for this review, and the approved plan. `config/models.yaml` was read from a snapshot (29.11.2026 22:16, 71 families) and never written. Turkish strings inside YAML are user-facing.

**Kısa özet (TR):** A bölümü kanıtlı düzeltmeler (uygulanabilir), B bölümü kullanıcı kararı isteyen grup değişiklikleri (onaysız uygulanmaz), C bölümü aile başına kronik sorun, kontrol, yakın masraf ve satıcı soruları.

## How to read the blocks

- Every block is YAML: optional `_anchors` (copies of models.yaml anchors so the block parses alone; when merging, use the existing `*tok_…` anchors and drop `_anchors`), optional `decision: user`, and `ops`.
- `patch_family` / `patch_variant`: replace the listed fields. `add_variant` / `remove_variant`, `add_x` / `patch_x` / `remove_x` (section `engines|gearboxes|models`), `add_impossible`: as named. `set_extension path: a.b` sets `extensions.a[b]` (free-form, schema-safe).
- Section C puts seller questions and near-term costs under `extensions.knowledge.<family_key>` because `Family`/`Variant` forbid unknown keys. `kb_keys` point into `docs/knowledge/models_kb.json` (F6/uzman.md can load the full variant entry from there). Costs are Kasım 2026 TL, rough (±30 %), mostly independent-shop ranges; low-confidence ones say so in the text.
- Where models.yaml shares a list through an anchor (`&toyota_hybrid_chronic`, `&fiat_dct_chronic`, `&t4_options`, `&dci110_exclude`, `&gdi16_exclude`), edit the anchor once or split it, as noted.

**Validation:** all 90 YAML blocks (200 ops) parse; applied to the snapshot they give a models.yaml that passes `kelepir.config.schemas.ModelsFile` with A+C (71 families) and with A+B+C (71 families); every `tsb_type_patterns` regex compiles. Not run: tests/test_models_yaml.py (pytest not allowed in this task).

## Summary

| Id | Target | Change | Type |
|---|---|---|---|
| P-A01 | auris_e180_hybrid; impossible | auris_e180_hybrid: only MY2017-2018 exist in Turkey | A evidence fix |
| P-A02 | prius_xw30_hybrid | prius_xw30_hybrid: years 2011-2015 and a TSB pattern that skips Prius C | A evidence fix |
| P-A03 | prius_xw50_hybrid | prius_xw50_hybrid: TSB evidence exists; pattern without Prius C | A evidence fix |
| P-A04 | corolla_e210_hb_ts_hybrid; impossible | Corolla HB only 2020-2022, Touring Sports only 2019 | A evidence fix |
| P-A05 | clio5_13tce, clio4; extensions | Clio 5 1.3 TCe EDC also exists as MY2019 (TSB 122-1218) | A evidence fix |
| P-A06 | egea_15_t4_hybrid, egea_cross | Egea 1.5 T4 Hybrid gearbox is wet (Magna 7HDT300) | A evidence fix |
| P-A07 | sandero3_10tce_cvt; x.models | Sandero 3 X-Tronic exists from MY2020; the Easy-R rule must not drop it | A evidence fix |
| P-A08 | taliant_10tce_xtronic | Taliant: TSB pattern and the real reason for Dikkat | A evidence fix |
| P-A09 | megane4_15dci_110; x.models | 2016 Megane 3 'Touch Plus' EDC would be read as Megane 4 dCi 110 (P1) | A evidence fix |
| P-A10 | cerato_yd_16_mpi, cerato_yd_16_crdi_dct; impossible | Cerato YD automatics only MY2016-2018 in TSB | A evidence fix |
| P-A11 | civic_fb7_16, civic_fc5_16 | Civic TSB patterns must skip Eco (factory LPG) rows | A evidence fix |
| P-A12 | sportage_ql/sl, ix35, tucson (gdi_16) | Sportage '1.6 (177) DCT' must not fall into the 1.6 GDI 6AT variant | A evidence fix |
| P-A13 | vitara_ly | Vitara: petrol TSB patterns, 1.4 Boosterjet years | A evidence fix |
| P-A14 | qashqai_j11 | Qashqai J11: years from 2014 and TSB patterns incl. 'MC QASHQAI' | A evidence fix |
| P-A15 | golf_7 | Golf 7: include Golf 7.5 (to MY2020) and the 1.5 TSI | A evidence fix |
| P-A16 | octavia_a7 | Octavia A7: years 2013-2019 and the 1.5 TSI | A evidence fix |
| P-A17 | leon_mk3 | Leon Mk3: years to 2020, 1.0/1.5 EcoTSI variants | A evidence fix |
| P-A18 | x.models (Toyota E150) | Optional: E150 MMT up to MY2014 by E150 trim names | A evidence fix |
| P-A19 | x.models (Toyota diesel) | Toyota diesel automatics: decide by fuel, not only by 'D-4D' | A evidence fix |
| P-A20 | extensions.tsb_known_type_codes | tsb_known_type_codes: codes the groups confirmed | A evidence fix |
| P-B01 | prius_xw30_hybrid | Prius 3: P1 -> P3 (Dikkat) | B user decision |
| P-B02 | megane4_15dci_110 | Megane 4 1.5 dCi 110 EDC (dry DC4): P1 -> P2, or keep P1 with a clutch-report gate | B user decision |
| P-B03 | egea_16_mjet_130_dct, egea_cross (rules) | Egea 1.6 Multijet 130 DCT: keep P1, same gate as P-B02 | B user decision |
| P-B04 | megane4_12tce | Megane 4 1.2 TCe EDC: 2016 builds -> X | B user decision |
| P-B05 | qashqai_j11.digt_12 | Qashqai 1.2 DIG-T X-Tronic: X up to MY2016, P3 for 2017-2018 | B user decision |
| P-B06 | sportage_sl_16_gdi | Sportage SL 1.6 GDI: P2 -> P3 | B user decision |
| P-B07 | sportage_ql_16_gdi | Sportage QL 1.6 T-GDI 7DCT as an explicit P3 variant | B user decision |
| P-B08 | jetta_a6 | Jetta A6 BMT-less 1.2/1.4 TSI (chain EA111, MY<=2014): P2 -> P3 | B user decision |
| P-B09 | leon_mk3, scala | Leon Mk3 and Scala: P3 -> P2 | B user decision |
| P-B10 | clio5_10tce_xtronic | Clio 5 X-Tronic (P1) vs Taliant/Sandero X-Tronic (P3) | B user decision |
| P-B11 | x.engines renault_h5ft_12tce_dry_edc | Captur 1 / Kadjar 1.2 TCe EDC: confirm X | B user decision |
| P-B12 | vitara_ly | Vitara 1.6 DDiS 'AT' is a dry dual clutch (TCSS): add as P3 | B user decision |
| P-B13 | x.models (Megane 3 CVT) | Optional: Megane 3 1.6 CVT -> X | B user decision |
| P-C01..P-C58 | 58 families | chronic_issues, checklist, extensions.knowledge | C content |

## A. Evidence fixes (apply)

### P-A01. auris_e180_hybrid: only MY2017-2018 exist in Turkey

TSB 202611R3 has Auris 1.8 Hybrid only for 2017-2018 (144-1257..1263). A 2013-2016 'Auris Hybrid' is a grey import or a year error, and Toyota TR's Garanti ON and battery cover do not apply. Consistency C04.

```yaml
# P-A01
_anchors:
  tok_ecvt: &tok_ecvt [e-cvt, ecvt, e cvt, hybrid, hibrit]
ops:
  - op: patch_family
    family: auris_e180_hybrid
    set:
      years: {min: 2017, max: 2018}
      extension_years: []
      notes: "Toyota TR ithali yalnız MY2017-2018 (TSB 144-1257..1263: 2017 1.088-1.236M; 2018 1.131-1.279M). MY2013-2016 'Auris Hybrid' TSB'de yok: yurt dışı ithal ya da yıl hatası; Toyota TR Garanti ON ve batarya güvencesi geçmez. Nadir; tek kurumsal örnek kaskonun %25 üstü (toyota-hibrit.json)."
  - op: patch_variant
    family: auris_e180_hybrid
    variant: hybrid_18
    set:
      years: {min: 2017, max: 2018}
      gearbox_options:
        - {gearbox: e_cvt, years: {min: 2017, max: 2018}, label: "e-CVT (hibrit)", tokens: *tok_ecvt}
  - op: add_impossible
    value:
      id: toyota_auris_hybrid_before_2017
      reason: "Auris Hybrid TSB'de yalnız MY2017-2018: 2013-2016 araç yurt dışı ithal ya da yıl hatası (Toyota TR Garanti ON ve batarya güvencesi geçmez)"
      makes: [Toyota]
      models: [Auris]
      tokens: [hybrid, hibrit, "1.8 hybrid"]
      years: {max: 2016}
```

### P-A02. prius_xw30_hybrid: years 2011-2015 and a TSB pattern that skips Prius C

The 202512R6 list has MY2011 Prius 3 rows. The shared pattern `^prius\b(?!.*plug)` also matches 'PRIUS C HYBRID 1.5' (144-1418), a different car. The tier question is P-B01. Consistency C10.

```yaml
# P-A02
_anchors:
  tok_ecvt: &tok_ecvt [e-cvt, ecvt, e cvt, hybrid, hibrit]
ops:
  - op: patch_family
    family: prius_xw30_hybrid
    set:
      years: {min: 2011, max: 2015}
      notes: "TSB: PRIUS 1.8 VVT-i HIBRID CVT ELEGANT/PREMIUM (144-745/746) 2012 0.953-0.998M, 2013 1.066-1.093M, 2014 1.138-1.173M, 2015 1.229-1.279M; 2015 'HYBRID SYNERGY DRIVE' (144-1126/1127). MY2011 yalnız 202512R6 listesinde. 'PRIUS C HYBRID 1.5' (144-1418) başka araçtır. İlan kanıtı yok; satışı zor."
  - op: patch_variant
    family: prius_xw30_hybrid
    variant: hybrid_18
    set:
      years: {min: 2011, max: 2015}
      gearbox_options:
        - {gearbox: e_cvt, years: {min: 2011, max: 2015}, label: "e-CVT (hibrit)", tokens: *tok_ecvt}
      exclude_tokens: [plug-in, phv, plugin, prius c, "1.5"]
      tsb_type_patterns: ['^prius 1\.8\b']
```

### P-A03. prius_xw50_hybrid: TSB evidence exists; pattern without Prius C

The family note says there is no TSB evidence for this generation; TSB has 144-1180 PREMIUM (2016-18) and 144-1236 ADVANCE (2017-18). Consistency C10.

```yaml
# P-A03
ops:
  - op: patch_family
    family: prius_xw50_hybrid
    set:
      notes: "TSB: 144-1180 PRIUS HYBRID 1.8 PREMIUM (2016 1.319M, 2017 1.354M, 2018 1.394M); 144-1236 ADVANCE (2017 1.377M, 2018 1.421M). Kurumsal stokta yok, ilan çok az; satışı zor. Fiyat avantajı yoksa Corolla Hybrid tercih."
  - op: patch_variant
    family: prius_xw50_hybrid
    variant: hybrid_18
    set:
      exclude_tokens: [plug-in, phv, plugin, prius c, "1.5"]
      tsb_type_patterns: ['^prius hybrid 1\.8\b']
```

### P-A04. Corolla HB only 2020-2022, Touring Sports only 2019

TSB: COROLLA HB rows (1.8 Hybrid and 1.2 Turbo) exist only for MY2020-2022; COROLLA TOURING SPORTS 1.8 HYBRID only for MY2019 (144-1395). The family keeps one 2019-2022 range, so wrong-year listings are not flagged. Consistency C05.

```yaml
# P-A04
ops:
  - op: add_impossible
    value:
      id: toyota_corolla_hb_before_2020
      reason: "Corolla HB (1.8 Hybrid ve 1.2 Turbo) TSB'de yalnız MY2020-2022: 2019 ve öncesi 'Corolla HB' yıl ya da kasa hatası (o yıllarda HB = Auris)"
      makes: [Toyota]
      models: [Corolla]
      tokens: [hb, hatchback]
      years: {max: 2019}
  - op: add_impossible
    value:
      id: toyota_corolla_ts_after_2019
      reason: "Corolla Touring Sports TSB'de yalnız MY2019 (144-1395, 1.8 Hybrid): 2020+ TS yıl hatası ya da yurt dışı ithal"
      makes: [Toyota]
      models: [Corolla]
      tokens: [touring sports, touring, ts]
      years: {min: 2020}
  - op: patch_family
    family: corolla_e210_hb_ts_hybrid
    set:
      notes: "Pratikte bant dışı, ilan çok az. TSB: HB hibrit yalnız MY2020-2022 (2020 1.375-1.736M; 2021 1.794-2.235M; 2022 1.963-2.270M), Touring Sports yalnız MY2019 (1.565M). HB/TS Li-ion batarya (sedan NiMH). 1.30M altı ilan sapmadır: tramer, km ve taksi geçmişini doğrula. HB 1.2 Turbo listede yok."
```

### P-A05. Clio 5 1.3 TCe EDC also exists as MY2019 (TSB 122-1218)

models.yaml treats the MY2019 row 'CLIO HB ICON 1.3 TCE EDC 130' as a Clio 4 (P4). Clio 4 never had the 1.3 TCe, and TSB already lists other Clio 5 engines (1.0 TCe 100, 1.0 SCe 72, Blue dCi 115) for MY2019; the 2019/2020 value ratio (1,169/1,216) matches the other Clio 5 rows. Move it to clio5_13tce and let the normal ±1 year check ask for the model year. Consistency C03.

```yaml
# P-A05
_anchors:
  tok_edc7: &tok_edc7 [edc, edc7, edc 7, 7 ileri, 7dct]
ops:
  - op: patch_family
    family: clio5_13tce
    set:
      years: {min: 2019, max: 2020}
      checklist:
        - "MY2019 'CLIO HB ICON 1.3 TCE EDC 130' (TSB 122-1218) de Clio 5'tir (Clio 4'te 1.3 TCe yok): model yılını ruhsattan teyit et"
        - "CLIP ile EDC arıza hafızası, adaptasyon; soğuk/sıcak vites testi"
        - "Yağ seviyesi max üstünde değil (yakıt karışması); antifriz tam, termostat gövdesi kuru"
        - "Ruhsatta 96 kW (1.3 TCe 130)"
        - "LPG yok (direkt enjeksiyon)"
      notes: "MY2020 Touch/Icon/RS Line (122-1232/1229/1255: 1.114/1.217/1.269M) ve MY2019 Icon (122-1218: 1.169M; TSB adında 'HB' öneki olsa da Clio 5). 2021+ görünürse veri hatası; sonraki otomatik Clio 5'ler 1.0 TCe X-Tronic."
  - op: patch_variant
    family: clio5_13tce
    variant: tce13_edc
    set:
      years: {min: 2019, max: 2020}
      gearbox_options:
        - {gearbox: dct_wet, years: {min: 2019, max: 2020}, label: "EDC 7 ileri ıslak çift kavrama", tokens: *tok_edc7}
      tsb_type_patterns: ['^clio (touch|icon|rs line) 1\.3 tce edc 130', '^clio hb icon 1\.3 tce edc 130']
  - op: remove_variant
    family: clio4
    variant: tce13_edc
  - op: patch_family
    family: clio4
    set:
      notes: "Kullanıcının istediği Clio 5 değil; nesil ayrımı için listede. Kuru EDC6'lı 1.2 TCe ve 1.5 dCi otomatikler X. Clio 4'te 1.3 TCe yok: MY2019 '1.3 TCe EDC 130' (TSB 122-1218) Clio 5'tir (clio5_13tce). Clio 4 TSB adları 'CLIO HB' ile başlar (122-1218 istisna)."
  - op: set_extension
    path: tsb_known_type_codes.122-1218
    value: "CLIO HB ICON 1.3 TCE EDC 130, MY2019 (erken Clio 5; Clio 4'te 1.3 TCe yok)"
```

### P-A06. Egea 1.5 T4 Hybrid gearbox is wet (Magna 7HDT300)

models.yaml says `dct_dry` ('kuru varsayıldı'). fiat-egea.json: Magna 7HDT300, the hybrid version of the wet 7DCT300 family (Renault's EDC7 is the same family); clutch and e-motor share one oil circuit (medium-high confidence). F3 is unaffected; risk weight and near-term costs change. In models.yaml edit the `&t4_options` anchor once. Consistency C09.

```yaml
# P-A06
ops:
  - op: patch_variant
    family: egea_cross
    variant: t4_hybrid
    set:
      gearbox_options:
        - {gearbox: dct_wet, years: {min: 2022, max: 2024}, label: "7 ileri ıslak çift kavrama (Magna 7HDT300, 48V hafif hibrit)", tokens: [dct, at, hibrit 130 at], note: "TSB 'AT' burada tork konvertör değil (fiat-egea.json)"}
  - op: patch_variant
    family: egea_15_t4_hybrid
    variant: t4_hybrid
    set:
      gearbox_options:
        - {gearbox: dct_wet, years: {min: 2022, max: 2024}, label: "7 ileri ıslak çift kavrama (Magna 7HDT300, 48V hafif hibrit)", tokens: [dct, at, hibrit 130 at], note: "TSB 'AT' burada tork konvertör değil (fiat-egea.json)"}
```

### P-A07. Sandero 3 X-Tronic exists from MY2020; the Easy-R rule must not drop it

X rule `dacia_symbol_auto_before_2021` marks every automatic Sandero up to MY2020 as Easy-R. TSB has real 2020 CVT rows: 445-1133 'SANDERO STEPWAY PRESTIGE 1.0 TURBO XTRONIC 90' and 445-1140 'SANDERO STEPWAY COMFORT 1.0 TURBO X-TRONIC 90' (1.03-1.06M, in band). The 2020 Sandero 2 Easy-R (0.9 TCe, 445-1123) is still caught by engine tokens and by the global Easy-R tokens. Consistency C07.

```yaml
# P-A07
ops:
  - op: patch_x
    section: models
    id: dacia_symbol_auto_before_2021
    set:
      models: [Logan, Logan MCV, Symbol, Lodgy, Dokker]
      reason: "2021 öncesi otomatik Logan/Symbol/Lodgy/Dokker = Easy-R tek kavramalı robotize (Duster EDC hariç)"
  - op: add_x
    section: models
    value:
      id: dacia_sandero_auto_before_2020
      reason: "MY2019 ve öncesi otomatik Sandero/Stepway = Easy-R robotize (Sandero 3 X-Tronic MY2020'de geldi)"
      makes: [Dacia, Renault]
      models: [Sandero, Sandero Stepway, Stepway]
      years: {max: 2019}
      gearbox_classes: [torque_converter, cvt, e_cvt, dct_wet, dct_dry, amt, unknown]
  - op: add_x
    section: models
    value:
      id: dacia_sandero2_engines_2020
      reason: "MY2020 Sandero 2 otomatikleri (0.9 TCe / 1.5 dCi) Easy-R robotize; MY2020 Sandero 3 1.0 TCe X-Tronic gerçek CVT (TSB 445-1133, 445-1140)"
      makes: [Dacia, Renault]
      models: [Sandero, Sandero Stepway, Stepway]
      tokens: ["0.9", "0.9 tce", "tce 90 e6d", "1.5 dci", "dci 90"]
      years: {min: 2020, max: 2020}
      gearbox_classes: [torque_converter, cvt, e_cvt, dct_wet, dct_dry, amt, unknown]
  - op: patch_family
    family: sandero3_10tce_cvt
    set:
      years: {min: 2020, max: 2024}
      notes: "Sandero 3 X-Tronic MY2020'de geldi (TSB 2020 Stepway Prestige/Comfort 1.0 TURBO X-TRONIC 90: 1.027-1.056M); 2021 0.893-1.119M; 2022 1.077-1.208M; 2023 1.149-1.324M. MY2019 ve öncesi otomatik Sandero ile MY2020 0.9 TCe/1.5 dCi Easy-R = robotize (X). ECO-G fabrika LPG'li. Dikkat gerekçesi mekanik değil (Clio X-Tronic ile aynı aktarma): gövde/boya kalitesi, filo ağırlığı, değer kaybı."
  - op: patch_variant
    family: sandero3_10tce_cvt
    variant: tce10_cvt
    set:
      years: {min: 2020, max: 2024}
      exclude_tokens: [eco-g, sce, "0.9", easy-r, easy r]
      tsb_type_patterns: ['^sandero\b.*(x-?tronic|\bcvt\b)']
```

### P-A08. Taliant: TSB pattern and the real reason for Dikkat

TSB names Taliant automatics '... 1.0 TURBO X-TRONIC 90' (123-2226, 123-2231). The note should say why Taliant is Dikkat while Clio X-Tronic is P1 (same 1.0 TCe 90 + Jatco JF015E). Tier unchanged; see P-B10. Consistency C02.

```yaml
# P-A08
ops:
  - op: patch_variant
    family: taliant_10tce_xtronic
    variant: tce10_xtronic
    set:
      tsb_type_patterns: ['^taliant\b.*x-?tronic']
  - op: patch_family
    family: taliant_10tce_xtronic
    set:
      notes: "TSB X-Tronic ('1.0 TURBO X-TRONIC 90'): 2021 0.935-0.982M; 2022 1.018-1.039M; 2023 1.072-1.094M; 2024 1.128-1.151M. İlanlar kaskonun ~0,92-1,05'i. Dikkat gerekçesi mekanik değil (Clio X-Tronic ile aynı 1.0 TCe 90 + Jatco JF015E): gövde/boya kalitesi, filo ağırlığı, değer kaybı. 'ECO 100' fabrika LPG'li (manuel)."
```

### P-A09. 2016 Megane 3 'Touch Plus' EDC would be read as Megane 4 dCi 110 (P1)

TSB 122-1146 'MEGANE HB TOUCH PLUS 1.5 DCI 110 EDC' has a MY2016 value (0.973M) and no 'E5' in its name, so `megane3_2016_e5` does not catch it and `megane4_15dci_110.dci110_hb` (P1) does. 'Touch Plus' is a Megane 3-only trim. In models.yaml edit the `&dci110_exclude` anchor once. Consistency C08.

```yaml
# P-A09
ops:
  - op: add_x
    section: models
    value:
      id: megane3_2016_touch_plus
      reason: "2016 'Touch Plus' = Megane 3 (TSB 122-1146 'MEGANE HB TOUCH PLUS 1.5 DCI 110 EDC', adında E5 yok): kuru EDC6"
      makes: [Renault]
      models: [Megane]
      tokens: [touch plus]
      years: {min: 2016, max: 2016}
      gearbox_classes: [dct_dry, dct_wet, unknown]
  - op: patch_variant
    family: megane4_15dci_110
    variant: dci110_sedan
    set:
      exclude_tokens: [blue, bluedci, blue dci, e5, euro 5, touch plus]
  - op: patch_variant
    family: megane4_15dci_110
    variant: dci110_hb
    set:
      exclude_tokens: [blue, bluedci, blue dci, e5, euro 5, touch plus]
```

### P-A10. Cerato YD automatics only MY2016-2018 in TSB

TSB 202611R3 has no Cerato YD rows for 2013-2015: petrol 'OV' only 2016-2017, diesel DCT 2016-2018. Consistency C06.

```yaml
# P-A10
ops:
  - op: patch_family
    family: cerato_yd_16_mpi
    set:
      years: {min: 2016, max: 2017}
      notes: "TSB'de Cerato YD yalnız MY2016-2018: benzinli OV 2016 (Comfort 0.970M) ve 2017 (Concept/Concept Techno 0.993-1.006M); 2018'de yalnız dizel DCT. 2013-2015 otomatik Cerato = veri hatası. Galerideki otomatik Cerato'ların çoğu dizel DCT."
  - op: patch_variant
    family: cerato_yd_16_mpi
    variant: mpi_16
    set:
      years: {min: 2016, max: 2017}
  - op: patch_family
    family: cerato_yd_16_crdi_dct
    set:
      years: {min: 2016, max: 2018}
  - op: patch_variant
    family: cerato_yd_16_crdi_dct
    variant: crdi_16_dct
    set:
      years: {min: 2016, max: 2018}
  - op: add_impossible
    value:
      id: kia_cerato_auto_2013_2015
      reason: "TSB'de Cerato YD MY2013-2015 satırı yok (otomatik Cerato yalnız 2016-2018): model yılı / ilk tescil teyit"
      makes: [Kia]
      models: [Cerato]
      years: {min: 2013, max: 2015}
      automatic: true
```

### P-A11. Civic TSB patterns must skip Eco (factory LPG) rows

Current patterns also match 'CIVIC SEDAN ECO ... OV' rows, whose kasko values differ (e.g. 2016 Eco Executive OV 1.297M vs Executive OV 1.108M). F4 already rejects Eco listings (keywords.yaml factory_trims).

```yaml
# P-A11
ops:
  - op: patch_variant
    family: civic_fb7_16
    variant: ivtec_16
    set:
      tsb_type_patterns: ['^civic sedan\b(?!.*\beco\b)(?!.*lpg).*1\.6\b.*\bov\b']
  - op: patch_variant
    family: civic_fc5_16
    variant: ivtec_16
    set:
      tsb_type_patterns: ['^civic sedan\b(?!.*\beco\b).*1\.6 \(125\).*\bov\b']
```

### P-A12. Sportage '1.6 (177) DCT' must not fall into the 1.6 GDI 6AT variant

TSB QL rows: '(132) OV' = 1.6 GDI 6AT, '(177) DCT' = 1.6 T-GDI with dry 7DCT. A listing that writes '1.6 GT-Line DCT' without 'T-GDI' matches `gdi_16` ('1.6') today and gets P2 with a torque converter. In models.yaml edit the `&gdi16_exclude` anchor once (shared by sportage_sl, sportage_ql, ix35, tucson). Consistency C13.

```yaml
# P-A12
ops:
  - op: patch_variant
    family: sportage_ql_16_gdi
    variant: gdi_16
    set:
      exclude_tokens: [t-gdi, tgdi, crdi, "1.7", "2.0", dizel, "177", dct, 7dct, turbo]
  - op: patch_variant
    family: sportage_sl_16_gdi
    variant: gdi_16
    set:
      exclude_tokens: [t-gdi, tgdi, crdi, "1.7", "2.0", dizel, "177", dct, 7dct, turbo]
  - op: patch_variant
    family: ix35_16_gdi
    variant: gdi_16
    set:
      exclude_tokens: [t-gdi, tgdi, crdi, "1.7", "2.0", dizel, "177", dct, 7dct, turbo]
  - op: patch_variant
    family: tucson_tl_16_gdi
    variant: gdi_16
    set:
      exclude_tokens: [t-gdi, tgdi, crdi, "1.7", "2.0", dizel, "177", dct, 7dct, turbo]
```

### P-A13. Vitara: petrol TSB patterns, 1.4 Boosterjet years

TSB 1.4 AT rows run 2016-2021 ('1.4 S AT' 2016-18, '1.4 GL+/GLX AT' 2019-21); asks are 1.25-1.40x kasko, so 2019-2020 are extension years only. Diesel 'DIZEL 4x4 AT' is P-B12.

```yaml
# P-A13
ops:
  - op: patch_family
    family: vitara_ly
    set:
      years: {min: 2015, max: 2020}
      extension_years: [2019, 2020]
  - op: patch_variant
    family: vitara_ly
    variant: vvt_16
    set:
      tsb_type_patterns: ['^vitara 1\.6\b(?!.*dizel).*\bat\b']
  - op: patch_variant
    family: vitara_ly
    variant: boosterjet_14
    set:
      years: {min: 2016, max: 2020}
      extension_years: [2019, 2020]
      tsb_type_patterns: ['^vitara 1\.4\b(?!.*hybrid).*\bat\b']
```

### P-A14. Qashqai J11: years from 2014 and TSB patterns incl. 'MC QASHQAI'

TSB has J11 X-Tronic rows from MY2014 ('QASHQAI 1.2 TURBO ... X-TRONIC', '1.6 DCI ... X-TRONIC') and the facelift as 'MC QASHQAI ...' (2017-2018), with spellings X-TRONIC / XTRONIC / XTR. / XTRO. The 1.2 DIG-T tier is P-B05.

```yaml
# P-A14
ops:
  - op: patch_family
    family: qashqai_j11
    set:
      years: {min: 2014, max: 2018}
      notes: "TSB X-Tronic: 1.2 TURBO 2014 0.80-1.11M, 2015 0.90-1.14M, 2016 0.97-1.27M, 2017 1.07-1.38M; MC QASHQAI 1.2 DIG-T X-Tronic 2017-2018 1.09-1.58M; 1.6 dCi 2014 1.09-1.28M, 2016 1.17-1.57M, 2017 1.29-1.73M, 2018 1.43-1.77M. '1.2 TURBO' = 1.2 DIG-T (H5Ft); 'MC QASHQAI' = makyajlı J11. 2019-2021 1.3 DIG-T / 1.5 dCi ıslak 7DCT (Megane EDC7 ailesi) bant dışı (1.50-2.02M). 2021+ '1.3 DIG-T 158 CVT' = J12."
  - op: patch_variant
    family: qashqai_j11
    variant: dci_16
    set:
      years: {min: 2014, max: 2018}
      tsb_type_patterns: ['^(mc )?qashqai 1\.6 dci\b.*(x-?tro|xtr)']
  - op: patch_variant
    family: qashqai_j11
    variant: digt_12
    set:
      years: {min: 2014, max: 2018}
      tsb_type_patterns: ['^(mc )?qashqai 1\.2.*(x-?tro|xtr)']
```

### P-A15. Golf 7: include Golf 7.5 (to MY2020) and the 1.5 TSI

Plan P2 says 'Golf 7'; Golf 7.5 is the same generation. TSB Golf DSG rows run to 2020 (1.0 TSI 110/115 2017-2020, 1.5 TSI ACT 150 2018-2020). 2019-2020 stay extension years (vw-suzuki-nissan.json: in band only with high km). 2020 '1.5 eTSI' is Golf 8 and is excluded.

```yaml
# P-A15
_anchors:
  tok_dsg: &tok_dsg [dsg, dgs, tiptronic, tipt, t.ronic, s tronic, 7 ileri dsg]
ops:
  - op: patch_family
    family: golf_7
    set:
      years: {min: 2013, max: 2020}
      extension_years: [2019, 2020]
  - op: patch_variant
    family: golf_7
    variant: tsi_10
    set:
      years: {min: 2017, max: 2020}
      exclude_tokens: [etsi, gte]
  - op: add_variant
    family: golf_7
    value:
      key: tsi_15
      engine: "1.5 TSI ACT 130/150 (EA211 evo, Golf 7.5)"
      engine_tokens: ["1.5 tsi", "1.5 tsi act"]
      exclude_tokens: [etsi, gte, ehybrid]
      fuel: [benzin]
      power_hp: [130, 150]
      years: {min: 2018, max: 2020}
      extension_years: [2019, 2020]
      gearbox_options:
        - {gearbox: manual, label: "manuel"}
        - {gearbox: dct_dry, label: "7 ileri DSG DQ200 (kuru, 250 Nm)", tokens: *tok_dsg}
      tsb_type_patterns: ['^golf 1\.5 tsi act 150 dsg']
```

### P-A16. Octavia A7: years 2013-2019 and the 1.5 TSI

TSB Octavia A7 DSG rows run 2013-2019; 1.5 TSI ACT 150 DSG exists for 2018-2019. A8 (2020+, 'e-TEC') is out of band.

```yaml
# P-A16
_anchors:
  tok_dsg: &tok_dsg [dsg, dgs, tiptronic, tipt, t.ronic, s tronic, 7 ileri dsg]
ops:
  - op: patch_family
    family: octavia_a7
    set:
      years: {min: 2013, max: 2019}
      extension_years: [2019]
  - op: add_variant
    family: octavia_a7
    value:
      key: tsi_15
      engine: "1.5 TSI ACT 150"
      engine_tokens: ["1.5 tsi", "1.5 tsi act"]
      exclude_tokens: [rs, vrs, "2.0", e-tec, etec, mhev]
      fuel: [benzin]
      power_hp: [150]
      years: {min: 2018, max: 2019}
      extension_years: [2019]
      gearbox_options:
        - {gearbox: manual, label: "manuel"}
        - {gearbox: dct_dry, label: "7 ileri DSG DQ200 (kuru, 250 Nm)", tokens: *tok_dsg}
      tsb_type_patterns: ['^octavia 1\.5 tsi 150 act dsg']
```

### P-A17. Leon Mk3: years to 2020, 1.0/1.5 EcoTSI variants

TSB Leon Mk3 DSG rows run to 2020 (1.0 EcoTSI 115 2017-2019, 1.5 EcoTSI ACT 150 2018-2020; 1.10-1.49M). The family stops at 2016, so these fall to P4 today. 2020 '1.0 eTSI' is Leon Mk4. Tier stays P3 unless the user approves P-B09.

```yaml
# P-A17
_anchors:
  tok_dsg: &tok_dsg [dsg, dgs, tiptronic, tipt, t.ronic, s tronic, 7 ileri dsg]
ops:
  - op: patch_family
    family: leon_mk3
    set:
      years: {min: 2013, max: 2020}
      extension_years: [2019, 2020]
      notes: "TSB DSG: 2016 0.92-1.09M; 2017 1.0 EcoTSI 1.10M, 1.4 TSI 150 FR 1.26M; 2018 1.12-1.35M; 2019 1.21-1.49M; 2020 1.5 EcoTSI 1.22-1.38M. 2020 '1.0 eTSI' = Leon Mk4 (bant dışı). FR donanımlar sert kullanılmış olabilir (yazılım/chip)."
  - op: add_variant
    family: leon_mk3
    value:
      key: tsi_10
      engine: "1.0 EcoTSI 115"
      engine_tokens: ["1.0 tsi", "1.0 ecotsi", "1.0 eco tsi"]
      exclude_tokens: [etsi, cupra]
      fuel: [benzin]
      power_hp: [115]
      years: {min: 2017, max: 2019}
      gearbox_options:
        - {gearbox: manual, label: "manuel"}
        - {gearbox: dct_dry, label: "7 ileri DSG DQ200 (kuru, 250 Nm)", tokens: *tok_dsg}
      tsb_type_patterns: ['^leon 1\.0 ecotsi 115 dsg']
  - op: add_variant
    family: leon_mk3
    value:
      key: tsi_15
      engine: "1.5 EcoTSI ACT 150"
      engine_tokens: ["1.5 tsi", "1.5 ecotsi", "1.5 eco tsi"]
      exclude_tokens: [etsi, cupra, ehybrid]
      fuel: [benzin]
      power_hp: [150]
      years: {min: 2018, max: 2020}
      extension_years: [2019, 2020]
      gearbox_options:
        - {gearbox: manual, label: "manuel"}
        - {gearbox: dct_dry, label: "7 ileri DSG DQ200 (kuru, 250 Nm)", tokens: *tok_dsg}
      tsb_type_patterns: ['^leon 1\.5 ecotsi act 150 dsg']
```

### P-A18. Optional: E150 MMT up to MY2014 by E150 trim names

models.yaml X `toyota_e150_mmt` covers 2007-2009. toyota-diger.json treats E150 1.6 automatics as MMT up to 2014 (Otokoç listing '1.6 ELEGANT MMT'); TSB 'COROLLA SEDAN 1.6 COMFORT/ELEGANT OV' rows run 2012-2014 (≤826k, below the band). Restricting to E150 trims keeps E170 cars (Life/Touch/Active/Advance/Premium) safe. Medium confidence, tiny impact. Consistency C23.

```yaml
# P-A18
ops:
  - op: add_x
    section: models
    value:
      id: toyota_e150_mmt_2010_2014
      reason: "E150 Corolla/Auris 1.6 otomatik (Comfort/Elegant paketleri; TSB 'COROLLA SEDAN 1.6 ... OV' 2012-2014) MMT robotize sayılır (Otokoç '1.6 ELEGANT MMT'; orta güven). E170/E180 paketleri etkilenmez."
      makes: [Toyota]
      models: [Corolla, Auris]
      tokens: [comfort, comfort extra, elegant]
      years: {min: 2010, max: 2014}
      gearbox_classes: [torque_converter, cvt, e_cvt, dct_wet, dct_dry, amt, unknown]
```

### P-A19. Toyota diesel automatics: decide by fuel, not only by 'D-4D'

toyota-diger.json: in Turkey every Corolla/Auris/Yaris diesel automatic up to MY2018 is the 1.4 D-4D M/M robotized box (TSB has no diesel CVT/AT for them; 2016-2018 Corolla 1.4 D-4D M/M kasko 0.93-1.29M is in band). `toyota_14_d4d_auto` needs a D-4D token; this entry also catches 'Corolla 1.4 Dizel Otomatik'.

```yaml
# P-A19
ops:
  - op: add_x
    section: models
    value:
      id: toyota_diesel_auto_by_fuel
      reason: "Corolla/Auris/Yaris dizel otomatik (MY<=2018) = 1.4 D-4D M/M robotize; TSB'de bu modellerde dizel CVT/AT yok (toyota-diger.json). İlanda D-4D yazmasa da yakıt 'Dizel' + otomatik yeter."
      makes: [Toyota]
      models: [Corolla, Auris, Yaris]
      fuel: [dizel]
      years: {max: 2018}
      gearbox_classes: [torque_converter, cvt, e_cvt, dct_wet, dct_dry, amt, unknown]
```

### P-A20. tsb_known_type_codes: codes the groups confirmed

Informative codes for generation/variant checks (TSB 202611R3).

```yaml
# P-A20
ops:
  - op: set_extension
    path: tsb_known_type_codes.144-1257..1263
    value: "AURIS (TS) 1.8 HYBRID E-CVT <TRIM>, yalnız MY2017-2018"
  - op: set_extension
    path: tsb_known_type_codes.144-745..746
    value: "PRIUS 1.8 VVT-i HIBRID CVT ELEGANT/PREMIUM, MY2012-2015 (Prius 3); 144-1126/1127 HYBRID SYNERGY DRIVE MY2015"
  - op: set_extension
    path: tsb_known_type_codes.144-1180
    value: "PRIUS HYBRID 1.8 PREMIUM, MY2016-2018 (Prius 4)"
  - op: set_extension
    path: tsb_known_type_codes.144-1236
    value: "PRIUS HYBRID 1.8 ADVANCE, MY2017-2018 (Prius 4)"
  - op: set_extension
    path: tsb_known_type_codes.144-1418
    value: "PRIUS C HYBRID 1.5, MY2013 (Prius değil)"
  - op: set_extension
    path: tsb_known_type_codes.144-1302..1306
    value: "COROLLA HB 1.8 HYBRID <TRIM> E-CVT, MY2020-2022"
  - op: set_extension
    path: tsb_known_type_codes.144-1395
    value: "COROLLA TOURING SPORTS 1.8 HYBRID, yalnız MY2019"
  - op: set_extension
    path: tsb_known_type_codes.144-1213..1223
    value: "C-HR 1.8 HYBRID <TRIM> E-CVT (eski kasa), MY2016-2019"
  - op: set_extension
    path: tsb_known_type_codes.144-1295..1297
    value: "C-HR 1.8 HYBRID FLAME/PASSION (X-PACK) E-CVT (makyaj), MY2019-2024"
  - op: set_extension
    path: tsb_known_type_codes.445-1133
    value: "SANDERO STEPWAY PRESTIGE 1.0 TURBO XTRONIC 90, MY2020-2022 (Sandero 3)"
  - op: set_extension
    path: tsb_known_type_codes.445-1140
    value: "SANDERO STEPWAY COMFORT 1.0 TURBO X-TRONIC 90, MY2020-2021 (Sandero 3)"
  - op: set_extension
    path: tsb_known_type_codes.122-1146
    value: "MEGANE HB TOUCH PLUS 1.5 DCI 110 EDC, MY2014-2016 (Megane 3; adında E5 yok)"
  - op: set_extension
    path: tsb_known_type_codes.123-2226
    value: "TALIANT TOUCH 1.0 TURBO X-TRONIC 90, MY2021-2024"
  - op: set_extension
    path: tsb_known_type_codes.800-1078
    value: "SPORTAGE GT-LINE PRESTIGE 1.6 (177) DCT = 1.6 T-GDI kuru 7DCT"
  - op: set_extension
    path: tsb_known_type_codes.130-1036..1037
    value: "VITARA 1.6 GL+/GLX DIZEL 4x4 AT = 1.6 DDiS + TCSS kuru çift kavrama, MY2017-2018"
```

## B. Changes that need the user's OK

The plan was approved by the user; the AI may only downgrade verdicts at runtime, but tier changes in config are the user's call. Each block lists the recommendation. Blocks are valid YAML and were validated together with A and C.

### P-B01. Prius 3: P1 -> P3 (Dikkat)

toyota-hibrit.json: 11-15 years old, past Toyota's 10-year battery cover, Toyota EGR bulletin T-SB-0027-16, EU recalls for the inverter pump (2012), brake booster pump (2013) and software (2014, 2018, 2020); hard to resell. Recommendation: accept. Consistency C11.

```yaml
# P-B01
decision: user
ops:
  - op: patch_family
    family: prius_xw30_hybrid
    set:
      tier: P3
```

### P-B02. Megane 4 1.5 dCi 110 EDC (dry DC4): P1 -> P2, or keep P1 with a clutch-report gate

renault.json proposes P2: the dry DC4 is the Getrag 6DCT250 family (Ford PowerShift) and the same box puts Clio 4/Fluence in Asla and Captur 1/Kadjar/Duster in Dikkat; in-band cars mostly have 150-270k km; a clutch job is 90-190k TL. The plan already says 'kuru kavrama, aşınma ölçümü istenir', so the user chose P1 knowingly. Recommendation (consistent with Egea 130 DCT, P-B03): keep P1 and add a rules/AI gate: no ALINIR without a clutch-wear printout (models.yaml already lists it as mandatory in the checklist). Apply this block only if the user prefers P2. Consistency C01.

```yaml
# P-B02
decision: user
ops:
  - op: patch_family
    family: megane4_15dci_110
    set:
      tier: P2
```

### P-B03. Egea 1.6 Multijet 130 DCT: keep P1, same gate as P-B02

fiat-egea.json: the 130 HP car uses the same dry C635 as the 120 HP car (P2) plus AdBlue; clutch changes at ~48k km are reported. Recommendation: keep P1, give no ALINIR without a DCT scan (clutch wear/adaptation), write the clutch cost into the negotiation. Only a checklist line in models.yaml (section C); the gate belongs to rules (owner C) or uzman.md (owner E). No YAML tier change.

### P-B04. Megane 4 1.2 TCe EDC: 2016 builds -> X

renault.json: H5Ft oil burning depends on engine build date 10/2012-07/2016 (alVolante); vw-suzuki-nissan.json gives 10/2012-06/2016 (French lawsuit). models.yaml already makes Captur 1/Kadjar 1.2 TCe EDC X for the same engine. Recommendation: accept (2017-2019 stay P3 with an oil test). Consistency C12.

```yaml
# P-B04
decision: user
ops:
  - op: patch_variant
    family: megane4_12tce
    variant: tce12_sedan
    set:
      gearbox_options:
        - {gearbox: dct_wet, years: {min: 2016, max: 2016}, label: "EDC 7 ileri (ıslak, orta güven) - 2016 üretim H5Ft", tier: X, note: "H5Ft yağ yakma penceresi: motor üretimi 10/2012-07/2016 (renault.json)"}
        - {gearbox: dct_wet, years: {min: 2017, max: 2019}, label: "EDC 7 ileri (ıslak, orta güven)"}
  - op: patch_variant
    family: megane4_12tce
    variant: tce12_hb
    set:
      gearbox_options:
        - {gearbox: dct_wet, years: {min: 2016, max: 2016}, label: "EDC 7 ileri (ıslak, orta güven) - 2016 üretim H5Ft", tier: X, note: "H5Ft yağ yakma penceresi: motor üretimi 10/2012-07/2016 (renault.json)"}
        - {gearbox: dct_wet, years: {min: 2017, max: 2018}, label: "EDC 7 ileri (ıslak, orta güven)"}
```

### P-B05. Qashqai 1.2 DIG-T X-Tronic: X up to MY2016, P3 for 2017-2018

vw-suzuki-nissan.json: H5Ft (same engine as Renault 1.2 TCe) burns oil and fails; engines built 10/2012-06/2016 are the subject of a 2023 French lawsuit. The plan does not name the car (default Dikkat; models.yaml P4). Recommendation: accept, for one consistent H5Ft rule with P-B04. Consistency C12.

```yaml
# P-B05
decision: user
_anchors:
  tok_xtronic: &tok_xtronic [x-tronic, xtronic, x tronic, xtr, xtro, cvt]
ops:
  - op: patch_variant
    family: qashqai_j11
    variant: digt_12
    set:
      tier: P3
      gearbox_options:
        - {gearbox: manual, label: "manuel"}
        - {gearbox: cvt, years: {min: 2014, max: 2016}, label: "Xtronic CVT - 1.2 DIG-T (H5Ft), 2016 ve öncesi", tokens: *tok_xtronic, tier: X, note: "H5Ft yağ yakma: motor üretimi 10/2012-06/2016 (vw-suzuki-nissan.json)"}
        - {gearbox: cvt, years: {min: 2017, max: 2018}, label: "Xtronic CVT", tokens: *tok_xtronic}
```

### P-B06. Sportage SL 1.6 GDI: P2 -> P3

honda-hyundai-kia.json: cars are 11-13 years old, GDI oil consumption/carbon/HP pump risks, in-band listings at 126-231k km. Alternative: keep P2 and require an oil-consumption test (endoscope/compression). Consistency C13.

```yaml
# P-B06
decision: user
ops:
  - op: patch_family
    family: sportage_sl_16_gdi
    set:
      tier: P3
```

### P-B07. Sportage QL 1.6 T-GDI 7DCT as an explicit P3 variant

The plan's P2 wording 'Sportage 1.6 benzinli otomatik' also covers the T-GDI with the dry 7DCT that the plan keeps in Dikkat for diesels. Today there is no variant, so it behaves as P4 (unlisted, also Dikkat in plan terms); an explicit variant fixes the gearbox class to dct_dry. Recommendation: accept. Consistency C13.

```yaml
# P-B07
decision: user
ops:
  - op: add_variant
    family: sportage_ql_16_gdi
    value:
      key: tgdi_16_dct
      engine: "1.6 T-GDI 177 (turbo benzin)"
      engine_tokens: ["1.6 t-gdi", t-gdi, tgdi, "1.6 turbo", "177"]
      fuel: [benzin]
      power_hp: [177]
      years: {min: 2016, max: 2018}
      tier: P3
      gearbox_options:
        - {gearbox: dct_dry, years: {min: 2016, max: 2018}, label: "7 ileri kuru çift kavrama (7DCT)", tokens: [dct, 7dct]}
      tsb_type_patterns: ['^sportage\b.*\(?177\)?.*\bdct\b']
      notes: "Plan 'Sportage 1.6 benzinli otomatik' (P2) ifadesi bunu da kapsıyor; kuru 7DCT dizelde Dikkat olduğu için Dikkat (honda-hyundai-kia.json). Çoğu ilan bant dışı (1,37 M+)."
```

### P-B08. Jetta A6 BMT-less 1.2/1.4 TSI (chain EA111, MY<=2014): P2 -> P3

vw-suzuki-nissan.json: CBZ/CAX EA111 engines have chain stretch risk. TSB keeps non-BMT names until 2016 although the 2015+ cars are EA211, so only MY<=2014 is a safe cut; for 2015-2016 ask for the engine code (section C checklist). Recommendation: accept. Consistency C14.

```yaml
# P-B08
decision: user
_anchors:
  tok_dsg: &tok_dsg [dsg, dgs, tiptronic, tipt, t.ronic, s tronic, 7 ileri dsg]
ops:
  - op: patch_variant
    family: jetta_a6
    variant: tsi_12
    set:
      gearbox_options:
        - {gearbox: manual, label: "manuel"}
        - {gearbox: dct_dry, years: {max: 2014}, label: "7 ileri DSG DQ200 - BMT'siz EA111 zincirli motor (CBZ)", tokens: *tok_dsg, tier: P3, note: "EA111 zincir uzaması; zincir faturası yoksa riskli (vw-suzuki-nissan.json)"}
        - {gearbox: dct_dry, years: {min: 2015}, label: "7 ileri DSG DQ200 (kuru, 250 Nm)", tokens: *tok_dsg}
  - op: patch_variant
    family: jetta_a6
    variant: tsi_14
    set:
      gearbox_options:
        - {gearbox: manual, label: "manuel"}
        - {gearbox: dct_dry, years: {max: 2014}, label: "7 ileri DSG DQ200 - BMT'siz EA111 zincirli motor (CAX)", tokens: *tok_dsg, tier: P3, note: "EA111 zincir uzaması; zincir faturası yoksa riskli (vw-suzuki-nissan.json)"}
        - {gearbox: dct_dry, years: {min: 2015}, label: "7 ileri DSG DQ200 (kuru, 250 Nm)", tokens: *tok_dsg}
```

### P-B09. Leon Mk3 and Scala: P3 -> P2

vw-suzuki-nissan.json: same engines and DQ200 as Golf 7 / Polo AW (P2); the only difference is slower resale. The plan's 'Seat/Skoda küçük DSG' Dikkat line can stay for Ibiza, Arona, Rapid and Fabia. Recommendation: accept (FR trims: warn about chip/hard use). Consistency C14.

```yaml
# P-B09
decision: user
ops:
  - op: patch_family
    family: leon_mk3
    set:
      tier: P2
  - op: patch_family
    family: scala
    set:
      tier: P2
```

### P-B10. Clio 5 X-Tronic (P1) vs Taliant/Sandero X-Tronic (P3)

renault.json: all three share the 1.0 TCe 90 + Jatco JF015E. Two consistent options: (a) keep the plan and state the Taliant/Sandero reason as body, paint and resale (already in P-A07/P-A08 notes); (b) move Clio X-Tronic to P2. Recommendation: (a), the user listed Clio X-Tronic in P1 explicitly. The block below is option (b). Consistency C02.

```yaml
# P-B10
decision: user
ops:
  - op: patch_family
    family: clio5_10tce_xtronic
    set:
      tier: P2
```

### P-B11. Captur 1 / Kadjar 1.2 TCe EDC: confirm X

The plan lists 'Captur 1 / Kadjar / Duster kuru EDC' under Dikkat; models.yaml (and renault.json) already exclude the 1.2 TCe EDC versions as X (`renault_h5ft_12tce_dry_edc`: H5Ft + dry EDC, same as the Asla Clio 4 1.2 TCe EDC). Recommendation: keep X and tell the user. Apply the block only if the user wants them back in Dikkat.

```yaml
# P-B11
decision: user
ops:
  - op: remove_x
    section: engines
    id: renault_h5ft_12tce_dry_edc
```

### P-B12. Vitara 1.6 DDiS 'AT' is a dry dual clutch (TCSS): add as P3

vw-suzuki-nissan.json: TSB writes 'VITARA 1.6 GL+/GLX DIZEL 4x4 AT' (2017-2018, 1.00-1.10M) but the box is Suzuki's TCSS dry dual clutch, not the petrol 6AT. Today there is no variant (P4). If the user keeps 'Suzuki Vitara' P2 for the diesel, add the variant without `tier` (gearbox class still becomes dct_dry). Consistency C14.

```yaml
# P-B12
decision: user
ops:
  - op: add_variant
    family: vitara_ly
    value:
      key: ddis_16
      engine: "1.6 DDiS 120 dizel (TCSS)"
      engine_tokens: ["1.6 ddis", ddis, "1.6 dizel", dizel]
      fuel: [dizel]
      power_hp: [120]
      years: {min: 2016, max: 2018}
      tier: P3
      gearbox_options:
        - {gearbox: manual, label: "manuel"}
        - {gearbox: dct_dry, label: "6 ileri TCSS kuru çift kavrama (TSB 'AT' yazar)", tokens: [at, tcss]}
      tsb_type_patterns: ['^vitara\b.*dizel.*\bat\b']
      notes: "TSB 'VITARA 1.6 GL+/GLX DIZEL 4x4 AT' (2017-2018: 1.00-1.10M) tork konvertör değil, kuru çift kavrama (vw-suzuki-nissan.json). Plan 'Suzuki Vitara' P2; dizel için Dikkat önerisi."
```

### P-B13. Optional: Megane 3 1.6 CVT -> X

renault.json proposes Asla for Megane 3 EDC and CVT (EDC is already X). The 1.6 16V 115 CVT (TSB 2012-2016, 0.71-0.97M) is an old Jatco CVT with an NA engine; no chronic-failure evidence was collected. Recommendation: leave it P4 unless the user wants it hidden.

```yaml
# P-B13
decision: user
ops:
  - op: add_x
    section: models
    value:
      id: megane3_cvt
      reason: "Megane 3 1.6 16V 115 CVT (2012-2016; TSB 122-1106/1110/1114/1134/1138/1144): eski CVT + atmosferik 1.6; renault.json Asla önerir"
      makes: [Renault]
      models: [Megane]
      tokens: [cvt, x-tronic, xtronic]
      years: {max: 2016}
      gearbox_classes: [cvt, unknown]
```

## C. Content per family (chronic issues, checks, near-term costs, seller questions)

Replaces the current `chronic_issues` / `checklist` of each family with variant-specific lines from the group files (several families now share one generic Toyota hybrid or Fiat DCT list). Seller questions are taken from the group files via `models_kb.json` (deduplicated, max 7).

### P-C01. corolla_e210_sedan_hybrid

```yaml
# P-C01
ops:
- op: patch_family
  family: corolla_e210_sedan_hybrid
  set:
    chronic_issues:
    - 'e-CVT ve 2ZR-FXE sağlam: debriyaj, tork konvertörü, triger kayışı ve DPF yok.'
    - 'Hibrit batarya yaşlanması (10 yaş / ~200 bin km sonrası): gösterge hızla dolup boşalır, P0A80/P0A7F; yenilenmiş 35-70 bin, Toyota yeni 110-170 bin TL (tahmin).'
    - '12V akü zayıflığı en sık arıza: READY olmaz, uyarı mesajları (5-9 bin TL).'
    - Batarya fanı/filtresi tozla tıkanır, batarya ısınır (1-3 bin TL).
    - 'Az kullanılan arka fren: disk pası, kaliper sıkışması (aks başı 6-15 bin TL, tahmin).'
    - 'E210: yalıtım, torpido/ayna gıcırtısı, multimedya donması (düşük önem).'
    checklist:
    - Toyota Hibrit Sistem Kontrolü raporu (son 12 ay; 4 yıl/85 bin km sonrası ~3-5 bin TL) ve Toyota servis dökümü
    - 'OBD blok voltaj farkı: sakin sürüşte 0,1-0,2 V normal; yükte sürekli 0,3 V üstü zayıf blok; 0,5 V üstü ya da P0A80 = yakın batarya masrafı'
    - 'Kod geçmişi: P0A80, P0A7F, P0A93 (invertör soğutma), P0300-P0304'
    - Garanti ON (10 yıl ve 160 bin km altı) ve batarya güvencesi (10 yaşa kadar, km sınırsız; taksi ve yurt dışı ithal hariç)
    - 'Taksi/filo izi: ruhsat kullanım şekli, yılda 35 bin km üstü, Toyota kayıtlarında km sürekliliği'
    - 'Sel izi: arka koltuk altı ve bagaj tabanında nem/pas (hibritte ağır risk)'
- op: set_extension
  path: knowledge.corolla_e210_sedan_hybrid
  value:
    kb_keys:
    - toyota/corolla/e210/1.8-hybrid/2019-2022
    seller_questions:
    - Bakımlar Toyota'da mı yapıldı? Son bakım kaç km'de, kayıt ya da fatura var mı?
    - Son Hibrit Sistem Kontrolü ne zaman yapıldı, raporu var mı?
    - Hibrit batarya, invertör, su pompası ya da 12V akü hiç değişti mi?
    - '''Hibrit sistemi kontrol edin'' ya da fren/ABS uyarısı hiç yandı mı?'
    - Taksi, kiralık/filo ya da engelli (ÖTV muaf) alımı mı? İlk tescil ne zaman?
    - Geri çağırmalar yapıldı mı? Şasi numarasını paylaşır mısınız?
    - Satıştan önce Toyota'da periyodik bakım ve hibrit kontrol yaptırır mısınız? (Garanti ON ve batarya güvencesi araca bağlı, alıcıya geçer.)
    near_term_costs:
    - {item: 12V akü (5 yaş üstüyse), cost_tl: [5000, 9000], when: akü tarihi 5 yaş üstü}
    - {item: 'Ağır bakım (buji, sıvılar)', cost_tl: [9000, 30000], when: ~90 bin km}
    - {item: Motor + invertör antifrizi, cost_tl: [4000, 14000], when: ilk ~160 bin km / 10 yıl}
    - {item: Hibrit batarya, cost_tl: [35000, 170000], when: 'OBD farkı 0,5 V üstü ya da P0A80; yenilenmiş 35-70 bin, yeni 110-170 bin'}
```

### P-C02. corolla_e210_hb_ts_hybrid

```yaml
# P-C02
ops:
- op: patch_family
  family: corolla_e210_hb_ts_hybrid
  set:
    chronic_issues:
    - 'e-CVT ve 2ZR-FXE sağlam: debriyaj, tork konvertörü, triger kayışı ve DPF yok.'
    - 'Hibrit batarya yaşlanması (10 yaş / ~200 bin km sonrası): gösterge hızla dolup boşalır, P0A80/P0A7F; yenilenmiş 35-70 bin, Toyota yeni 110-170 bin TL (tahmin).'
    - '12V akü zayıflığı en sık arıza: READY olmaz, uyarı mesajları (5-9 bin TL).'
    - Batarya fanı/filtresi tozla tıkanır, batarya ısınır (1-3 bin TL).
    - 'Az kullanılan arka fren: disk pası, kaliper sıkışması (aks başı 6-15 bin TL, tahmin).'
    - HB/TS ithal ve Li-ion batarya; HB 2020-22, TS yalnız 2019 (TSB).
    checklist:
    - Toyota Hibrit Sistem Kontrolü raporu (son 12 ay; 4 yıl/85 bin km sonrası ~3-5 bin TL) ve Toyota servis dökümü
    - 'OBD blok voltaj farkı: sakin sürüşte 0,1-0,2 V normal; yükte sürekli 0,3 V üstü zayıf blok; 0,5 V üstü ya da P0A80 = yakın batarya masrafı'
    - 'Kod geçmişi: P0A80, P0A7F, P0A93 (invertör soğutma), P0300-P0304'
    - Garanti ON (10 yıl ve 160 bin km altı) ve batarya güvencesi (10 yaşa kadar, km sınırsız; taksi ve yurt dışı ithal hariç)
    - 'Taksi/filo izi: ruhsat kullanım şekli, yılda 35 bin km üstü, Toyota kayıtlarında km sürekliliği'
    - 'Sel izi: arka koltuk altı ve bagaj tabanında nem/pas (hibritte ağır risk)'
- op: set_extension
  path: knowledge.corolla_e210_hb_ts_hybrid
  value:
    kb_keys:
    - toyota/corolla-hb/e210/1.8-hybrid/2020-2022
    - toyota/corolla-ts/e210/1.8-hybrid/2019
    seller_questions:
    - Bakımlar Toyota'da mı yapıldı? Son bakım kaç km'de, kayıt ya da fatura var mı?
    - Son Hibrit Sistem Kontrolü ne zaman yapıldı, raporu var mı?
    - Hibrit batarya, invertör, su pompası ya da 12V akü hiç değişti mi?
    - '''Hibrit sistemi kontrol edin'' ya da fren/ABS uyarısı hiç yandı mı?'
    - Taksi, kiralık/filo ya da engelli (ÖTV muaf) alımı mı? İlk tescil ne zaman?
    - Geri çağırmalar yapıldı mı? Şasi numarasını paylaşır mısınız?
    - Satıştan önce Toyota'da periyodik bakım ve hibrit kontrol yaptırır mısınız? (Garanti ON ve batarya güvencesi araca bağlı, alıcıya geçer.)
    near_term_costs:
    - {item: 12V akü (5 yaş üstüyse), cost_tl: [5000, 9000], when: akü tarihi 5 yaş üstü}
    - {item: 'Ağır bakım (buji, sıvılar)', cost_tl: [9000, 30000], when: ~90 bin km}
    - {item: Motor + invertör antifrizi, cost_tl: [4000, 14000], when: ilk ~160 bin km / 10 yıl}
    - {item: Hibrit batarya, cost_tl: [35000, 170000], when: 'OBD farkı 0,5 V üstü ya da P0A80; yenilenmiş 35-70 bin, yeni 110-170 bin'}
```

### P-C03. chr_ax10_hybrid

```yaml
# P-C03
ops:
- op: patch_family
  family: chr_ax10_hybrid
  set:
    chronic_issues:
    - 'e-CVT ve 2ZR-FXE sağlam: debriyaj, tork konvertörü, triger kayışı ve DPF yok.'
    - 'Hibrit batarya yaşlanması (10 yaş / ~200 bin km sonrası): gösterge hızla dolup boşalır, P0A80/P0A7F; yenilenmiş 35-70 bin, Toyota yeni 110-170 bin TL (tahmin).'
    - '12V akü zayıflığı en sık arıza: READY olmaz, uyarı mesajları (5-9 bin TL).'
    - Batarya fanı/filtresi tozla tıkanır, batarya ısınır (1-3 bin TL).
    - Ön cam üst köşeden çatlama (kamera kalibrasyonu gerekir; 15-45 bin TL, tahmin).
    - Makyajlı 2020+ Passion/X-Pack LED far arızası (garanti dışı teklif ~73 bin TL).
    checklist:
    - Toyota Hibrit Sistem Kontrolü raporu (son 12 ay; 4 yıl/85 bin km sonrası ~3-5 bin TL) ve Toyota servis dökümü
    - 'OBD blok voltaj farkı: sakin sürüşte 0,1-0,2 V normal; yükte sürekli 0,3 V üstü zayıf blok; 0,5 V üstü ya da P0A80 = yakın batarya masrafı'
    - 'Kod geçmişi: P0A80, P0A7F, P0A93 (invertör soğutma), P0300-P0304'
    - Garanti ON (10 yıl ve 160 bin km altı) ve batarya güvencesi (10 yaşa kadar, km sınırsız; taksi ve yurt dışı ithal hariç)
    - 'Taksi/filo izi: ruhsat kullanım şekli, yılda 35 bin km üstü, Toyota kayıtlarında km sürekliliği'
    - Ön cam köşeleri ve tüm far fonksiyonları
    - 'Geri çağırmalar (şasi no): 2018 motor kablo demeti (yangın riski, 2016-18), 2017 yakıt deposu, 2020 sağ ön aks mili'
    - 'Fiyat: ilanlar kaskoya eşit; 1,30 M altı ilan = hasar, km ya da taksi şüphesi'
- op: set_extension
  path: knowledge.chr_ax10_hybrid
  value:
    kb_keys:
    - toyota/c-hr/ax10/1.8-hybrid/2016-2020
    seller_questions:
    - Bakımlar Toyota'da mı yapıldı? Son bakım kaç km'de, kayıt ya da fatura var mı?
    - Son Hibrit Sistem Kontrolü ne zaman yapıldı, raporu var mı?
    - Hibrit batarya, invertör, su pompası ya da 12V akü hiç değişti mi?
    - '''Hibrit sistemi kontrol edin'' ya da fren/ABS uyarısı hiç yandı mı?'
    - Taksi, kiralık/filo ya da engelli (ÖTV muaf) alımı mı? İlk tescil ne zaman?
    - Geri çağırmalar yapıldı mı? Şasi numarasını paylaşır mısınız?
    - Satıştan önce Toyota'da periyodik bakım ve hibrit kontrol yaptırır mısınız? (Garanti ON ve batarya güvencesi araca bağlı, alıcıya geçer.)
    near_term_costs:
    - {item: 12V akü (5 yaş üstüyse), cost_tl: [5000, 9000], when: akü tarihi 5 yaş üstü}
    - {item: 'Ağır bakım (buji, sıvılar)', cost_tl: [9000, 30000], when: ~90 bin km}
    - {item: Motor + invertör antifrizi, cost_tl: [4000, 14000], when: ilk ~160 bin km / 10 yıl}
    - {item: Hibrit batarya, cost_tl: [35000, 170000], when: 'OBD farkı 0,5 V üstü ya da P0A80; yenilenmiş 35-70 bin, yeni 110-170 bin'}
    - {item: Ön cam (kalibrasyonlu), cost_tl: [15000, 45000], when: köşede çatlak varsa}
```

### P-C04. auris_e180_hybrid

```yaml
# P-C04
ops:
- op: patch_family
  family: auris_e180_hybrid
  set:
    chronic_issues:
    - '3. nesil hibrit (Prius 3 ailesi): batarya yaşlanması; MY2017-18 araçlar 10 yaşına kadar Toyota batarya güvencesine girebilir.'
    - 'EGR valfi/soğutucusu tıkanması: soğukta titreme/tıkırtı, P0401; ilerlerse silindir kapak contası (az veri).'
    - İnvertör soğutma pompası (P0A93) ve IPM arızası (AB geri çağırmaları 2012-2020).
    - 12V akü, batarya fanı ve arka fren pası (diğer Toyota hibritler gibi).
    - Elektrikli su pompası sızıntısı (150 bin km üstü, düşük güven).
    checklist:
    - Toyota Hibrit Sistem Kontrolü raporu; OBD blok voltaj farkı (0,3 V üstü zayıf blok)
    - 'Soğuk çalıştırma: şiddetli tıkırtı/titreme yok; antifriz eksiltme geçmişi yok'
    - READY'de invertör antifriz deposunda akış var (pompa çalışıyor)
    - 2020 fail-safe yazılım kampanyası yapıldı mı (şasi no)
    - 'MY2013-2016 ''Auris Hybrid'' = yurt dışı ithal ya da yıl hatası: Toyota TR güvenceleri geçmez'
- op: set_extension
  path: knowledge.auris_e180_hybrid
  value:
    kb_keys:
    - toyota/auris/e180/1.8-hybrid/2017-2018
    seller_questions:
    - Bakımlar Toyota'da mı yapıldı? Son bakım kaç km'de, kayıt ya da fatura var mı?
    - Son Hibrit Sistem Kontrolü ne zaman yapıldı, raporu var mı?
    - Hibrit batarya, invertör, su pompası ya da 12V akü hiç değişti mi?
    - '''Hibrit sistemi kontrol edin'' ya da fren/ABS uyarısı hiç yandı mı?'
    - Taksi, kiralık/filo ya da engelli (ÖTV muaf) alımı mı? İlk tescil ne zaman?
    - Geri çağırmalar yapıldı mı? Şasi numarasını paylaşır mısınız?
    - Satıştan önce Toyota'da periyodik bakım ve hibrit kontrol yaptırır mısınız? (Garanti ON ve batarya güvencesi araca bağlı, alıcıya geçer.)
    near_term_costs:
    - {item: EGR temizliği, cost_tl: [6000, 12000], when: '~150 bin km, önleyici'}
    - {item: 12V akü, cost_tl: [5000, 9000], when: 5 yaş üstü}
    - {item: İnvertör su pompası, cost_tl: [8000, 25000], when: P0A93 ya da akış yoksa}
    - {item: Hibrit batarya, cost_tl: [35000, 170000], when: 'OBD farkı 0,5 V üstü ya da P0A80'}
```

### P-C05. prius_xw30_hybrid

```yaml
# P-C05
ops:
- op: patch_family
  family: prius_xw30_hybrid
  set:
    chronic_issues:
    - '11-15 yaşında; Toyota batarya güvencesi (10 yıl) bitti: batarya yenilenmiş 35-70 bin, yeni 110-170 bin TL (tahmin).'
    - 'EGR tıkanması ve conta arızası (Toyota bülteni T-SB-0027-16): soğukta titreme, antifriz eksiltme.'
    - İnvertör soğutma pompası ve IPM arızası (AB geri çağırmaları).
    - 'Elektronik fren pompası/aktüatörü: fren-ABS uyarısı, C1256 (çıkma 25-60 bin, yetkili 90-180 bin TL).'
    - 'Satışı zor: alıcı kitlesi dar.'
    checklist:
    - Hibrit Sistem Kontrolü raporu ve OBD blok voltaj farkı (zorunlu)
    - EGR temizliği faturası (~150 bin km) ve antifriz eksiltme geçmişi
    - Fren/ABS uyarısı yok; fren pompası sürekli çalışmıyor
    - 'Geri çağırmalar (şasi no): 2012 invertör pompası, 2013 fren güçlendirici pompası, 2014-2020 yazılımlar'
    - Taksi geçmişi yok (Prius sık taksi olur)
- op: set_extension
  path: knowledge.prius_xw30_hybrid
  value:
    kb_keys:
    - toyota/prius/xw30/1.8-hybrid/2011-2015
    seller_questions:
    - Bakımlar Toyota'da mı yapıldı? Son bakım kaç km'de, kayıt ya da fatura var mı?
    - Son Hibrit Sistem Kontrolü ne zaman yapıldı, raporu var mı?
    - Hibrit batarya, invertör, su pompası ya da 12V akü hiç değişti mi?
    - '''Hibrit sistemi kontrol edin'' ya da fren/ABS uyarısı hiç yandı mı?'
    - Taksi, kiralık/filo ya da engelli (ÖTV muaf) alımı mı? İlk tescil ne zaman?
    - Geri çağırmalar yapıldı mı? Şasi numarasını paylaşır mısınız?
    - Satıştan önce Toyota'da periyodik bakım ve hibrit kontrol yaptırır mısınız? (Garanti ON ve batarya güvencesi araca bağlı, alıcıya geçer.)
    near_term_costs:
    - {item: EGR temizliği, cost_tl: [6000, 12000], when: ~150 bin km}
    - {item: Fren pompası/aktüatörü, cost_tl: [25000, 180000], when: C1256 ya da uyarı varsa (çıkma/yetkili)}
    - {item: Hibrit batarya, cost_tl: [35000, 170000], when: 'güvence bitti; OBD farkı 0,5 V üstü'}
```

### P-C06. prius_xw50_hybrid

```yaml
# P-C06
ops:
- op: patch_family
  family: prius_xw50_hybrid
  set:
    chronic_issues:
    - '4. nesil sistem Corolla/C-HR ile aynı: e-CVT sağlam; 12V akü ve batarya fanı.'
    - 'Egzoz ısı eşanjörü antifriz kaçağı (Toyota bülteni T-SB-0135-19): antifriz azalır, P148F, kalorifer zayıf (15-50 bin TL, tahmin).'
    - Hibrit batarya 10 yaşına kadar Toyota güvencesine girebilir (yıllık kontrolle).
    - Satışı zor; fiyat avantajı yoksa Corolla Hybrid tercih.
    checklist:
    - Toyota Hibrit Sistem Kontrolü raporu (son 12 ay; 4 yıl/85 bin km sonrası ~3-5 bin TL) ve Toyota servis dökümü
    - 'OBD blok voltaj farkı: sakin sürüşte 0,1-0,2 V normal; yükte sürekli 0,3 V üstü zayıf blok; 0,5 V üstü ya da P0A80 = yakın batarya masrafı'
    - 'Kod geçmişi: P0A80, P0A7F, P0A93 (invertör soğutma), P0300-P0304'
    - Garanti ON (10 yıl ve 160 bin km altı) ve batarya güvencesi (10 yaşa kadar, km sınırsız; taksi ve yurt dışı ithal hariç)
    - Antifriz seviyesi ve P148F geçmişi
    - 'Geri çağırmalar (şasi no): 2016 el freni teli ve yolcu airbag''i, 2018 airbag sensörü ve kablo demeti'
- op: set_extension
  path: knowledge.prius_xw50_hybrid
  value:
    kb_keys:
    - toyota/prius/xw50/1.8-hybrid/2016-2018
    seller_questions:
    - Bakımlar Toyota'da mı yapıldı? Son bakım kaç km'de, kayıt ya da fatura var mı?
    - Son Hibrit Sistem Kontrolü ne zaman yapıldı, raporu var mı?
    - Hibrit batarya, invertör, su pompası ya da 12V akü hiç değişti mi?
    - '''Hibrit sistemi kontrol edin'' ya da fren/ABS uyarısı hiç yandı mı?'
    - Taksi, kiralık/filo ya da engelli (ÖTV muaf) alımı mı? İlk tescil ne zaman?
    - Geri çağırmalar yapıldı mı? Şasi numarasını paylaşır mısınız?
    - Satıştan önce Toyota'da periyodik bakım ve hibrit kontrol yaptırır mısınız? (Garanti ON ve batarya güvencesi araca bağlı, alıcıya geçer.)
    near_term_costs:
    - {item: Egzoz ısı eşanjörü, cost_tl: [15000, 50000], when: antifriz eksiliyorsa / P148F}
    - {item: 12V akü, cost_tl: [5000, 9000], when: 5 yaş üstü}
    - {item: Ağır bakım, cost_tl: [9000, 30000], when: ~90 bin km}
```

### P-C07. corolla_e210_sedan_16

```yaml
# P-C07
ops:
- op: patch_family
  family: corolla_e210_sedan_16
  set:
    chronic_issues:
    - 1.6 Valvematic + Multidrive S sağlam; Garanti ON (10 yıl ve 160 bin km altı) motor ve CVT'yi kapsar.
    - Yüksek km'de yağ eksiltme (200-300 ml/1000 km bildirilir).
    - Su pompası sızıntısı/uğultusu (özel 5-10 bin, yetkili 12-20 bin TL).
    - 'Zincir uzaması 120-150 bin km üstü: soğukta 2-3 sn''den uzun şakırtı, P0016 (12-50 bin TL).'
    - CVT yağı hiç değişmemişse titreme/ıslık (yağ 4-15 bin; ünite 60-150 bin TL, tahmin).
    - 'E210: 12V akü sık biter, multimedya donar.'
    checklist:
    - 'CVT testi: D/R''ye 0,5-1 sn''de yumuşak geçiş; 20-60 km/s titreme yok; ısınınca 40-80 km/s ıslık yok; tam gazda devir ~5.500-6.000'
    - CVT yağı faturası (80-100 bin km) ve Toyota servis dökümü
    - 'Soğuk çalıştırma: 1-2 sn VVT tıkırtısı normal, uzun şakırtı değil; OBD''de P0016/Valvematic/CVT kodu yok'
    - Bakım arası yağ ekleme; su pompası çevresinde pembe kurum
    - LPG izi (stepne yuvasında tank, yakıt kapağı/tampon altında dolum ağzı, konsol anahtarı, ruhsat) — LPG'li elenir
    - Fren pedalı braketi geri çağırması (Haziran 2019-Mart 2020 üretim; TR'de teyitsiz, şasi no ile sor)
- op: set_extension
  path: knowledge.corolla_e210_sedan_16
  value:
    kb_keys:
    - toyota/corolla/e210/1.6-mds/2019-2020
    seller_questions:
    - Araçta hiç LPG oldu mu (takıldı/söküldü)? Ruhsatta LPG kaydı var mı?
    - Taksi, kiralık ya da şirket/filo geçmişi var mı? Kaçıncı sahibisiniz?
    - Bakımlar Toyota'da mı? Son CVT yağı değişimi ne zaman, faturası var mı?
    - Kaput, tavan ve direkler orijinal mi? Ekspertiz raporu gönderir misiniz?
    - Tramer kaydı kaç TL ve hangi yıl?
    - İki bakım arası yağ ekliyor musunuz? Su pompası veya zincir değişti mi?
    - Fren pedalı geri çağırması yapıldı mı? Şasi numarasını paylaşır mısınız?
    near_term_costs:
    - {item: CVT yağı, cost_tl: [4000, 15000], when: 80-100 bin km ya da faturası yoksa}
    - {item: Su pompası, cost_tl: [5000, 20000], when: sızıntı/uğultu varsa}
    - {item: Zincir seti, cost_tl: [12000, 50000], when: soğukta uzun şakırtı varsa}
    - {item: Ağır bakım (buji vb.), cost_tl: [10000, 35000], when: 80-100 bin km}
```

### P-C08. corolla_e210_sedan_15

```yaml
# P-C08
ops:
- op: patch_family
  family: corolla_e210_sedan_15
  set:
    chronic_issues:
    - '3 silindir M15A: krank/biyel yatağı sarması kullanıcı raporu (tek kaynak, resmi bülten yok).'
    - 'EGR soğutucu delinmesi: antifriz eksilmesi, ilk çalıştırmada beyaz duman (Garanti ON kapsar).'
    - Rölantide hafif titreşim normal; belirgin sarsıntı değil.
    - 'Bütçeye giren araçlar çoğunlukla 170 bin km üstü: Garanti ON dışı.'
    checklist:
    - Sıcak motorda rölantide ve 2.000-3.000 d/d'de metalik vuruntu yok
    - Antifriz seviyesi; ilk çalıştırmada beyaz duman yok
    - Toyota servis kaydı ve kullanılan yağ tipi
    - Kalkış dişlisinden kayışa geçiş (~20-40 km/s) fark edilmemeli; EPB uyarısı yok
    - Servis kaydı yoksa ya da sıcak motor testi yapılamıyorsa 'Dikkat' uyarısı ekle
- op: set_extension
  path: knowledge.corolla_e210_sedan_15
  value:
    kb_keys:
    - toyota/corolla/e210/1.5-mds/2021-2022
    seller_questions:
    - Motordan hiç vuruntu geldi mi, motor işlemi/değişimi oldu mu?
    - Bakımlar Toyota'da mı, hangi yağ kullanıldı? Kayıt dökümü var mı?
    - Soğutma suyu ekliyor musunuz, egzozdan beyaz duman çıktı mı?
    - Garanti ON devam ediyor mu (km 160 binin altında mı)?
    - Kiralık/filo çıkışı mı? Kaçıncı sahibisiniz?
    - Kaput/tavan/direkler orijinal mi, tramer kaydı ne kadar?
    near_term_costs:
    - {item: CVT yağı, cost_tl: [4000, 15000], when: faturası yoksa}
    - {item: Ağır bakım, cost_tl: [10000, 35000], when: 80-100 bin km}
```

### P-C09. corolla_e170

```yaml
# P-C09
ops:
- op: patch_family
  family: corolla_e170
  set:
    chronic_issues:
    - 1.6 Valvematic + Multidrive S sağlam; Garanti ON (10 yıl ve 160 bin km altı) motor ve CVT'yi kapsar.
    - Yüksek km'de yağ eksiltme (200-300 ml/1000 km bildirilir).
    - Su pompası sızıntısı/uğultusu (özel 5-10 bin, yetkili 12-20 bin TL).
    - 'Zincir uzaması 120-150 bin km üstü: soğukta 2-3 sn''den uzun şakırtı, P0016 (12-50 bin TL).'
    - CVT yağı hiç değişmemişse titreme/ıslık (yağ 4-15 bin; ünite 60-150 bin TL, tahmin).
    - 2016 ve öncesi tescil Garanti ON dışında; filo/kiralık payı yüksek.
    checklist:
    - 'CVT testi: D/R''ye 0,5-1 sn''de yumuşak geçiş; 20-60 km/s titreme yok; ısınınca 40-80 km/s ıslık yok; tam gazda devir ~5.500-6.000'
    - CVT yağı faturası (80-100 bin km) ve Toyota servis dökümü
    - 'Soğuk çalıştırma: 1-2 sn VVT tıkırtısı normal, uzun şakırtı değil; OBD''de P0016/Valvematic/CVT kodu yok'
    - Bakım arası yağ ekleme; su pompası çevresinde pembe kurum
    - LPG izi (stepne yuvasında tank, yakıt kapağı/tampon altında dolum ağzı, konsol anahtarı, ruhsat) — LPG'li elenir
    - Versiyonda 'Multidrive S' olmalı; M/M, MMT, MultiMode = robotize (elenir)
    - '2019 tescilli Touch/Active/Advance/Premium = E170 (MY2018): yıl teyit'
- op: set_extension
  path: knowledge.corolla_e170
  value:
    kb_keys:
    - toyota/corolla/e170/1.6-mds/2013-2018
    - toyota/corolla/e170/1.4-d4d-mm/2013-2018
    seller_questions:
    - Araçta hiç LPG oldu mu (takıldı/söküldü)? Ruhsatta LPG kaydı var mı?
    - Taksi, kiralık ya da şirket/filo geçmişi var mı? Kaçıncı sahibisiniz?
    - Bakımlar Toyota'da mı? Son CVT yağı değişimi ne zaman, faturası var mı?
    - Kaput, tavan ve direkler orijinal mi? Ekspertiz raporu gönderir misiniz?
    - Tramer kaydı kaç TL ve hangi yıl?
    - İki bakım arası yağ ekliyor musunuz? Su pompası veya zincir değişti mi?
    - Vites Multidrive S mi (dizel M/M değil)? Paket adı nedir?
    near_term_costs:
    - {item: CVT yağı, cost_tl: [4000, 15000], when: 80-100 bin km ya da faturası yoksa}
    - {item: Su pompası, cost_tl: [5000, 20000], when: sızıntı/uğultu varsa}
    - {item: Zincir seti, cost_tl: [12000, 50000], when: soğukta uzun şakırtı varsa}
    - {item: Ağır bakım (buji vb.), cost_tl: [10000, 35000], when: 80-100 bin km}
```

### P-C10. auris_e180_16

```yaml
# P-C10
ops:
- op: patch_family
  family: auris_e180_16
  set:
    chronic_issues:
    - 1.6 Valvematic + Multidrive S sağlam; Garanti ON (10 yıl ve 160 bin km altı) motor ve CVT'yi kapsar.
    - Yüksek km'de yağ eksiltme (200-300 ml/1000 km bildirilir).
    - Su pompası sızıntısı/uğultusu (özel 5-10 bin, yetkili 12-20 bin TL).
    - 'Zincir uzaması 120-150 bin km üstü: soğukta 2-3 sn''den uzun şakırtı, P0016 (12-50 bin TL).'
    - CVT yağı hiç değişmemişse titreme/ıslık (yağ 4-15 bin; ünite 60-150 bin TL, tahmin).
    - Auris 2012-14 üretimde flaşör düğmesi aküyü boşaltabiliyor (yazılımla çözülür).
    checklist:
    - 'CVT testi: D/R''ye 0,5-1 sn''de yumuşak geçiş; 20-60 km/s titreme yok; ısınınca 40-80 km/s ıslık yok; tam gazda devir ~5.500-6.000'
    - CVT yağı faturası (80-100 bin km) ve Toyota servis dökümü
    - 'Soğuk çalıştırma: 1-2 sn VVT tıkırtısı normal, uzun şakırtı değil; OBD''de P0016/Valvematic/CVT kodu yok'
    - Bakım arası yağ ekleme; su pompası çevresinde pembe kurum
    - LPG izi (stepne yuvasında tank, yakıt kapağı/tampon altında dolum ağzı, konsol anahtarı, ruhsat) — LPG'li elenir
    - Versiyonda 'Multidrive S' olmalı; 1.4 D-4D 'Otomatik' = M/M robotize (elenir)
- op: set_extension
  path: knowledge.auris_e180_16
  value:
    kb_keys:
    - toyota/auris/e180/1.6-mds/2013-2018
    - toyota/auris/e150-e180/1.4-d4d-mm/2010-2015
    seller_questions:
    - Araçta hiç LPG oldu mu (takıldı/söküldü)? Ruhsatta LPG kaydı var mı?
    - Taksi, kiralık ya da şirket/filo geçmişi var mı? Kaçıncı sahibisiniz?
    - Bakımlar Toyota'da mı? Son CVT yağı değişimi ne zaman, faturası var mı?
    - Kaput, tavan ve direkler orijinal mi? Ekspertiz raporu gönderir misiniz?
    - Tramer kaydı kaç TL ve hangi yıl?
    - Vites Multidrive S mi (dizel M/M değil)?
    - Akü boşaltma sorunu oldu mu, yazılım güncellendi mi?
    near_term_costs:
    - {item: CVT yağı, cost_tl: [4000, 15000], when: 80-100 bin km ya da faturası yoksa}
    - {item: Su pompası, cost_tl: [5000, 20000], when: sızıntı/uğultu varsa}
    - {item: Zincir seti, cost_tl: [12000, 50000], when: soğukta uzun şakırtı varsa}
    - {item: Ağır bakım (buji vb.), cost_tl: [10000, 35000], when: 80-100 bin km}
```

### P-C11. yaris_xp130

```yaml
# P-C11
ops:
- op: patch_family
  family: yaris_xp130
  set:
    chronic_issues:
    - Ateşleme bobini ve su pompası kısa ömür (tekleme, antifriz izi).
    - 'CVT yağı çoğu zaman değişmemiş: titreme/vınlama (yağ 4-15 bin TL).'
    - 'Hibrit: batarya 6-14 yaşında; 2017+ ve yıllık kontrol raporlu araç seç (güvence 10. yaşa kadar).'
    - Bagaj plaka çıtası altında pas.
    - 'Geri çağırmalar: sürücü hava yastığı şişiricisi (08/2011-09/2016 üretim), fren hortumu/kaliper (2013-15), hibrit DC dönüştürücü (02/2018-04/2019).'
    checklist:
    - 1.33 'Sol/Terra' M/M ve 1.4 D-4D otomatik = robotize (elenir); XP130 benzinli otomatik = Multidrive S
    - CVT testi ve yağ faturası
    - 'Hibrit: Hibrit Sistem Kontrolü raporu, OBD blok farkı, şehirde 4,5-5,5 L/100 km'
    - Bagaj altı ve plaka çıtasında pas
    - Geri çağırmalar şasi no ile (Toyota sorgu sayfası)
- op: set_extension
  path: knowledge.yaris_xp130
  value:
    kb_keys:
    - toyota/yaris/xp130/1.33-mds/2012-2017
    - toyota/yaris/xp130/1.5-mds/2017-2020
    - toyota/yaris/xp130/1.5-hybrid/2012-2020
    - toyota/yaris/xp90-xp130/mm-1.33-1.4d4d/2006-2014
    seller_questions:
    - 1.33 mü 1.5 mi, vites Multidrive S mi?
    - LPG hiç oldu mu? Taksi/kiralık geçmişi var mı?
    - Bakımlar nerede, CVT yağı değişti mi (fatura)?
    - Kaput/tavan/direkler orijinal mi, tramer kaydı ne kadar?
    - Arka tarafta pas/boya işlemi var mı?
    - Yıllık Hibrit Sistem Kontrolü yapıldı mı, son rapor ne zaman? Batarya güvencesi sürüyor mu?
    - Hibrit batarya veya inverter hiç değişti/onarıldı mı?
    near_term_costs:
    - {item: CVT yağı, cost_tl: [4000, 15000], when: faturası yoksa}
    - {item: Bobin / su pompası, cost_tl: [5000, 20000], when: tekleme ya da sızıntı varsa}
    - {item: Yaris hibrit batarya, cost_tl: [25000, 160000], when: güvence yoksa; yenilenmiş 25-60 bin}
```

### P-C12. megane4_13tce

```yaml
# P-C12
ops:
- op: patch_family
  family: megane4_13tce
  set:
    chronic_issues:
    - 1.3 TCe termostat gövdesi antifriz kaçağı (2018-20, 60-100 bin km; 8-30 bin TL, düşük güven).
    - 1.3 TCe yağa yakıt karışması (yazılım, 2018-19) ve faz ayarlayıcı/OCV arızası (15-50 bin TL).
    - 'Islak EDC7: soğukta 1. viteste silkeleme ve sert geçiş çoğu zaman adaptasyon/yazılımla düzelir (2-8 bin TL); kavrama paketi 80-250 bin TL (düşük güven).'
    - EDC7 beyni/mekatronik seyrek ama pahalı (onarım 40-90 bin, yeni 150-250 bin TL; düşük güven).
    - 'Megane 4: multimedya donması, ABS/ESP/e-el freni uyarıları, stepne yuvasına su.'
    checklist:
    - 'CLIP/teşhis: EDC arıza hafızası, adaptasyon değerleri, aşırı ısınma kaydı'
    - 'Soğukta 10-15 dk dur-kalk: sürünme pürüzsüz, 1-2-3 vuruntusuz; sıcakta hafif gazla 3-4''te uğultu yok; geri vites 1 sn içinde'
    - Antifriz tam, termostat gövdesi kuru; yağ seviyesi max üstünde değil
    - EDC7 yağ değişimi (~60 bin km) ve yazılım güncellemeleri servis dökümünde
    - 'Geri çağırma: gdfsorgurenault.mais.com.tr (şasi no)'
    - 'Ruhsatta 103 kW (1.3 TCe 140); filo izi: Joy, beyaz/gri, yılda 30 bin km üstü'
- op: set_extension
  path: knowledge.megane4_13tce
  value:
    kb_keys:
    - renault/megane/iv/1.3-tce-140-edc7/2019-2026
    seller_questions:
    - Bakımlar yetkili serviste mi? Şasi ile servis dökümünü paylaşır mısınız?
    - Filo/kiralık çıkışlı mı, kaçıncı sahibisiniz?
    - EDC yağı değişti mi, kaçıncı km'de? 'Şanzımanı kontrol ettirin' uyarısı hiç yandı mı?
    - Antifriz ya da yağ eksiltiyor mu? Termostat gövdesi değişti mi? Motor yazılımları yapıldı mı?
    - LPG hiç takıldı mı ya da söküldü mü?
    - Kaput ve tavan orijinal mi? Tramer tutarı ve parça listesi nedir?
    - Geri çağırma/kampanyalar yapıldı mı?
    near_term_costs:
    - {item: EDC7 yağ + filtre, cost_tl: [6000, 18000], when: ~60 bin km ya da faturası yoksa}
    - {item: Termostat gövdesi (1.3 TCe), cost_tl: [8000, 30000], when: antifriz eksiliyorsa}
    - {item: Periyodik bakım, cost_tl: [6000, 16000], when: yılda bir / 10-15 bin km}
```

### P-C13. megane4_15bluedci

```yaml
# P-C13
ops:
- op: patch_family
  family: megane4_15bluedci
  set:
    chronic_issues:
    - Islak 7 ileri EDC (broşür teyitli, 260 Nm); EDC7 notları 1.3 TCe ile aynı.
    - K9K triger seti 100-120 bin km ya da 5-6 yıl; fatura yoksa hemen (12-35 bin TL).
    - DPF/EGR tıkanması şehir içinde (DPF temizlik 6-12 bin; değişim 25-110 bin TL).
    - 'AdBlue/SCR: pompa 25-35 bin, depo modülü 60-110 bin, NOx sensörü 8-25 bin TL.'
    - Enjektör/pompa talaşı 60 bin km üstü (4 enjektör yenileme 20-36 bin TL).
    checklist:
    - Ruhsatta 85 kW (Blue dCi 115); 81 kW = kuru EDC'li dCi 110
    - Triger + devirdaim faturası
    - 'Teşhis: DPF kurum yükü, enjektör düzeltme değerleri, AdBlue/NOx kodları; ''X km sonra çalışmaz'' uyarısı yok'
    - EDC adaptasyon ve arıza hafızası; soğuk/sıcak vites testi
    - 'Geri çağırma: gdfsorgurenault.mais.com.tr (şasi no)'
- op: set_extension
  path: knowledge.megane4_15bluedci
  value:
    kb_keys:
    - renault/megane/iv/1.5-blue-dci-115-edc7/2019-2026
    seller_questions:
    - Bakımlar yetkili serviste mi? Şasi ile servis dökümünü paylaşır mısınız?
    - Filo/kiralık çıkışlı mı, kaçıncı sahibisiniz?
    - EDC yağı değişti mi, kaçıncı km'de? 'Şanzımanı kontrol ettirin' uyarısı hiç yandı mı?
    - Triger seti kaçta değişti (fatura)? DPF ya da EGR arızası oldu mu?
    - AdBlue arızası/uyarısı oldu mu?
    - LPG hiç takıldı mı ya da söküldü mü?
    - Kaput ve tavan orijinal mi? Tramer tutarı ve parça listesi nedir?
    near_term_costs:
    - {item: Triger + devirdaim (K9K), cost_tl: [12000, 35000], when: 100-120 bin km / 5-6 yıl; faturası yoksa}
    - {item: DPF temizliği, cost_tl: [6000, 12000], when: kurum yükü yüksekse}
    - {item: EDC7 yağ + filtre, cost_tl: [6000, 18000], when: ~60 bin km}
    - {item: AdBlue pompası, cost_tl: [25000, 35000], when: AdBlue uyarısı varsa}
```

### P-C14. megane4_15dci_110

```yaml
# P-C14
ops:
- op: patch_family
  family: megane4_15dci_110
  set:
    chronic_issues:
    - 'Kuru 6 ileri EDC (DC4, Getrag 6DCT250; Clio 4/Fluence ile aynı aile): kavrama aşınması 100-200 bin km (90-190 bin TL; volan +40-80 bin, düşük güven).'
    - 'DC4 beyin/aktüatör: ''Şanzımanı kontrol ettirin'', boşa düşme (onarım 15-40 bin, yeni 60-120 bin TL; düşük güven).'
    - 'K9K: triger 100-120 bin km ya da 5-6 yıl (12-35 bin TL); DPF/EGR şehir içinde; enjektör/pompa talaşı.'
    - Bantta çoğu 150-270 bin km; 2016 HB 'Touch Plus' ya da 'E5' = Megane 3 (Asla).
    checklist:
    - Teşhis cihazıyla kavrama aşınma + temas noktası çıktısı (zorunlu)
    - Trafikten sonra yanık koku yok; yokuşta ve dur-kalkta titreme yok; kavrama/volan değiştiyse km ve fatura
    - Triger + devirdaim faturası; teşhiste DPF kurum yükü ve enjektör düzeltme değerleri
    - Kavrama çıktısı yoksa ALINIR verme (kuru kavramalı P1; kural/uzman.md kapısı önerisi)
    - Ruhsatta 81 kW; 2020 '1.5 dCi EDC' = Blue dCi
- op: set_extension
  path: knowledge.megane4_15dci_110
  value:
    kb_keys:
    - renault/megane/iv/1.5-dci-110-edc6/2016-2019
    seller_questions:
    - Bakımlar yetkili serviste mi? Şasi ile servis dökümünü paylaşır mısınız?
    - Filo/kiralık çıkışlı mı, kaçıncı sahibisiniz?
    - Kavrama (ve volan) değişti mi, kaçıncı km'de, fatura var mı? Ekspertizde kavrama aşınma çıktısı alabilir miyiz?
    - Triger seti kaçta değişti (fatura)? DPF ya da EGR arızası oldu mu?
    - LPG hiç takıldı mı ya da söküldü mü?
    - Kaput ve tavan orijinal mi? Tramer tutarı ve parça listesi nedir?
    - Geri çağırma/kampanyalar yapıldı mı?
    near_term_costs:
    - {item: Kuru kavrama (DC4), cost_tl: [90000, 190000], when: aşınma çıktısı sınırdaysa ya da titreme varsa; volan +40-80 bin}
    - {item: Triger + devirdaim + V kayışı (K9K), cost_tl: [12000, 35000], when: 100-120 bin km / 5-6 yıl; faturası yoksa hemen}
    - {item: DPF temizliği, cost_tl: [6000, 12000], when: 'şehir içi kullanım, kurum yükü yüksekse'}
```

### P-C15. megane4_12tce

```yaml
# P-C15
ops:
- op: patch_family
  family: megane4_12tce
  set:
    chronic_issues:
    - '1.2 TCe (H5Ft) yağ yakma: motor üretimi 10/2012-07/2016 riskli (segman; motor işi 80-250 bin TL, düşük güven).'
    - EDC 7 ileri ıslak (orta güven); EDC7 notları 1.3 TCe ile aynı.
    - Zor satılır.
    checklist:
    - Motor üretim tarihi (etiket/servis kaydı) 07/2016 sonrası mı
    - Belgeli yağ tüketim testi; soğukta mavi duman yok; kompresyon testi
    - Segman/motor değişim geçmişi
    - EDC arıza hafızası ve vites testi
    - Ruhsatta 96 kW (1.2 TCe 130)
- op: set_extension
  path: knowledge.megane4_12tce
  value:
    kb_keys:
    - renault/megane/iv/1.2-tce-130-edc7/2016-2019
    seller_questions:
    - Bakımlar yetkili serviste mi? Şasi ile servis dökümünü paylaşır mısınız?
    - Filo/kiralık çıkışlı mı, kaçıncı sahibisiniz?
    - Yağ eksiltiyor mu (1.000 km'de ne kadar)? Motor/segman değişimi yapıldı mı? Motor üretim tarihi?
    - EDC yağı değişti mi, kaçıncı km'de? 'Şanzımanı kontrol ettirin' uyarısı hiç yandı mı?
    - LPG hiç takıldı mı ya da söküldü mü?
    - Kaput ve tavan orijinal mi? Tramer tutarı ve parça listesi nedir?
    - Geri çağırma/kampanyalar yapıldı mı?
    near_term_costs:
    - {item: Motor (segman) işi, cost_tl: [80000, 250000], when: yağ tüketimi yüksekse (risk)}
    - {item: EDC yağ + filtre, cost_tl: [6000, 18000], when: ~60 bin km}
```

### P-C16. clio5_13tce

```yaml
# P-C16
ops:
- op: patch_family
  family: clio5_13tce
  set:
    chronic_issues:
    - 1.3 TCe termostat gövdesi antifriz kaçağı (2018-20, 60-100 bin km; 8-30 bin TL, düşük güven).
    - 1.3 TCe yağa yakıt karışması (yazılım, 2018-19) ve faz ayarlayıcı/OCV arızası (15-50 bin TL).
    - 'Islak EDC7: soğukta 1. viteste silkeleme ve sert geçiş çoğu zaman adaptasyon/yazılımla düzelir (2-8 bin TL); kavrama paketi 80-250 bin TL (düşük güven).'
    - EDC7 beyni/mekatronik seyrek ama pahalı (onarım 40-90 bin, yeni 150-250 bin TL; düşük güven).
    - 'Clio 5: 2020-21 park halinde akü boşalması; SOS/Easy Link yazılımı.'
- op: set_extension
  path: knowledge.clio5_13tce
  value:
    kb_keys:
    - renault/clio/v/1.3-tce-130-edc7/2019-2020
    seller_questions:
    - Bakımlar yetkili serviste mi? Şasi ile servis dökümünü paylaşır mısınız?
    - Filo/kiralık çıkışlı mı, kaçıncı sahibisiniz?
    - EDC yağı değişti mi, kaçıncı km'de? 'Şanzımanı kontrol ettirin' uyarısı hiç yandı mı?
    - Antifriz ya da yağ eksiltiyor mu? Termostat gövdesi değişti mi? Motor yazılımları yapıldı mı?
    - LPG hiç takıldı mı ya da söküldü mü?
    - Kaput ve tavan orijinal mi? Tramer tutarı ve parça listesi nedir?
    - Geri çağırma/kampanyalar yapıldı mı?
    near_term_costs:
    - {item: EDC7 yağ + filtre, cost_tl: [6000, 18000], when: ~60 bin km ya da faturası yoksa}
    - {item: Termostat gövdesi (1.3 TCe), cost_tl: [8000, 30000], when: antifriz eksiliyorsa}
    - {item: Periyodik bakım, cost_tl: [6000, 16000], when: yılda bir / 10-15 bin km}
```

### P-C17. clio5_10tce_xtronic

```yaml
# P-C17
ops:
- op: patch_family
  family: clio5_10tce_xtronic
  set:
    chronic_issues:
    - 'Jatco JF015E X-Tronic: 20-40 km/s titreme, 60-90 km/s uğultu, D/R gecikmesi; tipik ömür ~160 bin km; revizyon 60-130 bin TL (düşük güven).'
    - CVT yağı (Nissan NS-3, 4,5-7,2 L) 40-60 bin km'de bir (7-20 bin TL); çoğu araçta hiç değişmemiş.
    - '1.0 TCe (H4D) zincir uzaması: soğukta ilk saniyelerde şakırtı (18-50 bin TL).'
    - '1.0 TCe enjeksiyon uyarısı + güç kaybı (2019-23): yazılım ya da turbo hortumu (2-8 bin TL).'
    - 'Clio 5: 2020-21 park halinde akü boşalması; SOS/Easy Link yazılımı; klima kompresörü.'
    checklist:
    - 20-40 km/s hafif gazda titreme yok, 60-90 km/s uğultu yok, D/R anında, rampada kayma yok ('lastik bant' hissi normal)
    - CVT yağı faturası (40-60 bin km)
    - Soğukta zincir sesi yok; rölantide hafif titreşim normal, artan titreşim takoz/bobin
    - 'Ruhsatta kW: 67 (90 hp) / 74 (100 hp)'
    - Fabrika LPG ('ECO 100' Clio/Taliant, 'Eco-G' Sandero) ve sonradan LPG izi yok — LPG'li elenir
    - Filo izi (Otokoç/Renew'de çok sayıda Joy/Touch)
- op: set_extension
  path: knowledge.clio5_10tce_xtronic
  value:
    kb_keys:
    - renault/clio/v/1.0-tce-x-tronic/2020-2026
    seller_questions:
    - Bakımlar yetkili serviste mi? Şasi ile servis dökümünü paylaşır mısınız?
    - Filo/kiralık çıkışlı mı, kaçıncı sahibisiniz?
    - CVT yağı değişti mi? Kalkışta titreme ya da uğultu var mı?
    - Akü/start-stop ya da klima şikayeti oldu mu?
    - LPG hiç takıldı mı ya da söküldü mü?
    - Kaput ve tavan orijinal mi? Tramer tutarı ve parça listesi nedir?
    - Geri çağırma/kampanyalar yapıldı mı?
    near_term_costs:
    - {item: CVT yağı (NS-3), cost_tl: [7000, 20000], when: 40-60 bin km ya da faturası yoksa}
    - {item: 1.0 TCe zincir seti, cost_tl: [18000, 50000], when: soğukta şakırtı varsa}
    - {item: CVT revizyonu, cost_tl: [60000, 130000], when: 'titreme/uğultu varsa (risk, düşük güven)'}
```

### P-C18. taliant_10tce_xtronic

```yaml
# P-C18
ops:
- op: patch_family
  family: taliant_10tce_xtronic
  set:
    chronic_issues:
    - 'Jatco JF015E X-Tronic: 20-40 km/s titreme, 60-90 km/s uğultu, D/R gecikmesi; tipik ömür ~160 bin km; revizyon 60-130 bin TL (düşük güven).'
    - CVT yağı (Nissan NS-3, 4,5-7,2 L) 40-60 bin km'de bir (7-20 bin TL); çoğu araçta hiç değişmemiş.
    - '1.0 TCe (H4D) zincir uzaması: soğukta ilk saniyelerde şakırtı (18-50 bin TL).'
    - '1.0 TCe enjeksiyon uyarısı + güç kaybı (2019-23): yazılım ya da turbo hortumu (2-8 bin TL).'
    - 'Taliant/Sandero: ince boya, taş izinde pas; akü/şarj ve cam motoru arızaları.'
    checklist:
    - 20-40 km/s hafif gazda titreme yok, 60-90 km/s uğultu yok, D/R anında, rampada kayma yok ('lastik bant' hissi normal)
    - CVT yağı faturası (40-60 bin km)
    - Soğukta zincir sesi yok; rölantide hafif titreşim normal, artan titreşim takoz/bobin
    - 'Ruhsatta kW: 67 (90 hp) / 74 (100 hp)'
    - Fabrika LPG ('ECO 100' Clio/Taliant, 'Eco-G' Sandero) ve sonradan LPG izi yok — LPG'li elenir
    - Boya kalitesi ve taş izi pası; kalan garanti
- op: set_extension
  path: knowledge.taliant_10tce_xtronic
  value:
    kb_keys:
    - renault/taliant/i/1.0-tce-90-x-tronic/2021-2024
    seller_questions:
    - Bakımlar yetkili serviste mi? Şasi ile servis dökümünü paylaşır mısınız?
    - Filo/kiralık çıkışlı mı, kaçıncı sahibisiniz?
    - CVT yağı değişti mi? Kalkışta titreme ya da uğultu var mı?
    - Akü/şarj ya da SOS uyarısı sorunu oldu mu?
    - LPG hiç takıldı mı ya da söküldü mü?
    - Kaput ve tavan orijinal mi? Tramer tutarı ve parça listesi nedir?
    - Geri çağırma/kampanyalar yapıldı mı?
    near_term_costs:
    - {item: CVT yağı (NS-3), cost_tl: [7000, 20000], when: 40-60 bin km ya da faturası yoksa}
    - {item: 1.0 TCe zincir seti, cost_tl: [18000, 50000], when: soğukta şakırtı varsa}
    - {item: CVT revizyonu, cost_tl: [60000, 130000], when: 'titreme/uğultu varsa (risk, düşük güven)'}
```

### P-C19. sandero3_10tce_cvt

```yaml
# P-C19
ops:
- op: patch_family
  family: sandero3_10tce_cvt
  set:
    chronic_issues:
    - 'Jatco JF015E X-Tronic: 20-40 km/s titreme, 60-90 km/s uğultu, D/R gecikmesi; tipik ömür ~160 bin km; revizyon 60-130 bin TL (düşük güven).'
    - CVT yağı (Nissan NS-3, 4,5-7,2 L) 40-60 bin km'de bir (7-20 bin TL); çoğu araçta hiç değişmemiş.
    - '1.0 TCe (H4D) zincir uzaması: soğukta ilk saniyelerde şakırtı (18-50 bin TL).'
    - '1.0 TCe enjeksiyon uyarısı + güç kaybı (2019-23): yazılım ya da turbo hortumu (2-8 bin TL).'
    - 'Taliant/Sandero: ince boya, taş izinde pas; akü/şarj ve cam motoru arızaları.'
    checklist:
    - 20-40 km/s hafif gazda titreme yok, 60-90 km/s uğultu yok, D/R anında, rampada kayma yok ('lastik bant' hissi normal)
    - CVT yağı faturası (40-60 bin km)
    - Soğukta zincir sesi yok; rölantide hafif titreşim normal, artan titreşim takoz/bobin
    - 'Ruhsatta kW: 67 (90 hp) / 74 (100 hp)'
    - Fabrika LPG ('ECO 100' Clio/Taliant, 'Eco-G' Sandero) ve sonradan LPG izi yok — LPG'li elenir
    - 'Easy-R (robotize) ile karıştırma: Sandero 3 otomatik = X-Tronic (MY2020+); 0.9 TCe/1.5 dCi otomatik = Easy-R'
- op: set_extension
  path: knowledge.sandero3_10tce_cvt
  value:
    kb_keys:
    - dacia/sandero/iii/1.0-tce-90-x-tronic/2020-2025
    seller_questions:
    - Bakımlar yetkili serviste mi? Şasi ile servis dökümünü paylaşır mısınız?
    - Filo/kiralık çıkışlı mı, kaçıncı sahibisiniz?
    - CVT yağı değişti mi? Kalkışta titreme ya da uğultu var mı?
    - Akü/şarj sorunu oldu mu?
    - LPG hiç takıldı mı ya da söküldü mü?
    - Kaput ve tavan orijinal mi? Tramer tutarı ve parça listesi nedir?
    - Geri çağırma/kampanyalar yapıldı mı?
    near_term_costs:
    - {item: CVT yağı (NS-3), cost_tl: [7000, 20000], when: 40-60 bin km ya da faturası yoksa}
    - {item: 1.0 TCe zincir seti, cost_tl: [18000, 50000], when: soğukta şakırtı varsa}
    - {item: CVT revizyonu, cost_tl: [60000, 130000], when: 'titreme/uğultu varsa (risk, düşük güven)'}
```

### P-C20. captur_mk2_13tce

```yaml
# P-C20
ops:
- op: patch_family
  family: captur_mk2_13tce
  set:
    chronic_issues:
    - 1.3 TCe termostat gövdesi antifriz kaçağı (2018-20, 60-100 bin km; 8-30 bin TL, düşük güven).
    - 1.3 TCe yağa yakıt karışması (yazılım, 2018-19) ve faz ayarlayıcı/OCV arızası (15-50 bin TL).
    - 'Islak EDC7: soğukta 1. viteste silkeleme ve sert geçiş çoğu zaman adaptasyon/yazılımla düzelir (2-8 bin TL); kavrama paketi 80-250 bin TL (düşük güven).'
    - EDC7 beyni/mekatronik seyrek ama pahalı (onarım 40-90 bin, yeni 150-250 bin TL; düşük güven).
    - İlk dönem EDC7 yazılımında tereddüt (güncellemeyle düzelir).
    checklist:
    - 'CLIP/teşhis: EDC arıza hafızası, adaptasyon değerleri, aşırı ısınma kaydı'
    - 'Soğukta 10-15 dk dur-kalk: sürünme pürüzsüz, 1-2-3 vuruntusuz; sıcakta hafif gazla 3-4''te uğultu yok; geri vites 1 sn içinde'
    - Antifriz tam, termostat gövdesi kuru; yağ seviyesi max üstünde değil
    - EDC7 yağ değişimi (~60 bin km) ve yazılım güncellemeleri servis dökümünde
    - 'Geri çağırma: gdfsorgurenault.mais.com.tr (şasi no)'
    - 'Ruhsatta kW: 96 (130) / 103 (140) / 114 (155)'
- op: set_extension
  path: knowledge.captur_mk2_13tce
  value:
    kb_keys:
    - renault/captur/ii/1.3-tce-edc7/2020-2022
    seller_questions:
    - Bakımlar yetkili serviste mi? Şasi ile servis dökümünü paylaşır mısınız?
    - Filo/kiralık çıkışlı mı, kaçıncı sahibisiniz?
    - EDC yağı değişti mi, kaçıncı km'de? 'Şanzımanı kontrol ettirin' uyarısı hiç yandı mı?
    - Antifriz ya da yağ eksiltiyor mu? Termostat gövdesi değişti mi? Motor yazılımları yapıldı mı?
    - LPG hiç takıldı mı ya da söküldü mü?
    - Kaput ve tavan orijinal mi? Tramer tutarı ve parça listesi nedir?
    - Geri çağırma/kampanyalar yapıldı mı?
    near_term_costs:
    - {item: EDC7 yağ + filtre, cost_tl: [6000, 18000], when: ~60 bin km ya da faturası yoksa}
    - {item: Termostat gövdesi (1.3 TCe), cost_tl: [8000, 30000], when: antifriz eksiliyorsa}
    - {item: Periyodik bakım, cost_tl: [6000, 16000], when: yılda bir / 10-15 bin km}
```

### P-C21. captur_mk1_15dci_edc

```yaml
# P-C21
ops:
- op: patch_family
  family: captur_mk1_15dci_edc
  set:
    chronic_issues:
    - 'Kuru 6 ileri EDC (DC4, Getrag 6DCT250; Clio 4/Fluence ile aynı aile): kavrama aşınması 100-200 bin km (90-190 bin TL; volan +40-80 bin, düşük güven).'
    - 'DC4 beyin/aktüatör: ''Şanzımanı kontrol ettirin'', boşa düşme (onarım 15-40 bin, yeni 60-120 bin TL; düşük güven).'
    - 'K9K: triger 100-120 bin km ya da 5-6 yıl (12-35 bin TL); DPF/EGR şehir içinde; enjektör/pompa talaşı.'
    - 1.2 TCe EDC'li Captur 1 (H5Ft + kuru EDC) X.
    checklist:
    - Teşhis cihazıyla kavrama aşınma + temas noktası çıktısı (zorunlu)
    - Trafikten sonra yanık koku yok; yokuşta ve dur-kalkta titreme yok; kavrama/volan değiştiyse km ve fatura
    - Triger + devirdaim faturası; teşhiste DPF kurum yükü ve enjektör düzeltme değerleri
    - 'Ruhsatta kW: 66 (dCi 90) / 81 (dCi 110)'
- op: set_extension
  path: knowledge.captur_mk1_15dci_edc
  value:
    kb_keys:
    - renault-dacia/captur-i-kadjar-duster/kuru-edc6/2013-2022
    seller_questions:
    - Bakımlar yetkili serviste mi? Şasi ile servis dökümünü paylaşır mısınız?
    - Filo/kiralık çıkışlı mı, kaçıncı sahibisiniz?
    - Kavrama (ve volan) değişti mi, kaçıncı km'de, fatura var mı? Ekspertizde kavrama aşınma çıktısı alabilir miyiz?
    - Triger seti kaçta değişti (fatura)? DPF ya da EGR arızası oldu mu?
    - LPG hiç takıldı mı ya da söküldü mü?
    - Kaput ve tavan orijinal mi? Tramer tutarı ve parça listesi nedir?
    - Geri çağırma/kampanyalar yapıldı mı?
    near_term_costs:
    - {item: Kuru kavrama (DC4), cost_tl: [90000, 190000], when: aşınma çıktısı sınırdaysa ya da titreme varsa; volan +40-80 bin}
    - {item: Triger + devirdaim + V kayışı (K9K), cost_tl: [12000, 35000], when: 100-120 bin km / 5-6 yıl; faturası yoksa hemen}
    - {item: DPF temizliği, cost_tl: [6000, 12000], when: 'şehir içi kullanım, kurum yükü yüksekse'}
```

### P-C22. kadjar_15dci_edc

```yaml
# P-C22
ops:
- op: patch_family
  family: kadjar_15dci_edc
  set:
    chronic_issues:
    - 'Kuru 6 ileri EDC (DC4, Getrag 6DCT250; Clio 4/Fluence ile aynı aile): kavrama aşınması 100-200 bin km (90-190 bin TL; volan +40-80 bin, düşük güven).'
    - 'DC4 beyin/aktüatör: ''Şanzımanı kontrol ettirin'', boşa düşme (onarım 15-40 bin, yeni 60-120 bin TL; düşük güven).'
    - 'K9K: triger 100-120 bin km ya da 5-6 yıl (12-35 bin TL); DPF/EGR şehir içinde; enjektör/pompa talaşı.'
    - 1.2 TCe EDC'li Kadjar (H5Ft + kuru EDC) X; 1.3 TCe EDC7 (2019+) çoğunlukla bant dışı.
    checklist:
    - Teşhis cihazıyla kavrama aşınma + temas noktası çıktısı (zorunlu)
    - Trafikten sonra yanık koku yok; yokuşta ve dur-kalkta titreme yok; kavrama/volan değiştiyse km ve fatura
    - Triger + devirdaim faturası; teşhiste DPF kurum yükü ve enjektör düzeltme değerleri
    - Ruhsatta 81 kW (dCi 110)
- op: set_extension
  path: knowledge.kadjar_15dci_edc
  value:
    kb_keys:
    - renault-dacia/captur-i-kadjar-duster/kuru-edc6/2013-2022
    seller_questions:
    - Bakımlar yetkili serviste mi? Şasi ile servis dökümünü paylaşır mısınız?
    - Filo/kiralık çıkışlı mı, kaçıncı sahibisiniz?
    - Kavrama (ve volan) değişti mi, kaçıncı km'de, fatura var mı? Ekspertizde kavrama aşınma çıktısı alabilir miyiz?
    - Triger seti kaçta değişti (fatura)? DPF ya da EGR arızası oldu mu?
    - LPG hiç takıldı mı ya da söküldü mü?
    - Kaput ve tavan orijinal mi? Tramer tutarı ve parça listesi nedir?
    - Geri çağırma/kampanyalar yapıldı mı?
    near_term_costs:
    - {item: Kuru kavrama (DC4), cost_tl: [90000, 190000], when: aşınma çıktısı sınırdaysa ya da titreme varsa; volan +40-80 bin}
    - {item: Triger + devirdaim + V kayışı (K9K), cost_tl: [12000, 35000], when: 100-120 bin km / 5-6 yıl; faturası yoksa hemen}
    - {item: DPF temizliği, cost_tl: [6000, 12000], when: 'şehir içi kullanım, kurum yükü yüksekse'}
```

### P-C23. duster_mk1_15dci_edc

```yaml
# P-C23
ops:
- op: patch_family
  family: duster_mk1_15dci_edc
  set:
    chronic_issues:
    - 'Kuru 6 ileri EDC (DC4, Getrag 6DCT250; Clio 4/Fluence ile aynı aile): kavrama aşınması 100-200 bin km (90-190 bin TL; volan +40-80 bin, düşük güven).'
    - 'DC4 beyin/aktüatör: ''Şanzımanı kontrol ettirin'', boşa düşme (onarım 15-40 bin, yeni 60-120 bin TL; düşük güven).'
    - 'K9K: triger 100-120 bin km ya da 5-6 yıl (12-35 bin TL); DPF/EGR şehir içinde; enjektör/pompa talaşı.'
    - EDC yalnız MY2017-2018 (TSB).
    checklist:
    - Teşhis cihazıyla kavrama aşınma + temas noktası çıktısı (zorunlu)
    - Trafikten sonra yanık koku yok; yokuşta ve dur-kalkta titreme yok; kavrama/volan değiştiyse km ve fatura
    - Triger + devirdaim faturası; teşhiste DPF kurum yükü ve enjektör düzeltme değerleri
    - Alt takım, arka diferansiyel ve 4x4 kontrolü
- op: set_extension
  path: knowledge.duster_mk1_15dci_edc
  value:
    kb_keys:
    - renault-dacia/captur-i-kadjar-duster/kuru-edc6/2013-2022
    seller_questions:
    - Bakımlar yetkili serviste mi? Şasi ile servis dökümünü paylaşır mısınız?
    - Filo/kiralık çıkışlı mı, kaçıncı sahibisiniz?
    - Kavrama (ve volan) değişti mi, kaçıncı km'de, fatura var mı? Ekspertizde kavrama aşınma çıktısı alabilir miyiz?
    - Triger seti kaçta değişti (fatura)? DPF ya da EGR arızası oldu mu?
    - LPG hiç takıldı mı ya da söküldü mü?
    - Kaput ve tavan orijinal mi? Tramer tutarı ve parça listesi nedir?
    - Geri çağırma/kampanyalar yapıldı mı?
    near_term_costs:
    - {item: Kuru kavrama (DC4), cost_tl: [90000, 190000], when: aşınma çıktısı sınırdaysa ya da titreme varsa; volan +40-80 bin}
    - {item: Triger + devirdaim + V kayışı (K9K), cost_tl: [12000, 35000], when: 100-120 bin km / 5-6 yıl; faturası yoksa hemen}
    - {item: DPF temizliği, cost_tl: [6000, 12000], when: 'şehir içi kullanım, kurum yükü yüksekse'}
```

### P-C24. duster_mk2_13tce_edc

```yaml
# P-C24
ops:
- op: patch_family
  family: duster_mk2_13tce_edc
  set:
    chronic_issues:
    - 1.3 TCe 150 + 6 ileri EDC (kuru varsayımı; Getrag 6DCT250 eşlemesi, teyitsiz).
    - 1.3 TCe termostat gövdesi kaçağı ve yağa yakıt karışması (Megane 1.3 TCe ile aynı motor).
    checklist:
    - Teşhis cihazıyla kavrama aşınma çıktısı
    - Antifriz ve yağ seviyesi
    - Alt takım ve 4x4 kontrolü
- op: set_extension
  path: knowledge.duster_mk2_13tce_edc
  value:
    kb_keys:
    - renault-dacia/captur-i-kadjar-duster/kuru-edc6/2013-2022
    seller_questions:
    - Bakımlar yetkili serviste mi? Şasi ile servis dökümünü paylaşır mısınız?
    - Filo/kiralık çıkışlı mı, kaçıncı sahibisiniz?
    - Kavrama (ve volan) değişti mi, kaçıncı km'de, fatura var mı? Ekspertizde kavrama aşınma çıktısı alabilir miyiz?
    - Triger seti kaçta değişti (fatura)? DPF ya da EGR arızası oldu mu?
    - LPG hiç takıldı mı ya da söküldü mü?
    - Kaput ve tavan orijinal mi? Tramer tutarı ve parça listesi nedir?
    - Geri çağırma/kampanyalar yapıldı mı?
    near_term_costs:
    - {item: Kuru kavrama (varsayım), cost_tl: [90000, 190000], when: aşınma sınırdaysa}
    - {item: Termostat gövdesi, cost_tl: [8000, 30000], when: antifriz eksiliyorsa}
```

### P-C25. egea_16_etorq_at

```yaml
# P-C25
ops:
- op: patch_family
  family: egea_16_etorq_at
  set:
    chronic_issues:
    - E-torQ'a özgü ciddi kronik sorun bulunamadı; Aisin AT6 memnuniyeti yüksek.
    - 'Şehir içinde 9-10,5 L/100 km: LPG''ye çevrilen çok (LPG''li ve LPG''si sökülmüş elenir).'
    - Yağı hiç değişmemiş AT6'da sert/gecikmeli geçiş (ATF 6-18 bin; valf bloğu 25-60 bin TL, tahmin).
    - 'Her Egea: akü/şase kablosu kaynaklı toplu uyarılar (ESP, yokuş kalkış), ön takım ve direksiyon tıkırtısı, cam krikosu ve ekran donması.'
    checklist:
    - P->R/D 1 sn içinde vuruntusuz; hafif gazla 1->6 yumuşak; kickdown ve +/- çalışıyor
    - ATF değişim faturası (60-80 bin km)
    - 'LPG izi: ruhsat, stepne yuvası, ikinci dolum ağzı, konsol anahtarı'
    - Akü testi, eksi kutup ve şase kablosu
    - Bozuk yolda ön takım ve direksiyon tıkırtısı
- op: set_extension
  path: knowledge.egea_16_etorq_at
  value:
    kb_keys:
    - fiat/egea/356/1.6-etorq-110-at6/2015-2019
    seller_questions:
    - Araca hiç LPG takıldı mı, söküldü mü? Ruhsatta kayıt var mı?
    - Şanzıman yağı hiç değişti mi, kaç km'de, fatura var mı?
    - Bakımlar nerede yapıldı, son bakım kaç km'de?
    - Araç filo, kiralık ya da taksi çıkışlı mı?
    - Bakım arasında yağ ekleniyor mu?
    - Ön takım ya da direksiyonda işlem yapıldı mı?
    - Ekspertizde beyin taramasına izin verir misiniz?
    near_term_costs:
    - {item: ATF değişimi, cost_tl: [6000, 18000], when: 60-80 bin km ya da faturası yoksa}
    - {item: Ön takım, cost_tl: [8000, 25000], when: tıkırtı varsa}
    - {item: Akü / şase kablosu, cost_tl: [1000, 9000], when: toplu uyarılar varsa}
```

### P-C26. egea_16_mjet_120_dct

```yaml
# P-C26
ops:
- op: patch_family
  family: egea_16_mjet_120_dct
  set:
    chronic_issues:
    - 'Kuru 6 ileri DCT (C635): kavrama aşınması 40-120 bin km, dur-kalkta erken (55-105 bin TL; volan +20-35 bin, tahmin).'
    - 'Hidrolik ünite/şanzıman beyni: ''şanzıman arızası'', boşa ya da tek vitese düşme (25-120 bin TL).'
    - '1.6 Multijet triger kayışı (~120 bin km / 5 yıl; 15-30 bin TL): koparsa motor gider.'
    - DPF tıkanması ve yağa mazot karışması (temizlik 5,5-7 bin; değişim 30-90 bin TL); EGR ve enjektör (10-40 bin TL).
    - 'Her Egea: akü/şase kablosu kaynaklı toplu uyarılar (ESP, yokuş kalkış), ön takım ve direksiyon tıkırtısı, cam krikosu ve ekran donması.'
    checklist:
    - Kontak açılınca hidrolik pompa birkaç sn çalışıp susmalı (sık/uzun çalışma = iç kaçak)
    - '10 dur-kalk (düz + yokuş): titreme yok, Hill Hold ~2 sn tutar; 5-20 km/s sürünme, 1-2 ve geri viteste vuruntu yok'
    - 'MultiECUScan/servis cihazı: kavrama aşınma ve adaptasyon değerleri, hata kaydı'
    - Triger + devirdaim faturası; DPF doluluk %; yağ seviyesi MAX üstünde değil (mazot karışması)
    - 'Filo izi: 3-4 yılda 100-160 bin km, ''+KDV'' fiyat'
- op: set_extension
  path: knowledge.egea_16_mjet_120_dct
  value:
    kb_keys:
    - fiat/egea/356/1.6-multijet-120-dct/2016-2020
    seller_questions:
    - Kavrama seti hiç değişti mi? Kaç km'de, nerede, faturası var mı?
    - Şanzıman yazılım güncellemesi ya da kavrama adaptasyonu yapıldı mı?
    - Triger seti kaç km'de değişti, devirdaim dahil mi, fatura?
    - DPF/EGR temizliği veya değişimi oldu mu? Araç çoğunlukla şehir içinde mi kullanıldı?
    - Araç filo, kiralık ya da taksi çıkışlı mı? İlk sahibi şirket mi?
    - Bakımlar yetkili serviste mi, son bakım kaç km'de?
    - Ekspertizde motor ve şanzıman beyin taramasına izin verir misiniz?
    near_term_costs:
    - {item: Kuru kavrama seti (C635), cost_tl: [55000, 105000], when: aşınma sınırdaysa ya da titreme varsa; volan +20-35 bin}
    - {item: Triger + devirdaim, cost_tl: [15000, 30000], when: ~120 bin km / 5 yıl; faturası yoksa hemen}
    - {item: DPF temizliği, cost_tl: [5500, 7000], when: 'şehir içi kullanım, doluluk yüksekse'}
    - {item: DCT dişli/hidrolik yağı, cost_tl: [6000, 12000], when: ~60 bin km (öneri)}
```

### P-C27. egea_16_mjet_130_dct

```yaml
# P-C27
ops:
- op: patch_family
  family: egea_16_mjet_130_dct
  set:
    chronic_issues:
    - 'Kuru 6 ileri DCT (C635): kavrama aşınması 40-120 bin km, dur-kalkta erken (55-105 bin TL; volan +20-35 bin, tahmin).'
    - 'Hidrolik ünite/şanzıman beyni: ''şanzıman arızası'', boşa ya da tek vitese düşme (25-120 bin TL).'
    - '1.6 Multijet triger kayışı (~120 bin km / 5 yıl; 15-30 bin TL): koparsa motor gider.'
    - DPF tıkanması ve yağa mazot karışması (temizlik 5,5-7 bin; değişim 30-90 bin TL); EGR ve enjektör (10-40 bin TL).
    - '130 HP E6D: AdBlue/SCR (NOx sensörü, pompa, kristalleşme; 15-85 bin TL, tek kaynak).'
    - 'Her Egea: akü/şase kablosu kaynaklı toplu uyarılar (ESP, yokuş kalkış), ön takım ve direksiyon tıkırtısı, cam krikosu ve ekran donması.'
    checklist:
    - Kontak açılınca hidrolik pompa birkaç sn çalışıp susmalı (sık/uzun çalışma = iç kaçak)
    - '10 dur-kalk (düz + yokuş): titreme yok, Hill Hold ~2 sn tutar; 5-20 km/s sürünme, 1-2 ve geri viteste vuruntu yok'
    - 'MultiECUScan/servis cihazı: kavrama aşınma ve adaptasyon değerleri, hata kaydı'
    - Triger + devirdaim faturası; DPF doluluk %; yağ seviyesi MAX üstünde değil (mazot karışması)
    - 'Filo izi: 3-4 yılda 100-160 bin km, ''+KDV'' fiyat'
    - DCT taraması (kavrama aşınma/adaptasyon) yoksa ALINIR verme (kuru kavramalı P1; kural/uzman.md kapısı önerisi)
- op: set_extension
  path: knowledge.egea_16_mjet_130_dct
  value:
    kb_keys:
    - fiat/egea/356-fl/1.6-multijet-130-dct/2022-2026
    seller_questions:
    - Kavrama seti hiç değişti mi? Kaç km'de, nerede, faturası var mı?
    - Şanzıman yazılım güncellemesi ya da kavrama adaptasyonu yapıldı mı?
    - Triger seti kaç km'de değişti, devirdaim dahil mi, fatura?
    - DPF/EGR temizliği veya değişimi oldu mu? Araç çoğunlukla şehir içinde mi kullanıldı?
    - Araç filo, kiralık ya da taksi çıkışlı mı? İlk sahibi şirket mi?
    - Bakımlar yetkili serviste mi, son bakım kaç km'de?
    - Ekspertizde motor ve şanzıman beyin taramasına izin verir misiniz?
    near_term_costs:
    - {item: Kuru kavrama seti (C635), cost_tl: [55000, 105000], when: aşınma sınırdaysa ya da titreme varsa; volan +20-35 bin}
    - {item: Triger + devirdaim, cost_tl: [15000, 30000], when: ~120 bin km / 5 yıl; faturası yoksa hemen}
    - {item: DPF temizliği, cost_tl: [5500, 7000], when: 'şehir içi kullanım, doluluk yüksekse'}
    - {item: DCT dişli/hidrolik yağı, cost_tl: [6000, 12000], when: ~60 bin km (öneri)}
```

### P-C28. egea_cross

```yaml
# P-C28
ops:
- op: patch_family
  family: egea_cross
  set:
    chronic_issues:
    - 'Kuru 6 ileri DCT (C635): kavrama aşınması 40-120 bin km, dur-kalkta erken (55-105 bin TL; volan +20-35 bin, tahmin).'
    - 'Hidrolik ünite/şanzıman beyni: ''şanzıman arızası'', boşa ya da tek vitese düşme (25-120 bin TL).'
    - '1.6 Multijet triger kayışı (~120 bin km / 5 yıl; 15-30 bin TL): koparsa motor gider.'
    - DPF tıkanması ve yağa mazot karışması (temizlik 5,5-7 bin; değişim 30-90 bin TL); EGR ve enjektör (10-40 bin TL).
    - '130 HP E6D: AdBlue/SCR (15-85 bin TL, tek kaynak). Hibrit sürüm: 48V batarya geri çağırması (11/2022-05/2023 üretim).'
    - 'Her Egea: akü/şase kablosu kaynaklı toplu uyarılar (ESP, yokuş kalkış), ön takım ve direksiyon tıkırtısı, cam krikosu ve ekran donması.'
    checklist:
    - Kontak açılınca hidrolik pompa birkaç sn çalışıp susmalı (sık/uzun çalışma = iç kaçak)
    - '10 dur-kalk (düz + yokuş): titreme yok, Hill Hold ~2 sn tutar; 5-20 km/s sürünme, 1-2 ve geri viteste vuruntu yok'
    - 'MultiECUScan/servis cihazı: kavrama aşınma ve adaptasyon değerleri, hata kaydı'
    - Triger + devirdaim faturası; DPF doluluk %; yağ seviyesi MAX üstünde değil (mazot karışması)
    - 'Filo izi: 3-4 yılda 100-160 bin km, ''+KDV'' fiyat'
    - DCT taraması (kavrama aşınma/adaptasyon) yoksa ALINIR verme (kuru kavramalı P1)
- op: set_extension
  path: knowledge.egea_cross
  value:
    kb_keys:
    - fiat/egea/356-fl/1.6-multijet-130-dct/2022-2026
    - fiat/egea/356-fl/1.5-t4-hybrid-130-dct7/2022-2024
    seller_questions:
    - Kavrama seti hiç değişti mi? Kaç km'de, nerede, faturası var mı?
    - Şanzıman yazılım güncellemesi ya da kavrama adaptasyonu yapıldı mı?
    - Triger seti kaç km'de değişti, devirdaim dahil mi, fatura?
    - DPF/EGR temizliği veya değişimi oldu mu? Araç çoğunlukla şehir içinde mi kullanıldı?
    - Araç filo, kiralık ya da taksi çıkışlı mı? İlk sahibi şirket mi?
    - Bakımlar yetkili serviste mi, son bakım kaç km'de?
    - Ekspertizde motor ve şanzıman beyin taramasına izin verir misiniz?
    near_term_costs:
    - {item: Kuru kavrama seti (C635), cost_tl: [55000, 105000], when: aşınma sınırdaysa ya da titreme varsa; volan +20-35 bin}
    - {item: Triger + devirdaim, cost_tl: [15000, 30000], when: ~120 bin km / 5 yıl; faturası yoksa hemen}
    - {item: DPF temizliği, cost_tl: [5500, 7000], when: 'şehir içi kullanım, doluluk yüksekse'}
    - {item: DCT dişli/hidrolik yağı, cost_tl: [6000, 12000], when: ~60 bin km (öneri)}
```

### P-C29. egea_15_t4_hybrid

```yaml
# P-C29
ops:
- op: patch_family
  family: egea_15_t4_hybrid
  set:
    chronic_issues:
    - '7 ileri ıslak DCT (Magna 7HDT300) + 48V: kuru DCT''den az aşınma beklenir.'
    - 48V batarya basınç valfi geri çağırması (üretim 18.11.2022-12.05.2023; su girerse yangın riski).
    - 'Kavrama aktüatörü arızası (ikiz Jeep''ler için Stellantis bülteni 21-040-26): P2787, P27F3, P28C7, P28D5.'
    - Düşük hızda ve vites düşerken sarsıntı (yazılım); elektrikli su pompası (10-25 bin TL).
    - 'Kısa üretim: özel serviste tecrübe az; 48V batarya fiyatı bulunamadı.'
    checklist:
    - 48V batarya geri çağırması yapıldı mı (şasi no, Fiat yetkili servis)
    - Hibrit + şanzıman taraması; hata geçmişinde aktüatör kodları yok
    - 10 dur-kalkta geçiş hissedilmez; geri vites 1 sn içinde; sıcak sürüş sonrası uyarı yok
    - Yazılım güncel; kalan garanti
- op: set_extension
  path: knowledge.egea_15_t4_hybrid
  value:
    kb_keys:
    - fiat/egea/356-fl/1.5-t4-hybrid-130-dct7/2022-2024
    seller_questions:
    - 48V batarya geri çağırması yapıldı mı (Kasım 2022-Mayıs 2023 üretimi)?
    - Şanzıman ve hibrit yazılım güncellemeleri yapıldı mı, servis kaydı var mı?
    - Hibrit uyarısı çıktı mı; su pompası ya da kavrama aktüatörü değişti mi?
    - Garantisi devam ediyor mu, bakımlar yetkili serviste mi?
    - Araç filo ya da kiralık çıkışlı mı?
    - Ekspertizde hibrit ve şanzıman taramasına izin verir misiniz?
    near_term_costs:
    - {item: Elektrikli su pompası, cost_tl: [10000, 25000], when: hibrit uyarısı varsa}
    - {item: Kavrama aktüatörü işçiliği (+parça), cost_tl: [6500, 13000], when: aktüatör kodu varsa}
```

### P-C30. civic_fb7_16

```yaml
# P-C30
ops:
- op: patch_family
  family: civic_fb7_16
  set:
    chronic_issues:
    - 1.6 i-VTEC + 5AT için kronik motor/şanzıman arızası yok; ATF ihmalinde 2-3 geçişinde kayma (yağ 4-12 bin; revizyon 60-160 bin TL).
    - Klima kompresörü manyetik kavrama arızası (özel 6-35 bin, yetkili 45-80 bin TL).
    - 'Yumuşak boya: kaputta taş izi rötuşu sık (kural: kaput boyalı = ALINMAZ).'
    - 'Yaş: motor/şanzıman takozu, ön burçlar (4-18 bin TL).'
    - Takata ön yolcu hava yastığı (2012-13; ABD Kasım 2026, TR belirsiz).
    checklist:
    - '''Eco'' paket = fabrika LPG: elenir; yakıt alanı tam ''Benzin'' olmalı; 2012 ''LPG HAZIR'' -> LPG takılı mı sor'
    - Kaput mikron ölçümü (Honda fabrika ~80-110 µm)
    - ATF (Honda DW-1) değişim kaydı; 2->1 inişte sert vuruş yok
    - 10 dk klima soğutma testi
    - D'de frende rölanti titreşimi yok (takoz)
- op: set_extension
  path: knowledge.civic_fb7_16
  value:
    kb_keys:
    - honda/civic/fb7/1.6-i-vtec-at5/2012-2016
    seller_questions:
    - Araç 'Eco' mu? Hiç LPG takıldı ya da söküldü mü, ruhsatta yazıyor mu?
    - Kaputta boya ya da taş izi rötuşu var mı?
    - Şanzıman yağı en son kaç km'de değişti, fatura var mı?
    - Klima soğutuyor mu, kompresör değişti mi?
    - Motor takozları değişti mi?
    - Yetkili servis kaydı var mı? Geri çağırma (hava yastığı) işlemleri yapıldı mı?
    - Kaçıncı sahibi, taksi/kiralık geçmişi var mı?
    near_term_costs:
    - {item: ATF (DW-1), cost_tl: [4000, 12000], when: 40-60 bin km ya da faturası yoksa}
    - {item: Klima kompresörü, cost_tl: [6000, 80000], when: soğutmuyorsa}
    - {item: Motor/şanzıman takozu, cost_tl: [4000, 18000], when: rölanti titreşimi varsa}
```

### P-C31. civic_fc5_16

```yaml
# P-C31
ops:
- op: patch_family
  family: civic_fc5_16
  set:
    chronic_issues:
    - CVT bakımsızlığında kalkışta ve 20-40 km/s titreme (HCF-2 yağı 40-60 bin km; 6-14 bin TL).
    - Klima kondenseri delinmesi (2016-20; özel 8-15, yetkili 20-35 bin TL).
    - Multimedya donması, yakıt kapağı kilit motoru (düşük önem).
    - 'Yumuşak boya: kaput rötuşu sık (kural: kaput boyalı = ALINMAZ).'
    - Bijon somunu (2017-21 üretim, AB Şubat 2026) ve yakıt pompası geri çağırmaları (TR belirsiz).
    checklist:
    - '''Eco'' = fabrika LPG (elenir); LPG''siz otomatik yalnız Elegance/Executive: ''Premium otomatik'' = Eco ya da veri hatası'
    - CVT yağı faturası; 20-40 km/s hafif gazda titreme yok ('lastik bant' hissi normal)
    - Klima gaz kaçağı / kondenser
    - Kaput mikron ölçümü
    - Honda geri çağırma sorgusu (honda.com.tr hesabı) ya da yetkili servis
- op: set_extension
  path: knowledge.civic_fc5_16
  value:
    kb_keys:
    - honda/civic/fc5/1.6-i-vtec-cvt/2016-2021
    seller_questions:
    - Araç Eco (LPG) mu? 'Premium otomatik' ise Eco'dur.
    - CVT yağı hiç değişti mi, kaç km'de?
    - Klima kondenseri değişti mi, gaz eksiltiyor mu?
    - Ekran donuyor mu, yazılım güncellendi mi?
    - Kaputta boya/rötuş var mı?
    - Geri çağırmalar (bijon, yakıt pompası) yapıldı mı?
    - Kaçıncı sahibi, filo/kiralık geçmişi?
    near_term_costs:
    - {item: CVT yağı (HCF-2), cost_tl: [6000, 14000], when: 40-60 bin km ya da faturası yoksa}
    - {item: Klima kondenseri, cost_tl: [8000, 35000], when: gaz kaçağı varsa}
```

### P-C32. elantra_ad_16_mpi

```yaml
# P-C32
ops:
- op: patch_family
  family: elantra_ad_16_mpi
  set:
    chronic_issues:
    - 'Gamma 1.6 MPI: katalizör dağılıp tozu silindire kaçabilir -> silindir çizilmesi, yağ yakma (P0420; katalizör 12-70 bin, motor 100-320 bin TL; düşük güven).'
    - Zincir/gergi aşınması 80-200 bin km (15-60 bin TL).
    - 6AT sert/gecikmeli geçiş, TCC solenoidi P0741 (adaptasyon 1,5-5 bin; solenoid 15-35 bin TL).
    - Sonradan LPG çok yaygın (LPG'li elenir).
    - 'Elantra AD: MDPS kolon sesi, multimedya donması (2016-18).'
    checklist:
    - Bakım arasında yağ ekleme yok; soğukta vuruntu yok; P0420 kodu yok
    - '6AT: frende P->R/D 1 sn içinde; hafif gazla 2-3 ve 3-4 geçişinde devir fırlaması yok; 60-80 km/s devir sabit; P0741/P0743/P0711-13 yok'
    - Şanzıman yağı (SP-IV) 60-90 bin km faturası (yağ çubuğu yok; seviye yan tapadan, 50-60°C'de)
    - LPG izi (ruhsat, stepne yuvası, dolum ağzı) — LPG'li elenir
    - 2016-18 benzinli otomatik yalnız 'Style'; 'Elite otomatik' = 1.6 CRDi kuru DCT (ayrı aile)
- op: set_extension
  path: knowledge.elantra_ad_16_mpi
  value:
    kb_keys:
    - hyundai/elantra/ad/1.6-mpi-at6/2016-2020
    seller_questions:
    - Şanzıman yağı hiç değişti mi, kaç km'de, fatura var mı?
    - Bakım arasında yağ ekleniyor mu? Soğukta motor sesi var mı?
    - Araç filo/kiralık/taksi çıkışlı mı, kaçıncı sahibi?
    - Hiç LPG takıldı mı ya da söküldü mü? Ruhsatta kayıt var mı?
    - Bakımlar yetkili serviste mi yapıldı? Servis kayıtlarını şasi no ile gösterebilir misiniz?
    - Geri çağırma/kampanya işlemleri yapıldı mı?
    - Kaputta boya/rötuş var mı?
    near_term_costs:
    - {item: Şanzıman yağı (SP-IV), cost_tl: [5000, 12000], when: 60-90 bin km ya da faturası yoksa}
    - {item: Zincir seti, cost_tl: [15000, 60000], when: soğukta şakırtı varsa}
```

### P-C33. cerato_yd_16_mpi

```yaml
# P-C33
ops:
- op: patch_family
  family: cerato_yd_16_mpi
  set:
    chronic_issues:
    - 'Gamma 1.6 MPI: katalizör dağılıp tozu silindire kaçabilir -> silindir çizilmesi, yağ yakma (P0420; katalizör 12-70 bin, motor 100-320 bin TL; düşük güven).'
    - Zincir/gergi aşınması 80-200 bin km (15-60 bin TL).
    - 6AT sert/gecikmeli geçiş, TCC solenoidi P0741 (adaptasyon 1,5-5 bin; solenoid 15-35 bin TL).
    - Sonradan LPG çok yaygın (LPG'li elenir).
    checklist:
    - Bakım arasında yağ ekleme yok; soğukta vuruntu yok; P0420 kodu yok
    - '6AT: frende P->R/D 1 sn içinde; hafif gazla 2-3 ve 3-4 geçişinde devir fırlaması yok; 60-80 km/s devir sabit; P0741/P0743/P0711-13 yok'
    - Şanzıman yağı (SP-IV) 60-90 bin km faturası (yağ çubuğu yok; seviye yan tapadan, 50-60°C'de)
    - LPG izi (ruhsat, stepne yuvası, dolum ağzı) — LPG'li elenir
    - TSB'de yalnız MY2016-17; 2013-15 otomatik Cerato = veri hatası; galerideki otomatik Cerato çoğunlukla dizel DCT
- op: set_extension
  path: knowledge.cerato_yd_16_mpi
  value:
    kb_keys:
    - kia/cerato/yd/1.6-mpi-at6/2016-2017
    seller_questions:
    - Şanzıman yağı hiç değişti mi, kaç km'de, fatura var mı?
    - Bakım arasında yağ ekleniyor mu? Soğukta motor sesi var mı?
    - Araç filo/kiralık/taksi çıkışlı mı, kaçıncı sahibi?
    - Hiç LPG takıldı mı ya da söküldü mü? Ruhsatta kayıt var mı?
    - Bakımlar yetkili serviste mi yapıldı? Servis kayıtlarını şasi no ile gösterebilir misiniz?
    - Geri çağırma/kampanya işlemleri yapıldı mı?
    - Kaputta boya/rötuş var mı?
    near_term_costs:
    - {item: Şanzıman yağı (SP-IV), cost_tl: [5000, 12000], when: 60-90 bin km ya da faturası yoksa}
    - {item: Zincir seti, cost_tl: [15000, 60000], when: soğukta şakırtı varsa}
```

### P-C34. i20_gb_14_mpi

```yaml
# P-C34
ops:
- op: patch_family
  family: i20_gb_14_mpi
  set:
    chronic_issues:
    - '4 ileri tork konvertör: sağlam ama otoyolda yüksek devir/tüketim (arıza değil).'
    - Arka kaliper sıkışması, el freni zayıf (1,5-25 bin TL).
    - 'Kappa 1.4: zincir gergisi aşınması 80-120 bin km, 150 bin km üstünde yağ tüketimi (12-50 bin TL).'
    - Filo/kiralık çok (özellikle Jump).
    checklist:
    - Yokuşta el freni testi; arka fren tamiri geçmişi
    - '4AT: 2-3 geçişinde kaçırma yok; ATF faturası (~60 bin km)'
    - Soğukta zincir sesi; bakım arası yağ ekleme
    - Kiralık çıkış ve km/aşınma uyumu
- op: set_extension
  path: knowledge.i20_gb_14_mpi
  value:
    kb_keys:
    - hyundai/i20/gb/1.4-mpi-at4/2014-2020
    seller_questions:
    - Şanzıman yağı hiç değişti mi, kaç km'de, fatura var mı?
    - Bakım arasında yağ ekleniyor mu? Soğukta motor sesi var mı?
    - Araç filo/kiralık/taksi çıkışlı mı, kaçıncı sahibi?
    - Hiç LPG takıldı mı ya da söküldü mü? Ruhsatta kayıt var mı?
    - Bakımlar yetkili serviste mi yapıldı? Servis kayıtlarını şasi no ile gösterebilir misiniz?
    - Arka fren/el freni tamir gördü mü?
    - Kaputta boya/rötuş var mı?
    near_term_costs:
    - {item: ATF (4AT), cost_tl: [4000, 9000], when: ~60 bin km}
    - {item: Arka kaliper, cost_tl: [1500, 25000], when: el freni zayıfsa}
    - {item: Zincir gergisi, cost_tl: [12000, 50000], when: şakırtı varsa}
```

### P-C35. i20_bc3_14_mpi

```yaml
# P-C35
ops:
- op: patch_family
  family: i20_bc3_14_mpi
  set:
    chronic_issues:
    - 'Yakıt pompası pervanesi şişmesi -> güç kaybı/motor durması: geri çağırma 51DT07 (üretim 01.04.2021-03.12.2022).'
    - 'Kappa 1.4: zincir gergisi aşınması 80-120 bin km, 150 bin km üstünde yağ tüketimi (12-50 bin TL).'
    - Küçük yazılım sorunları (multimedya, park sensörü) ve korna arızası.
    - 'Hyundai garantisi 5 yıl/100 bin km, devredilir: 2021-22 araçta sürebilir.'
    checklist:
    - 51DT07 yakıt pompası kampanyası yapıldı mı (hyundai.com/tr geri çağırma sorgusu)
    - Garanti bitiş tarihi ve km (şasi no ile)
    - 6AT geçişleri ve şanzıman yağı (60-90 bin km)
    - Başlıkta 'DCT' yazsa da motor 1.4 MPI ise 6AT'dir; 1.0 T-GDI DCT ayrı (Dikkat)
    - Filo izi (Jump donanımı)
- op: set_extension
  path: knowledge.i20_bc3_14_mpi
  value:
    kb_keys:
    - hyundai/i20/bc3/1.4-mpi-at6/2020-2024
    seller_questions:
    - Şanzıman yağı hiç değişti mi, kaç km'de, fatura var mı?
    - Bakım arasında yağ ekleniyor mu? Soğukta motor sesi var mı?
    - Araç filo/kiralık/taksi çıkışlı mı, kaçıncı sahibi?
    - Hiç LPG takıldı mı ya da söküldü mü? Ruhsatta kayıt var mı?
    - Bakımlar yetkili serviste mi yapıldı? Servis kayıtlarını şasi no ile gösterebilir misiniz?
    - Yakıt pompası geri çağırması (2021-22 üretim) yapıldı mı?
    - Garanti ne zaman bitiyor (tarih + km)?
    near_term_costs:
    - {item: Şanzıman yağı, cost_tl: [5000, 10000], when: 60-90 bin km}
    - {item: Zincir gergisi, cost_tl: [12000, 50000], when: şakırtı varsa}
```

### P-C36. bayon_14_mpi

```yaml
# P-C36
ops:
- op: patch_family
  family: bayon_14_mpi
  set:
    chronic_issues:
    - Yakıt pompası pervanesi (geri çağırma 51DT07; üretim 01.04.2021-03.12.2022; TR Ağustos 2025).
    - 'Kappa 1.4: zincir gergisi aşınması 80-120 bin km, 150 bin km üstünde yağ tüketimi (12-50 bin TL).'
    - i20 BC3 ile ortak küçük yazılım sorunları.
    checklist:
    - 51DT07 yakıt pompası kampanyası yapıldı mı
    - Garanti bitiş tarihi ve km
    - MY2021'de Jump AT yok (en ucuz 2021 Style AT)
    - Başlıkta 'DCT' yazsa da motor 1.4 MPI ise 6AT'dir
    - 'Pazarlık: ilanlar 1,2-1,4 M; 1,15 M için %4-15 gerekir'
- op: set_extension
  path: knowledge.bayon_14_mpi
  value:
    kb_keys:
    - hyundai/bayon/bc3/1.4-mpi-at6/2021-2024
    seller_questions:
    - Şanzıman yağı hiç değişti mi, kaç km'de, fatura var mı?
    - Bakım arasında yağ ekleniyor mu? Soğukta motor sesi var mı?
    - Araç filo/kiralık/taksi çıkışlı mı, kaçıncı sahibi?
    - Hiç LPG takıldı mı ya da söküldü mü? Ruhsatta kayıt var mı?
    - Bakımlar yetkili serviste mi yapıldı? Servis kayıtlarını şasi no ile gösterebilir misiniz?
    - Yakıt pompası kampanyası yapıldı mı?
    - Garanti bitiş tarihi ve km?
    near_term_costs:
    - {item: Şanzıman yağı, cost_tl: [5000, 10000], when: 60-90 bin km}
```

### P-C37. stonic_14_mpi

```yaml
# P-C37
ops:
- op: patch_family
  family: stonic_14_mpi
  set:
    chronic_issues:
    - 'Kappa 1.4 + tork konvertör: bilinen kronik şanzıman sorunu az.'
    - 'Kappa 1.4: zincir gergisi aşınması 80-120 bin km, 150 bin km üstünde yağ tüketimi (12-50 bin TL).'
    - '1.0 T-GDI DCT (kuru) ayrı varyant: Dikkat.'
    checklist:
    - Motor 1.4 mü (TSB '1.4 100 OV', ilanda '1.4 DPI' de olur) yoksa 1.0 T-GDI DCT mi
    - 'Kia garantisi 5 yıl/150 bin km, devredilir: bitiş tarihi'
    - Vites geçişleri ve şanzıman yağı
    - Kia geri çağırma sorgusu (aksiyonsorgulama.kia.com.tr)
- op: set_extension
  path: knowledge.stonic_14_mpi
  value:
    kb_keys:
    - kia/stonic/yb/1.4-mpi-at/2018-2024
    seller_questions:
    - Şanzıman yağı hiç değişti mi, kaç km'de, fatura var mı?
    - Bakım arasında yağ ekleniyor mu? Soğukta motor sesi var mı?
    - Araç filo/kiralık/taksi çıkışlı mı, kaçıncı sahibi?
    - Hiç LPG takıldı mı ya da söküldü mü? Ruhsatta kayıt var mı?
    - Bakımlar yetkili serviste mi yapıldı? Servis kayıtlarını şasi no ile gösterebilir misiniz?
    - Garanti devam ediyor mu?
    - Kaputta boya/rötuş var mı?
    near_term_costs:
    - {item: Şanzıman yağı, cost_tl: [5000, 10000], when: 60-90 bin km}
```

### P-C38. sportage_sl_16_gdi

```yaml
# P-C38
ops:
- op: patch_family
  family: sportage_sl_16_gdi
  set:
    chronic_issues:
    - 'GDI: silindir çizilmesi -> yağ tüketimi 70 bin km üstü (motor 100-320 bin TL; düşük güven).'
    - Emme supabı karbonu (temizlik 6-25 bin), yüksek basınç pompası/enjektör (15-60 bin TL).
    - 'HECU (ABS/ESP) kısa devre yangın riski geri çağırması (AB: üretim 12.03.2010-24.01.2014).'
    - '11-13 yaş: yağ tüketimi en büyük risk.'
    checklist:
    - 'Yağ tüketimi: 1.000 km''de 0,5 L üstü şüpheli; egzozda yağlı is yok'
    - Şüphede endoskop ya da kompresyon (silindirler arası fark en çok %10)
    - Soğuk çalıştırmada ilk 30-60 sn vuruntu yok
    - TSB '(132)' = 1.6 GDI 6AT; '(177)' ya da T-GDI = kuru 7DCT (ayrı varyant)
    - LPG yok (direkt enjeksiyon)
    - HECU geri çağırması yapıldı mı (şasi no)
- op: set_extension
  path: knowledge.sportage_sl_16_gdi
  value:
    kb_keys:
    - kia/sportage/sl/1.6-gdi-at6/2013-2015
    seller_questions:
    - Son bakımdan beri kaç litre yağ eklendi?
    - Motor açıldı mı, silindir/piston işlemi oldu mu?
    - Enjektör ya da yüksek basınç pompası değişti mi?
    - Karbon temizliği yapıldı mı?
    - ABS/HECU geri çağırma işlemi yapıldı mı?
    - Şanzıman yağı hiç değişti mi?
    - Kaputta boya/rötuş, LPG var mı?
    near_term_costs:
    - {item: Karbon temizliği (GDI), cost_tl: [6000, 25000], when: '80-150 bin km, rölanti titremesi varsa'}
    - {item: Yüksek basınç pompası / enjektör, cost_tl: [15000, 60000], when: 'tekleme, zor çalışma varsa'}
    - {item: Şanzıman yağı (SP-IV), cost_tl: [5000, 12000], when: 60-90 bin km}
```

### P-C39. sportage_ql_16_gdi

```yaml
# P-C39
ops:
- op: patch_family
  family: sportage_ql_16_gdi
  set:
    chronic_issues:
    - 'GDI: silindir çizilmesi -> yağ tüketimi 70 bin km üstü (motor 100-320 bin TL; düşük güven).'
    - Emme supabı karbonu (temizlik 6-25 bin), yüksek basınç pompası/enjektör (15-60 bin TL).
    - HECU (ABS/ESP) kısa devre ve ek ısıtıcı aşırı ısınma geri çağırmaları (ABD 2017-21; TR belirsiz).
    - Klima zayıf soğutma, multimedya donması (2016-17).
    checklist:
    - 'Yağ tüketimi: 1.000 km''de 0,5 L üstü şüpheli; egzozda yağlı is yok'
    - Şüphede endoskop ya da kompresyon (silindirler arası fark en çok %10)
    - Soğuk çalıştırmada ilk 30-60 sn vuruntu yok
    - TSB '(132)' = 1.6 GDI 6AT; '(177)' ya da T-GDI = kuru 7DCT (ayrı varyant)
    - LPG yok (direkt enjeksiyon)
    - HECU ve ek ısıtıcı geri çağırmaları yapıldı mı (şasi no)
- op: set_extension
  path: knowledge.sportage_ql_16_gdi
  value:
    kb_keys:
    - kia/sportage/ql/1.6-gdi-at6/2016-2018
    - kia/sportage/ql/1.6-t-gdi-dct7/2015-2018
    seller_questions:
    - Son bakımdan beri yağ eklendi mi, kaç litre?
    - HECU/ABS ve ek ısıtıcı geri çağırmaları yapıldı mı?
    - Enjektör/pompa/karbon temizliği oldu mu?
    - Şanzıman yağı değişti mi?
    - Filo/kiralık geçmişi var mı?
    - Kaputta boya/rötuş, LPG var mı?
    - Kavrama değişti mi, kaç km'de?
    near_term_costs:
    - {item: Karbon temizliği (GDI), cost_tl: [6000, 25000], when: '80-150 bin km, rölanti titremesi varsa'}
    - {item: Yüksek basınç pompası / enjektör, cost_tl: [15000, 60000], when: 'tekleme, zor çalışma varsa'}
    - {item: Şanzıman yağı (SP-IV), cost_tl: [5000, 12000], when: 60-90 bin km}
```

### P-C40. ix35_16_gdi

```yaml
# P-C40
ops:
- op: patch_family
  family: ix35_16_gdi
  set:
    chronic_issues:
    - 'GDI: silindir çizilmesi -> yağ tüketimi 70 bin km üstü (motor 100-320 bin TL; düşük güven).'
    - Emme supabı karbonu (temizlik 6-25 bin), yüksek basınç pompası/enjektör (15-60 bin TL).
    - '11+ yaş: alt takım/arka travers pası, süspansiyon.'
    - ABS modülü kısa devre yangın riski (ABD Tucson/ix35 geri çağırması; TR belirsiz).
    checklist:
    - 'Yağ tüketimi: 1.000 km''de 0,5 L üstü şüpheli; egzozda yağlı is yok'
    - Şüphede endoskop ya da kompresyon (silindirler arası fark en çok %10)
    - Soğuk çalıştırmada ilk 30-60 sn vuruntu yok
    - TSB '(132)' = 1.6 GDI 6AT; '(177)' ya da T-GDI = kuru 7DCT (ayrı varyant)
    - LPG yok (direkt enjeksiyon)
    - Altta pas/kaynak işlemi yok
    - ABS modülü geri çağırması (şasi no)
- op: set_extension
  path: knowledge.ix35_16_gdi
  value:
    kb_keys:
    - hyundai/ix35/el/1.6-gdi-at6/2013-2015
    seller_questions:
    - Son bakımdan beri yağ eklendi mi?
    - Motor/enjektör/pompa işlemi oldu mu?
    - ABS modülü geri çağırması yapıldı mı?
    - Altta pas/kaynak işlemi var mı?
    - Şanzıman yağı değişti mi?
    - Kaputta boya/rötuş, LPG var mı?
    near_term_costs:
    - {item: Karbon temizliği (GDI), cost_tl: [6000, 25000], when: '80-150 bin km, rölanti titremesi varsa'}
    - {item: Yüksek basınç pompası / enjektör, cost_tl: [15000, 60000], when: 'tekleme, zor çalışma varsa'}
    - {item: Şanzıman yağı (SP-IV), cost_tl: [5000, 12000], when: 60-90 bin km}
```

### P-C41. tucson_tl_16_gdi

```yaml
# P-C41
ops:
- op: patch_family
  family: tucson_tl_16_gdi
  set:
    chronic_issues:
    - 'GDI: silindir çizilmesi -> yağ tüketimi 70 bin km üstü (motor 100-320 bin TL; düşük güven).'
    - Emme supabı karbonu (temizlik 6-25 bin), yüksek basınç pompası/enjektör (15-60 bin TL).
    - 1.6 GDI bu gövde için zayıf (performans/yakıt).
    - HECU korozyon/kısa devre yangın riski (ABD 2016-18).
    checklist:
    - 'Yağ tüketimi: 1.000 km''de 0,5 L üstü şüpheli; egzozda yağlı is yok'
    - Şüphede endoskop ya da kompresyon (silindirler arası fark en çok %10)
    - Soğuk çalıştırmada ilk 30-60 sn vuruntu yok
    - TSB '(132)' = 1.6 GDI 6AT; '(177)' ya da T-GDI = kuru 7DCT (ayrı varyant)
    - LPG yok (direkt enjeksiyon)
    - HECU geri çağırması (şasi no)
- op: set_extension
  path: knowledge.tucson_tl_16_gdi
  value:
    kb_keys:
    - hyundai/tucson/tl/1.6-gdi-at6/2015-2018
    - hyundai/tucson/tl/1.6-t-gdi-dct7/2015-2018
    seller_questions:
    - Yağ eksiltiyor mu?
    - HECU geri çağırması yapıldı mı?
    - Şanzıman yağı değişti mi?
    - Kaputta boya/rötuş, LPG var mı?
    - Filo geçmişi?
    - Kavrama değişti mi?
    - TCU yazılımı güncel mi?
    near_term_costs:
    - {item: Karbon temizliği (GDI), cost_tl: [6000, 25000], when: '80-150 bin km, rölanti titremesi varsa'}
    - {item: Yüksek basınç pompası / enjektör, cost_tl: [15000, 60000], when: 'tekleme, zor çalışma varsa'}
    - {item: Şanzıman yağı (SP-IV), cost_tl: [5000, 12000], when: 60-90 bin km}
```

### P-C42. elantra_ad_16_crdi_dct

```yaml
# P-C42
ops:
- op: patch_family
  family: elantra_ad_16_crdi_dct
  set:
    chronic_issues:
    - 'Kuru 7DCT: trafikte kavrama titremesi/aşınması 100-180 bin km (özel 45-80, yetkili 90-140 bin TL; düşük güven).'
    - DCT aktüatörleri ve çift kütleli volan (15-70 bin TL).
    - 'U2 1.6 CRDi: zincir uzaması (20-50 bin), VGT turbo yapışması (25-70 bin), EGR/DPF (DPF temizlik 8,5-12,5 bin TL).'
    checklist:
    - 'Soğukken ve 15-20 dk trafikten sonra 1. ve geri viteste yokuş kalkışı: titreme, gecikme ya da ''şanzıman ısındı'' uyarısı yok'
    - GDS ile kavrama aşınması ve temas noktası (aktüatör çubuğu fabrikada 71,5-72,5 mm; kısaldıkça aşınmış)
    - TCU yazılımı güncel mi
    - OBD'de DPF doluluğu ve rejenerasyon sıklığı; soğukta zincir sesi yok
- op: set_extension
  path: knowledge.elantra_ad_16_crdi_dct
  value:
    kb_keys:
    - hyundai-kia/diesel/1.6-crdi-dct7/2015-2021
    seller_questions:
    - Kavrama değişti mi, kaç km'de?
    - Trafikte titreme/'şanzıman ısındı' uyarısı oldu mu?
    - TCU yazılımı güncellendi mi?
    - DPF temizlendi/değişti mi, EGR?
    - Günlük kullanım şehir mi otoyol mu?
    - Zincir sesi var mı, değişti mi?
    near_term_costs:
    - {item: Kuru DCT kavrama, cost_tl: [45000, 140000], when: titreme ya da aşınma sınırdaysa}
    - {item: DPF temizliği, cost_tl: [8500, 12500], when: doluluk yüksekse}
    - {item: VGT turbo, cost_tl: [25000, 70000], when: yokuşta güç kesmesi varsa}
```

### P-C43. cerato_yd_16_crdi_dct

```yaml
# P-C43
ops:
- op: patch_family
  family: cerato_yd_16_crdi_dct
  set:
    chronic_issues:
    - 'Kuru 7DCT: trafikte kavrama titremesi/aşınması 100-180 bin km (özel 45-80, yetkili 90-140 bin TL; düşük güven).'
    - DCT aktüatörleri ve çift kütleli volan (15-70 bin TL).
    - 'U2 1.6 CRDi: zincir uzaması (20-50 bin), VGT turbo yapışması (25-70 bin), EGR/DPF (DPF temizlik 8,5-12,5 bin TL).'
    checklist:
    - 'Soğukken ve 15-20 dk trafikten sonra 1. ve geri viteste yokuş kalkışı: titreme, gecikme ya da ''şanzıman ısındı'' uyarısı yok'
    - GDS ile kavrama aşınması ve temas noktası (aktüatör çubuğu fabrikada 71,5-72,5 mm; kısaldıkça aşınmış)
    - TCU yazılımı güncel mi
    - OBD'de DPF doluluğu ve rejenerasyon sıklığı; soğukta zincir sesi yok
- op: set_extension
  path: knowledge.cerato_yd_16_crdi_dct
  value:
    kb_keys:
    - hyundai-kia/diesel/1.6-crdi-dct7/2015-2021
    seller_questions:
    - Kavrama değişti mi, kaç km'de?
    - Trafikte titreme/'şanzıman ısındı' uyarısı oldu mu?
    - TCU yazılımı güncellendi mi?
    - DPF temizlendi/değişti mi, EGR?
    - Günlük kullanım şehir mi otoyol mu?
    - Zincir sesi var mı, değişti mi?
    near_term_costs:
    - {item: Kuru DCT kavrama, cost_tl: [45000, 140000], when: titreme ya da aşınma sınırdaysa}
    - {item: DPF temizliği, cost_tl: [8500, 12500], when: doluluk yüksekse}
    - {item: VGT turbo, cost_tl: [25000, 70000], when: yokuşta güç kesmesi varsa}
```

### P-C44. ceed_jd_16_crdi_dct

```yaml
# P-C44
ops:
- op: patch_family
  family: ceed_jd_16_crdi_dct
  set:
    chronic_issues:
    - 'Kuru 7DCT: trafikte kavrama titremesi/aşınması 100-180 bin km (özel 45-80, yetkili 90-140 bin TL; düşük güven).'
    - DCT aktüatörleri ve çift kütleli volan (15-70 bin TL).
    - 'U2 1.6 CRDi: zincir uzaması (20-50 bin), VGT turbo yapışması (25-70 bin), EGR/DPF (DPF temizlik 8,5-12,5 bin TL).'
    checklist:
    - 'Soğukken ve 15-20 dk trafikten sonra 1. ve geri viteste yokuş kalkışı: titreme, gecikme ya da ''şanzıman ısındı'' uyarısı yok'
    - GDS ile kavrama aşınması ve temas noktası (aktüatör çubuğu fabrikada 71,5-72,5 mm; kısaldıkça aşınmış)
    - TCU yazılımı güncel mi
    - OBD'de DPF doluluğu ve rejenerasyon sıklığı; soğukta zincir sesi yok
- op: set_extension
  path: knowledge.ceed_jd_16_crdi_dct
  value:
    kb_keys:
    - hyundai-kia/diesel/1.6-crdi-dct7/2015-2021
    seller_questions:
    - Kavrama değişti mi, kaç km'de?
    - Trafikte titreme/'şanzıman ısındı' uyarısı oldu mu?
    - TCU yazılımı güncellendi mi?
    - DPF temizlendi/değişti mi, EGR?
    - Günlük kullanım şehir mi otoyol mu?
    - Zincir sesi var mı, değişti mi?
    near_term_costs:
    - {item: Kuru DCT kavrama, cost_tl: [45000, 140000], when: titreme ya da aşınma sınırdaysa}
    - {item: DPF temizliği, cost_tl: [8500, 12500], when: doluluk yüksekse}
    - {item: VGT turbo, cost_tl: [25000, 70000], when: yokuşta güç kesmesi varsa}
```

### P-C45. i30_16_crdi_dct

```yaml
# P-C45
ops:
- op: patch_family
  family: i30_16_crdi_dct
  set:
    chronic_issues:
    - 'Kuru 7DCT: trafikte kavrama titremesi/aşınması 100-180 bin km (özel 45-80, yetkili 90-140 bin TL; düşük güven).'
    - DCT aktüatörleri ve çift kütleli volan (15-70 bin TL).
    - 'U2 1.6 CRDi: zincir uzaması (20-50 bin), VGT turbo yapışması (25-70 bin), EGR/DPF (DPF temizlik 8,5-12,5 bin TL).'
    checklist:
    - 'Soğukken ve 15-20 dk trafikten sonra 1. ve geri viteste yokuş kalkışı: titreme, gecikme ya da ''şanzıman ısındı'' uyarısı yok'
    - GDS ile kavrama aşınması ve temas noktası (aktüatör çubuğu fabrikada 71,5-72,5 mm; kısaldıkça aşınmış)
    - TCU yazılımı güncel mi
    - OBD'de DPF doluluğu ve rejenerasyon sıklığı; soğukta zincir sesi yok
- op: set_extension
  path: knowledge.i30_16_crdi_dct
  value:
    kb_keys:
    - hyundai-kia/diesel/1.6-crdi-dct7/2015-2021
    seller_questions:
    - Kavrama değişti mi, kaç km'de?
    - Trafikte titreme/'şanzıman ısındı' uyarısı oldu mu?
    - TCU yazılımı güncellendi mi?
    - DPF temizlendi/değişti mi, EGR?
    - Günlük kullanım şehir mi otoyol mu?
    - Zincir sesi var mı, değişti mi?
    near_term_costs:
    - {item: Kuru DCT kavrama, cost_tl: [45000, 140000], when: titreme ya da aşınma sınırdaysa}
    - {item: DPF temizliği, cost_tl: [8500, 12500], when: doluluk yüksekse}
    - {item: VGT turbo, cost_tl: [25000, 70000], when: yokuşta güç kesmesi varsa}
```

### P-C46. golf_7

```yaml
# P-C46
ops:
- op: patch_family
  family: golf_7
  set:
    chronic_issues:
    - 'Kuru DSG (DQ200): debriyaj aşınması/kalkış titremesi; 150 hp ve 1.6 TDI''da, dur-kalkta daha hızlı (özel 25-45 bin, yetkili 70-100 bin TL).'
    - 'Mekatronik akümülatör çatlağı (Ekim 2008-Kasım 2014 üretimi mekatronik): VW kampanyası 35E5 ücretsiz; P17BF/P189C.'
    - 'Mekatronik kart/solenoid/pompa: PRNDS yanıp söner, 3. viteste kalır (kart 14-30 bin, ünite 50-65 bin; yetkili 110-150 bin TL).'
    - Yüksek km'de 6./geri vites çatalı ve çift kütleli volan (15-30 bin TL).
    - 'EA211 (BMT/ACT, 1.0/1.5 TSI): triger + devirdaim kayışı 120 bin km (VW TR planı; özel 15-25, yetkili 30-45 bin TL); devirdaim/termostat gövdesi sızıntısı (12-25 bin TL).'
    - '1.6 TDI: şehir içinde DPF/EGR (DPF temizlik 6-12 bin, değişim 30-140 bin TL; EGR 12-50 bin).'
    checklist:
    - 'Soğuk motorla 3-4 dur-kalk: ilk kalkış, geri vites, 1->2 yumuşak; hafif ''kuru kavrama'' hissi normal, titreme/vuruntu değil'
    - 'VCDS/OBDeleven adres 02: kayıtlı kod yok (P17BF, P189C, P189A/B, P072C/D); kavrama adaptasyonu'
    - 150 bin km üstü ve debriyaj faturası yoksa 25-45 bin TL 'yakın masraf'
    - 2013-2014 araçta mekatronik kampanyası 35E5 kaydı
    - '''Yarı otomatik'' yazan VW = DSG (robotize değil); GTI/2.0 (ıslak DQ250) listede yok'
- op: set_extension
  path: knowledge.golf_7
  value:
    kb_keys:
    - volkswagen/golf/mk7/1.2-1.4-tsi-ea211-dsg/2013-2018
    - volkswagen/golf/mk7.5/1.0-1.5-tsi-dsg/2017-2020
    - volkswagen/golf/mk7/1.6-tdi-dsg/2013-2020
    seller_questions:
    - DSG debriyajı veya mekatroniği hiç değişti mi? Kaç km'de, faturası var mı?
    - Triger kayışı (120 bin km) değişti mi, fatura var mı?
    - Motor kodu nedir (ruhsat/etiket, ilk 3 harf)?
    - Filo/kiralık çıkışı mı, kaç sahipli?
    - Yazılım (chip) veya şanzıman yazılımı değişikliği var mı?
    - Şanzıman uyarı lambası yandı mı, hiç çekici ile servise gitti mi?
    - 2013–2014 araçsa mekatronik (akümülatör) kampanyası 35E5 yapıldı mı?
    near_term_costs:
    - {item: DSG debriyajı (DQ200), cost_tl: [25000, 45000], when: 150 bin km üstü ve faturası yoksa; volan +15-25 bin}
    - {item: Mekatronik kart onarımı, cost_tl: [14000, 30000], when: PRNDS yanıp sönüyorsa}
    - {item: Triger + devirdaim kayışı (EA211), cost_tl: [15000, 45000], when: 120 bin km}
    - {item: DPF temizliği (dizel), cost_tl: [6000, 12000], when: 'şehir içi kullanım, kurum yükü yüksekse'}
```

### P-C47. jetta_a6

```yaml
# P-C47
ops:
- op: patch_family
  family: jetta_a6
  set:
    chronic_issues:
    - 'Kuru DSG (DQ200): debriyaj aşınması/kalkış titremesi; 150 hp ve 1.6 TDI''da, dur-kalkta daha hızlı (özel 25-45 bin, yetkili 70-100 bin TL).'
    - 'Mekatronik akümülatör çatlağı (Ekim 2008-Kasım 2014 üretimi mekatronik): VW kampanyası 35E5 ücretsiz; P17BF/P189C.'
    - 'Mekatronik kart/solenoid/pompa: PRNDS yanıp söner, 3. viteste kalır (kart 14-30 bin, ünite 50-65 bin; yetkili 110-150 bin TL).'
    - Yüksek km'de 6./geri vites çatalı ve çift kütleli volan (15-30 bin TL).
    - 'BMT''siz 1.2 TSI 105 / 1.4 TSI 122 (MY<=2014, CBZ/CAX) zincirli EA111: soğukta 2-5 sn şıkırtı = zincir (25-45 bin TL).'
    - '1.6 TDI EA189 (2015''e kadar): emisyon güncellemesi (Türkiye''de 323.977 araç geri çağrıldı).'
    checklist:
    - 'Soğuk motorla 3-4 dur-kalk: ilk kalkış, geri vites, 1->2 yumuşak; hafif ''kuru kavrama'' hissi normal, titreme/vuruntu değil'
    - 'VCDS/OBDeleven adres 02: kayıtlı kod yok (P17BF, P189C, P189A/B, P072C/D); kavrama adaptasyonu'
    - 150 bin km üstü ve debriyaj faturası yoksa 25-45 bin TL 'yakın masraf'
    - 2013-2014 araçta mekatronik kampanyası 35E5 kaydı
    - 'Motor kodu: CBZ/CAX = EA111 (zincir); CJZ/CZC/CZD/CMB = EA211 (kayış); 2015-16 ''BMT'' yazmıyorsa sor'
    - EA189 dizelde emisyon güncellemesi kaydı
- op: set_extension
  path: knowledge.jetta_a6
  value:
    kb_keys:
    - volkswagen/jetta/a6/1.2-1.4-tsi-bmt-ea211-dsg/2014-2017
    - volkswagen/jetta/a6/1.2-tsi-105-1.4-tsi-122-ea111-dsg/2011-2015
    - volkswagen/jetta/a6/1.6-tdi-ea189-dsg/2011-2015
    seller_questions:
    - DSG debriyajı veya mekatroniği hiç değişti mi? Kaç km'de, faturası var mı?
    - Triger kayışı (120 bin km) değişti mi, fatura var mı?
    - Motor kodu nedir (ruhsat/etiket, ilk 3 harf)?
    - Filo/kiralık çıkışı mı, kaç sahipli?
    - Yazılım (chip) veya şanzıman yazılımı değişikliği var mı?
    - Şanzıman uyarı lambası yandı mı, hiç çekici ile servise gitti mi?
    - 2013–2014 araçsa mekatronik (akümülatör) kampanyası 35E5 yapıldı mı?
    near_term_costs:
    - {item: DSG debriyajı (DQ200), cost_tl: [25000, 45000], when: 150 bin km üstü ve faturası yoksa; volan +15-25 bin}
    - {item: Mekatronik kart onarımı, cost_tl: [14000, 30000], when: PRNDS yanıp sönüyorsa}
    - {item: Triger + devirdaim kayışı (EA211), cost_tl: [15000, 45000], when: 120 bin km}
    - {item: EA111 zincir seti, cost_tl: [25000, 45000], when: soğukta şıkırtı varsa}
    - {item: DPF temizliği (dizel), cost_tl: [6000, 12000], when: 'şehir içi kullanım, kurum yükü yüksekse'}
```

### P-C48. octavia_a7

```yaml
# P-C48
ops:
- op: patch_family
  family: octavia_a7
  set:
    chronic_issues:
    - 'Kuru DSG (DQ200): debriyaj aşınması/kalkış titremesi; 150 hp ve 1.6 TDI''da, dur-kalkta daha hızlı (özel 25-45 bin, yetkili 70-100 bin TL).'
    - 'Mekatronik akümülatör çatlağı (Ekim 2008-Kasım 2014 üretimi mekatronik): VW kampanyası 35E5 ücretsiz; P17BF/P189C.'
    - 'Mekatronik kart/solenoid/pompa: PRNDS yanıp söner, 3. viteste kalır (kart 14-30 bin, ünite 50-65 bin; yetkili 110-150 bin TL).'
    - Yüksek km'de 6./geri vites çatalı ve çift kütleli volan (15-30 bin TL).
    - 'EA211 (BMT/ACT, 1.0/1.5 TSI): triger + devirdaim kayışı 120 bin km (VW TR planı; özel 15-25, yetkili 30-45 bin TL); devirdaim/termostat gövdesi sızıntısı (12-25 bin TL).'
    - '1.6 TDI: şehir içinde DPF/EGR (DPF temizlik 6-12 bin, değişim 30-140 bin TL; EGR 12-50 bin).'
    - Filo çıkışı çok (Optimal/Ambition), km yüksek.
    checklist:
    - 'Soğuk motorla 3-4 dur-kalk: ilk kalkış, geri vites, 1->2 yumuşak; hafif ''kuru kavrama'' hissi normal, titreme/vuruntu değil'
    - 'VCDS/OBDeleven adres 02: kayıtlı kod yok (P17BF, P189C, P189A/B, P072C/D); kavrama adaptasyonu'
    - 150 bin km üstü ve debriyaj faturası yoksa 25-45 bin TL 'yakın masraf'
    - 2013-2014 araçta mekatronik kampanyası 35E5 kaydı
    - Filo/kiralık geçmişi ve km uyumu
- op: set_extension
  path: knowledge.octavia_a7
  value:
    kb_keys:
    - skoda/octavia/a7/1.6-tdi-dsg/2013-2019
    - skoda/octavia/a7/1.0-1.2-1.4-1.5-tsi-dsg/2014-2019
    seller_questions:
    - DSG debriyajı veya mekatroniği hiç değişti mi? Kaç km'de, faturası var mı?
    - Triger kayışı (120 bin km) değişti mi, fatura var mı?
    - Motor kodu nedir (ruhsat/etiket, ilk 3 harf)?
    - Filo/kiralık çıkışı mı, kaç sahipli?
    - Yazılım (chip) veya şanzıman yazılımı değişikliği var mı?
    - Şanzıman uyarı lambası yandı mı, hiç çekici ile servise gitti mi?
    - DPF veya EGR temizlendi/iptal edildi mi?
    near_term_costs:
    - {item: DSG debriyajı (DQ200), cost_tl: [25000, 45000], when: 150 bin km üstü ve faturası yoksa; volan +15-25 bin}
    - {item: Mekatronik kart onarımı, cost_tl: [14000, 30000], when: PRNDS yanıp sönüyorsa}
    - {item: Triger + devirdaim kayışı (EA211), cost_tl: [15000, 45000], when: 120 bin km}
    - {item: DPF temizliği (dizel), cost_tl: [6000, 12000], when: 'şehir içi kullanım, kurum yükü yüksekse'}
```

### P-C49. polo_6c

```yaml
# P-C49
ops:
- op: patch_family
  family: polo_6c
  set:
    chronic_issues:
    - 'Kuru DSG (DQ200): debriyaj aşınması/kalkış titremesi; 150 hp ve 1.6 TDI''da, dur-kalkta daha hızlı (özel 25-45 bin, yetkili 70-100 bin TL).'
    - 'Mekatronik akümülatör çatlağı (Ekim 2008-Kasım 2014 üretimi mekatronik): VW kampanyası 35E5 ücretsiz; P17BF/P189C.'
    - 'Mekatronik kart/solenoid/pompa: PRNDS yanıp söner, 3. viteste kalır (kart 14-30 bin, ünite 50-65 bin; yetkili 110-150 bin TL).'
    - Yüksek km'de 6./geri vites çatalı ve çift kütleli volan (15-30 bin TL).
    - '1.2 TSI BMT 90 (EA211); 1.4 TDI 3 silindir: DPF/EGR.'
    - TSB'de 'TIPTRONIC' yazan Polo 6C = DSG.
    checklist:
    - 'Soğuk motorla 3-4 dur-kalk: ilk kalkış, geri vites, 1->2 yumuşak; hafif ''kuru kavrama'' hissi normal, titreme/vuruntu değil'
    - 'VCDS/OBDeleven adres 02: kayıtlı kod yok (P17BF, P189C, P189A/B, P072C/D); kavrama adaptasyonu'
    - 150 bin km üstü ve debriyaj faturası yoksa 25-45 bin TL 'yakın masraf'
    - 2013-2014 araçta mekatronik kampanyası 35E5 kaydı
- op: set_extension
  path: knowledge.polo_6c
  value:
    kb_keys:
    - volkswagen/polo/6c/1.2-tsi-bmt-1.4-tdi-dsg/2014-2017
    seller_questions:
    - DSG debriyajı veya mekatroniği hiç değişti mi? Kaç km'de, faturası var mı?
    - Triger kayışı (120 bin km) değişti mi, fatura var mı?
    - Motor kodu nedir (ruhsat/etiket, ilk 3 harf)?
    - Filo/kiralık çıkışı mı, kaç sahipli?
    - Yazılım (chip) veya şanzıman yazılımı değişikliği var mı?
    - Şanzıman uyarı lambası yandı mı, hiç çekici ile servise gitti mi?
    - DPF veya EGR temizlendi/iptal edildi mi?
    near_term_costs:
    - {item: DSG debriyajı (DQ200), cost_tl: [25000, 45000], when: 150 bin km üstü ve faturası yoksa; volan +15-25 bin}
    - {item: Mekatronik kart onarımı, cost_tl: [14000, 30000], when: PRNDS yanıp sönüyorsa}
    - {item: Triger + devirdaim kayışı (EA211), cost_tl: [15000, 45000], when: 120 bin km}
    - {item: DPF temizliği (dizel), cost_tl: [6000, 12000], when: 'şehir içi kullanım, kurum yükü yüksekse'}
```

### P-C50. polo_aw

```yaml
# P-C50
ops:
- op: patch_family
  family: polo_aw
  set:
    chronic_issues:
    - 'Kuru DSG (DQ200): debriyaj aşınması/kalkış titremesi; 150 hp ve 1.6 TDI''da, dur-kalkta daha hızlı (özel 25-45 bin, yetkili 70-100 bin TL).'
    - 'Mekatronik kart/solenoid/pompa: PRNDS yanıp söner, 3. viteste kalır (kart 14-30 bin, ünite 50-65 bin; yetkili 110-150 bin TL).'
    - Yüksek km'de 6./geri vites çatalı ve çift kütleli volan (15-30 bin TL).
    - '1.0 TSI 95 sağlam (EA211); 1.6 TDI SCR: AdBlue/DPF.'
    - 2018 arka sol kemer tokası geri çağırması (ücretsiz).
    checklist:
    - 'Soğuk motorla 3-4 dur-kalk: ilk kalkış, geri vites, 1->2 yumuşak; hafif ''kuru kavrama'' hissi normal, titreme/vuruntu değil'
    - 'VCDS/OBDeleven adres 02: kayıtlı kod yok (P17BF, P189C, P189A/B, P072C/D); kavrama adaptasyonu'
    - 150 bin km üstü ve debriyaj faturası yoksa 25-45 bin TL 'yakın masraf'
- op: set_extension
  path: knowledge.polo_aw
  value:
    kb_keys:
    - volkswagen/polo/aw/1.0-tsi-95-dsg/2017-2022
    - volkswagen/polo/aw/1.6-tdi-95-scr-dsg/2018-2020
    seller_questions:
    - DSG debriyajı veya mekatroniği hiç değişti mi? Kaç km'de, faturası var mı?
    - Triger kayışı (120 bin km) değişti mi, fatura var mı?
    - Motor kodu nedir (ruhsat/etiket, ilk 3 harf)?
    - Filo/kiralık çıkışı mı, kaç sahipli?
    - Yazılım (chip) veya şanzıman yazılımı değişikliği var mı?
    - Şanzıman uyarı lambası yandı mı, hiç çekici ile servise gitti mi?
    - 2018 modelse arka kemer tokası kampanyası yapıldı mı?
    near_term_costs:
    - {item: DSG debriyajı (DQ200), cost_tl: [25000, 45000], when: 150 bin km üstü ve faturası yoksa; volan +15-25 bin}
    - {item: Mekatronik kart onarımı, cost_tl: [14000, 30000], when: PRNDS yanıp sönüyorsa}
    - {item: Triger + devirdaim kayışı (EA211), cost_tl: [15000, 45000], when: 120 bin km}
    - {item: DPF temizliği (dizel), cost_tl: [6000, 12000], when: 'şehir içi kullanım, kurum yükü yüksekse'}
```

### P-C51. leon_mk3

```yaml
# P-C51
ops:
- op: patch_family
  family: leon_mk3
  set:
    chronic_issues:
    - 'Kuru DSG (DQ200): debriyaj aşınması/kalkış titremesi; 150 hp ve 1.6 TDI''da, dur-kalkta daha hızlı (özel 25-45 bin, yetkili 70-100 bin TL).'
    - 'Mekatronik akümülatör çatlağı (Ekim 2008-Kasım 2014 üretimi mekatronik): VW kampanyası 35E5 ücretsiz; P17BF/P189C.'
    - 'Mekatronik kart/solenoid/pompa: PRNDS yanıp söner, 3. viteste kalır (kart 14-30 bin, ünite 50-65 bin; yetkili 110-150 bin TL).'
    - Yüksek km'de 6./geri vites çatalı ve çift kütleli volan (15-30 bin TL).
    - 'EA211 (BMT/ACT, 1.0/1.5 TSI): triger + devirdaim kayışı 120 bin km (VW TR planı; özel 15-25, yetkili 30-45 bin TL); devirdaim/termostat gövdesi sızıntısı (12-25 bin TL).'
    - '1.6 TDI: şehir içinde DPF/EGR (DPF temizlik 6-12 bin, değişim 30-140 bin TL; EGR 12-50 bin).'
    - FR donanımlar sert kullanılmış/yazılımlı (chip) olabilir.
    checklist:
    - 'Soğuk motorla 3-4 dur-kalk: ilk kalkış, geri vites, 1->2 yumuşak; hafif ''kuru kavrama'' hissi normal, titreme/vuruntu değil'
    - 'VCDS/OBDeleven adres 02: kayıtlı kod yok (P17BF, P189C, P189A/B, P072C/D); kavrama adaptasyonu'
    - 150 bin km üstü ve debriyaj faturası yoksa 25-45 bin TL 'yakın masraf'
    - 2013-2014 araçta mekatronik kampanyası 35E5 kaydı
    - Yazılım (chip) kontrolü
- op: set_extension
  path: knowledge.leon_mk3
  value:
    kb_keys:
    - seat/leon/mk3/1.0-1.2-1.4-1.5-tsi-dsg/2013-2020
    - seat/leon/mk3/1.6-tdi-dsg/2013-2020
    seller_questions:
    - DSG debriyajı veya mekatroniği hiç değişti mi? Kaç km'de, faturası var mı?
    - Triger kayışı (120 bin km) değişti mi, fatura var mı?
    - Motor kodu nedir (ruhsat/etiket, ilk 3 harf)?
    - Filo/kiralık çıkışı mı, kaç sahipli?
    - Yazılım (chip) veya şanzıman yazılımı değişikliği var mı?
    - Şanzıman uyarı lambası yandı mı, hiç çekici ile servise gitti mi?
    - 2013–2014 araçsa mekatronik (akümülatör) kampanyası 35E5 yapıldı mı?
    near_term_costs:
    - {item: DSG debriyajı (DQ200), cost_tl: [25000, 45000], when: 150 bin km üstü ve faturası yoksa; volan +15-25 bin}
    - {item: Mekatronik kart onarımı, cost_tl: [14000, 30000], when: PRNDS yanıp sönüyorsa}
    - {item: Triger + devirdaim kayışı (EA211), cost_tl: [15000, 45000], when: 120 bin km}
    - {item: DPF temizliği (dizel), cost_tl: [6000, 12000], when: 'şehir içi kullanım, kurum yükü yüksekse'}
```

### P-C52. scala

```yaml
# P-C52
ops:
- op: patch_family
  family: scala
  set:
    chronic_issues:
    - 'Kuru DSG (DQ200): debriyaj aşınması/kalkış titremesi; 150 hp ve 1.6 TDI''da, dur-kalkta daha hızlı (özel 25-45 bin, yetkili 70-100 bin TL).'
    - 'Mekatronik kart/solenoid/pompa: PRNDS yanıp söner, 3. viteste kalır (kart 14-30 bin, ünite 50-65 bin; yetkili 110-150 bin TL).'
    - Yüksek km'de 6./geri vites çatalı ve çift kütleli volan (15-30 bin TL).
    - '1.0 TSI 110/115 (Polo AW ile aynı EA211); 1.6 TDI SCR: AdBlue/DPF.'
    checklist:
    - 'Soğuk motorla 3-4 dur-kalk: ilk kalkış, geri vites, 1->2 yumuşak; hafif ''kuru kavrama'' hissi normal, titreme/vuruntu değil'
    - 'VCDS/OBDeleven adres 02: kayıtlı kod yok (P17BF, P189C, P189A/B, P072C/D); kavrama adaptasyonu'
    - 150 bin km üstü ve debriyaj faturası yoksa 25-45 bin TL 'yakın masraf'
- op: set_extension
  path: knowledge.scala
  value:
    kb_keys:
    - skoda/scala/1/1.0-tsi-dsg/2020-2022
    seller_questions:
    - DSG debriyajı veya mekatroniği hiç değişti mi? Kaç km'de, faturası var mı?
    - Triger kayışı (120 bin km) değişti mi, fatura var mı?
    - Motor kodu nedir (ruhsat/etiket, ilk 3 harf)?
    - Filo/kiralık çıkışı mı, kaç sahipli?
    - Yazılım (chip) veya şanzıman yazılımı değişikliği var mı?
    - Şanzıman uyarı lambası yandı mı, hiç çekici ile servise gitti mi?
    - Yetkili servis bakımlı mı, garanti uzatma var mı?
    near_term_costs:
    - {item: DSG debriyajı (DQ200), cost_tl: [25000, 45000], when: 150 bin km üstü ve faturası yoksa; volan +15-25 bin}
    - {item: Mekatronik kart onarımı, cost_tl: [14000, 30000], when: PRNDS yanıp sönüyorsa}
    - {item: Triger + devirdaim kayışı (EA211), cost_tl: [15000, 45000], when: 120 bin km}
    - {item: DPF temizliği (dizel), cost_tl: [6000, 12000], when: 'şehir içi kullanım, kurum yükü yüksekse'}
```

### P-C53. ibiza_6f

```yaml
# P-C53
ops:
- op: patch_family
  family: ibiza_6f
  set:
    chronic_issues:
    - 'Kuru DSG (DQ200): debriyaj aşınması/kalkış titremesi; 150 hp ve 1.6 TDI''da, dur-kalkta daha hızlı (özel 25-45 bin, yetkili 70-100 bin TL).'
    - 'Mekatronik kart/solenoid/pompa: PRNDS yanıp söner, 3. viteste kalır (kart 14-30 bin, ünite 50-65 bin; yetkili 110-150 bin TL).'
    - Yüksek km'de 6./geri vites çatalı ve çift kütleli volan (15-30 bin TL).
    - 1.0 EcoTSI 110/115 (EA211).
    checklist:
    - 'Soğuk motorla 3-4 dur-kalk: ilk kalkış, geri vites, 1->2 yumuşak; hafif ''kuru kavrama'' hissi normal, titreme/vuruntu değil'
    - 'VCDS/OBDeleven adres 02: kayıtlı kod yok (P17BF, P189C, P189A/B, P072C/D); kavrama adaptasyonu'
    - 150 bin km üstü ve debriyaj faturası yoksa 25-45 bin TL 'yakın masraf'
    - Yazılım (chip) kontrolü
- op: set_extension
  path: knowledge.ibiza_6f
  value:
    kb_keys:
    - volkswagen/polo/aw/1.0-tsi-95-dsg/2017-2022
    kb_note: Ayrı bilgi notu yok; DQ200 ve 1.0 TSI notları Polo AW ile aynı (vw-suzuki-nissan.json).
    seller_questions:
    - DSG debriyajı veya mekatroniği hiç değişti mi? Kaç km'de, faturası var mı?
    - Triger kayışı (120 bin km) değişti mi, fatura var mı?
    - Motor kodu nedir (ruhsat/etiket, ilk 3 harf)?
    - Filo/kiralık çıkışı mı, kaç sahipli?
    - Yazılım (chip) veya şanzıman yazılımı değişikliği var mı?
    - Şanzıman uyarı lambası yandı mı, hiç çekici ile servise gitti mi?
    - 2018 modelse arka kemer tokası kampanyası yapıldı mı?
    near_term_costs:
    - {item: DSG debriyajı (DQ200), cost_tl: [25000, 45000], when: 150 bin km üstü ve faturası yoksa; volan +15-25 bin}
    - {item: Mekatronik kart onarımı, cost_tl: [14000, 30000], when: PRNDS yanıp sönüyorsa}
    - {item: Triger + devirdaim kayışı (EA211), cost_tl: [15000, 45000], when: 120 bin km}
```

### P-C54. arona

```yaml
# P-C54
ops:
- op: patch_family
  family: arona
  set:
    chronic_issues:
    - 'Kuru DSG (DQ200): debriyaj aşınması/kalkış titremesi; 150 hp ve 1.6 TDI''da, dur-kalkta daha hızlı (özel 25-45 bin, yetkili 70-100 bin TL).'
    - 'Mekatronik kart/solenoid/pompa: PRNDS yanıp söner, 3. viteste kalır (kart 14-30 bin, ünite 50-65 bin; yetkili 110-150 bin TL).'
    - Yüksek km'de 6./geri vites çatalı ve çift kütleli volan (15-30 bin TL).
    - '1.0 EcoTSI 110/115 (EA211); 1.6 TDI: DPF/EGR.'
    checklist:
    - 'Soğuk motorla 3-4 dur-kalk: ilk kalkış, geri vites, 1->2 yumuşak; hafif ''kuru kavrama'' hissi normal, titreme/vuruntu değil'
    - 'VCDS/OBDeleven adres 02: kayıtlı kod yok (P17BF, P189C, P189A/B, P072C/D); kavrama adaptasyonu'
    - 150 bin km üstü ve debriyaj faturası yoksa 25-45 bin TL 'yakın masraf'
    - Yazılım (chip) kontrolü
- op: set_extension
  path: knowledge.arona
  value:
    kb_keys:
    - volkswagen/polo/aw/1.0-tsi-95-dsg/2017-2022
    kb_note: Ayrı bilgi notu yok; DQ200 ve 1.0 TSI notları Polo AW ile aynı (vw-suzuki-nissan.json).
    seller_questions:
    - DSG debriyajı veya mekatroniği hiç değişti mi? Kaç km'de, faturası var mı?
    - Triger kayışı (120 bin km) değişti mi, fatura var mı?
    - Motor kodu nedir (ruhsat/etiket, ilk 3 harf)?
    - Filo/kiralık çıkışı mı, kaç sahipli?
    - Yazılım (chip) veya şanzıman yazılımı değişikliği var mı?
    - Şanzıman uyarı lambası yandı mı, hiç çekici ile servise gitti mi?
    - 2018 modelse arka kemer tokası kampanyası yapıldı mı?
    near_term_costs:
    - {item: DSG debriyajı (DQ200), cost_tl: [25000, 45000], when: 150 bin km üstü ve faturası yoksa; volan +15-25 bin}
    - {item: Mekatronik kart onarımı, cost_tl: [14000, 30000], when: PRNDS yanıp sönüyorsa}
    - {item: Triger + devirdaim kayışı (EA211), cost_tl: [15000, 45000], when: 120 bin km}
    - {item: DPF temizliği (dizel), cost_tl: [6000, 12000], when: 'şehir içi kullanım, kurum yükü yüksekse'}
```

### P-C55. rapid

```yaml
# P-C55
ops:
- op: patch_family
  family: rapid
  set:
    chronic_issues:
    - 'Kuru DSG (DQ200): debriyaj aşınması/kalkış titremesi; 150 hp ve 1.6 TDI''da, dur-kalkta daha hızlı (özel 25-45 bin, yetkili 70-100 bin TL).'
    - 'Mekatronik akümülatör çatlağı (Ekim 2008-Kasım 2014 üretimi mekatronik): VW kampanyası 35E5 ücretsiz; P17BF/P189C.'
    - 'Mekatronik kart/solenoid/pompa: PRNDS yanıp söner, 3. viteste kalır (kart 14-30 bin, ünite 50-65 bin; yetkili 110-150 bin TL).'
    - Yüksek km'de 6./geri vites çatalı ve çift kütleli volan (15-30 bin TL).
    - 2013-14 1.2 TSI 86/105 zincirli EA111 (orta güven); 1.4 TDI 3 silindir titreşim/enjektör (düşük güven).
    checklist:
    - 'Soğuk motorla 3-4 dur-kalk: ilk kalkış, geri vites, 1->2 yumuşak; hafif ''kuru kavrama'' hissi normal, titreme/vuruntu değil'
    - 'VCDS/OBDeleven adres 02: kayıtlı kod yok (P17BF, P189C, P189A/B, P072C/D); kavrama adaptasyonu'
    - 150 bin km üstü ve debriyaj faturası yoksa 25-45 bin TL 'yakın masraf'
    - 2013-2014 araçta mekatronik kampanyası 35E5 kaydı
    - Motor kodu (CBZ = EA111 zincir)
- op: set_extension
  path: knowledge.rapid
  value:
    kb_keys:
    - volkswagen/golf/mk7/1.2-1.4-tsi-ea211-dsg/2013-2018
    kb_note: Ayrı bilgi notu yok; DQ200 notları Golf 7 ile aynı (vw-suzuki-nissan.json).
    seller_questions:
    - DSG debriyajı veya mekatroniği hiç değişti mi? Kaç km'de, faturası var mı?
    - Triger kayışı (120 bin km) değişti mi, fatura var mı?
    - Motor kodu nedir (ruhsat/etiket, ilk 3 harf)?
    - Filo/kiralık çıkışı mı, kaç sahipli?
    - Yazılım (chip) veya şanzıman yazılımı değişikliği var mı?
    - Şanzıman uyarı lambası yandı mı, hiç çekici ile servise gitti mi?
    - 2013–2014 araçsa mekatronik (akümülatör) kampanyası 35E5 yapıldı mı?
    near_term_costs:
    - {item: DSG debriyajı (DQ200), cost_tl: [25000, 45000], when: 150 bin km üstü ve faturası yoksa; volan +15-25 bin}
    - {item: Mekatronik kart onarımı, cost_tl: [14000, 30000], when: PRNDS yanıp sönüyorsa}
    - {item: Triger + devirdaim kayışı (EA211), cost_tl: [15000, 45000], when: 120 bin km}
    - {item: DPF temizliği (dizel), cost_tl: [6000, 12000], when: 'şehir içi kullanım, kurum yükü yüksekse'}
```

### P-C56. fabia_3

```yaml
# P-C56
ops:
- op: patch_family
  family: fabia_3
  set:
    chronic_issues:
    - 'Kuru DSG (DQ200): debriyaj aşınması/kalkış titremesi; 150 hp ve 1.6 TDI''da, dur-kalkta daha hızlı (özel 25-45 bin, yetkili 70-100 bin TL).'
    - 'Mekatronik kart/solenoid/pompa: PRNDS yanıp söner, 3. viteste kalır (kart 14-30 bin, ünite 50-65 bin; yetkili 110-150 bin TL).'
    - Yüksek km'de 6./geri vites çatalı ve çift kütleli volan (15-30 bin TL).
    - '1.0/1.2 TSI (EA211); 1.4 TDI 3 silindir: DPF/EGR.'
    checklist:
    - 'Soğuk motorla 3-4 dur-kalk: ilk kalkış, geri vites, 1->2 yumuşak; hafif ''kuru kavrama'' hissi normal, titreme/vuruntu değil'
    - 'VCDS/OBDeleven adres 02: kayıtlı kod yok (P17BF, P189C, P189A/B, P072C/D); kavrama adaptasyonu'
    - 150 bin km üstü ve debriyaj faturası yoksa 25-45 bin TL 'yakın masraf'
- op: set_extension
  path: knowledge.fabia_3
  value:
    kb_keys:
    - volkswagen/polo/6c/1.2-tsi-bmt-1.4-tdi-dsg/2014-2017
    kb_note: Ayrı bilgi notu yok; DQ200 notları Polo 6C ile aynı (vw-suzuki-nissan.json).
    seller_questions:
    - DSG debriyajı veya mekatroniği hiç değişti mi? Kaç km'de, faturası var mı?
    - Triger kayışı (120 bin km) değişti mi, fatura var mı?
    - Motor kodu nedir (ruhsat/etiket, ilk 3 harf)?
    - Filo/kiralık çıkışı mı, kaç sahipli?
    - Yazılım (chip) veya şanzıman yazılımı değişikliği var mı?
    - Şanzıman uyarı lambası yandı mı, hiç çekici ile servise gitti mi?
    - DPF veya EGR temizlendi/iptal edildi mi?
    near_term_costs:
    - {item: DSG debriyajı (DQ200), cost_tl: [25000, 45000], when: 150 bin km üstü ve faturası yoksa; volan +15-25 bin}
    - {item: Mekatronik kart onarımı, cost_tl: [14000, 30000], when: PRNDS yanıp sönüyorsa}
    - {item: Triger + devirdaim kayışı (EA211), cost_tl: [15000, 45000], when: 120 bin km}
    - {item: DPF temizliği (dizel), cost_tl: [6000, 12000], when: 'şehir içi kullanım, kurum yükü yüksekse'}
```

### P-C57. vitara_ly

```yaml
# P-C57
ops:
- op: patch_family
  family: vitara_ly
  set:
    chronic_issues:
    - '1.6 VVT ve 1.4 Boosterjet zincirli, 6 ileri tork konvertör (tedarikçi teyitsiz): grubun en sağlamı.'
    - 1.6'da yüksek km'de yağ eksiltme; 1.4'te kısa yolda yağa yakıt karışması.
    - 1->2 geçiş sarsıntısı (yazılımla düzelir); radar fren desteğinin yanlış uyarısı.
    - 1.6 DDiS 'AT' = kuru TCSS çift kavrama (ayrı varyant, P-B12).
    checklist:
    - Soğukken P-R-D vuruntusuz; AllGrip modları
    - Arka diferansiyelde sızıntı yok; ön radar bölgesi onarımsız
    - Şanzıman yağı 60-80 bin km faturası
    - 'Geri çağırmalar (UK): 01-05/2015 hız sabitleyici yazılımı; 10-12/2015 arka aks cıvataları'
    - 'Fiyat: ilanlar kaskonun %25-40 üstü; 1,15 M''ye inen temiz Vitara nadir'
- op: set_extension
  path: knowledge.vitara_ly
  value:
    kb_keys:
    - suzuki/vitara/ly/1.6-vvt-6at/2015-2018
    - suzuki/vitara/ly/1.4-boosterjet-6at/2016-2020
    - suzuki/vitara/ly/1.6-ddis-tcss/2016-2018
    seller_questions:
    - Motor 1.6 mı 1.4 Boosterjet mi, 4x4 (AllGrip) mı? Benzinli, değil mi?
    - Şanzıman yağı hiç değişti mi?
    - Yağ kaç km'de bir değişiyor, araç kısa yolda mı kullanıldı?
    - 2015 üretimse kampanyalar (aks cıvatası, hız sabitleyici yazılımı) yapıldı mı?
    - AllGrip/arka diferansiyel bakımı yapıldı mı?
    - Radar fren uyarısı veya elektrik arızası oldu mu?
    - DPF veya EGR temizlendi/iptal edildi mi?
    near_term_costs:
    - {item: Şanzıman yağı, cost_tl: [6000, 16000], when: 60-80 bin km}
    - {item: Periyodik bakım (yetkili), cost_tl: [10000, 15000], when: yılda bir}
```

### P-C58. qashqai_j11

```yaml
# P-C58
ops:
- op: patch_family
  family: qashqai_j11
  set:
    chronic_issues:
    - 'X-Tronic CVT: 120-160 bin km sonrası kayma/titreme/uğultu, ısınınca güç kesme (revizyon 100-180 bin TL).'
    - '1.2 DIG-T (H5Ft): aşırı yağ yakma, zincir ve motor arızası (motor üretimi 10/2012-06/2016; 120-250 bin TL).'
    - '1.6 dCi: DPF/EGR (yakın masraf).'
    - Zayıf akü (start-stop, e-el freni), kabine/park sensörüne su; 4x4'te geri vitesten atma.
    checklist:
    - 'Nissan teşhis: ''CVTF DETERIORATION DATE'' sayacı (km değil; 210.000''e yakın = yağ çok gecikmiş)'
    - CVT yağı (yalnız NS-3) 60 bin km faturası
    - 20-60 km/s hafif gazda titreme yok; uzun yokuşta güç kesmiyor
    - '1.2 DIG-T: yağ ekleme kayıtları, soğukta zincir sesi'
    - Akü testi; halı altında nem
    - '''MC QASHQAI'' = makyajlı (2017-18); ''1.2 TURBO'' = 1.2 DIG-T'
- op: set_extension
  path: knowledge.qashqai_j11
  value:
    kb_keys:
    - nissan/qashqai/j11/1.2-dig-t-xtronic/2014-2018
    - nissan/qashqai/j11/1.6-dci-xtronic/2014-2018
    seller_questions:
    - Motor hangisi (1.2 DIG-T / 1.6 dCi / 1.3 DIG-T / 1.5 dCi) ve üretim ayı?
    - 'Şanzıman yağı (CVT: NS-3) en son ne zaman değişti, faturası var mı?'
    - Şanzıman titreme veya güç kesme nedeniyle servise gitti mi?
    - Akü değişti mi, araç hiç içeri su aldı mı?
    - Kaç sahipli, filo/kiralık çıkışı mı?
    - 1.000 km'de ne kadar yağ eksiltiyor? Zincir veya piston/segman işlemi yapıldı mı?
    - DPF veya EGR temizlendi/iptal edildi mi?
    near_term_costs:
    - {item: CVT yağı (NS-3), cost_tl: [8000, 22000], when: 60 bin km ya da faturası yoksa}
    - {item: CVT revizyonu, cost_tl: [100000, 180000], when: titreme/güç kesme varsa (risk)}
    - {item: DPF temizliği (1.6 dCi), cost_tl: [6000, 12000], when: kurum yükü yüksekse}
```

## D. Not models.yaml (other owners)

- **Rules (owner C) / uzman.md (owner E):** P1 cars with a dry dual clutch (Megane 1.5 dCi 110 EDC, Egea 1.6 Multijet 130 DCT, Egea Cross DCT): no ALINIR without a clutch-wear / DCT-scan printout; otherwise ARA. Keeps the plan's P1 while handling C01.
- **uzman.md / F6 model research (owner E):** load the matching `models_kb.json` variant (issues with cost ranges and confidence, checks with 'normal', seller questions, recall lookup URL). Treat `confidence: düşük` costs as 'teklif alın'. Toyota hybrids: Hibrit Sistem Kontrolü report, OBD block-voltage spread (0.1-0.2 V normal, >0.3 V weak, >0.5 V battery cost), Garanti ON / battery-cover rules; i20 BC3/Bayon built 01.04.2021-03.12.2022: ask for recall 51DT07; Egea hybrid built 18.11.2022-12.05.2023: ask for the 48V recall; Qashqai CVT: ask for the CVTF DETERIORATION DATE counter.
- **keywords.yaml (owner A), low priority:** Renault 'ECO 100' (Clio/Taliant) and Dacia 'Eco-G' are factory LPG; they are manual (F3 rejects them anyway), 'ECO-G' is already an LPG token.
- **kasko_ratio_prior.yaml (owner B):** observed corporate ask/kasko: Corolla Hybrid 0.74-0.91; non-hybrid Toyota 1.1-1.5 (Corolla 1.5: 1.06-1.19 at low km, ~0.9 at high km); C-HR ~0.98-1.05; Clio X-Tronic 0.95-1.04; Megane 1.3 TCe 0.88-1.08; Blue dCi 0.84-1.11; Taliant 0.92-1.05; Sandero CVT 0.95-1.07; Egea DCT 2022 >100k km 0.82-0.92; Egea E-torQ ~1.0-1.1 (2016 high-km ~0.86-0.95); Vitara 1.25-1.40; VW group 0.85-1.15; Scala 0.83-1.0; Qashqai diesel 0.85-0.95. Corporate prices include a warranty premium. Exclude TSB rows 2019 YARIS 1.5 HYBRID SPIRIT (1.471M) and 2020 YARIS 1.5 DREAM X-PACK MULTIDRIVE S (1.049M) as outliers.
- **Valuation costs (owner B) and spec §6.5:** use `models_kb.json` → `satin_alma.cost_model` (noter 0.002×max(price, kasko) + fixed; trafik Konya December cap by step; GÖS deducted from the seller; muayene; PTT km query).
- **Corporate fetchers:** do not crawl otonomi.com (its robots.txt blocks Claude agents; see consistency C20). models.yaml `price_hints` that cite otonomi stay as reference only.

## E. Families without a knowledge note (P-C99)

No group file covers: `arona`, `astra_j_at`, `astra_k_at`, `c3_aircross_bluehdi`, `c4_b7_bluehdi`, `c4_cactus_bluehdi`, `clio6`, `fabia_3`, `focus_4_at`, `ibiza_6f`, `mokka_x_at`, `opel_crossland_15d`, `peugeot_2008_mk1_bluehdi`, `peugeot_208_mk2_bluehdi`, `peugeot_308_t9_bluehdi`, `rapid`. Ibiza, Arona, Rapid and Fabia got DQ200 content in section C by powertrain. The PSA/Opel BlueHDi EAT6/EAT8, Opel Astra/Mokka and Ford Focus 4 families (plan: Dikkat) keep their current lines until a research task covers them; `clio6` is P4 (out of band).

