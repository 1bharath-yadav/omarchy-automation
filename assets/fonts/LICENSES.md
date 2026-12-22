# Vendored Single-Line SVG Font Licenses

All bundled fonts in `assets/fonts/` are licensed under the **SIL Open Font License (OFL)**.

| File | Font Name | Upstream Source | License |
| --- | --- | --- | --- |
| `ReliefSingleLineSVG-Regular.svg` | Relief SingleLine SVG | https://github.com/isdaT-type/Relief-SingleLine (`fonts/open_svg/`) | SIL OFL 1.1 |
| `EMSReadability.svg` | EMS Readability | https://gitlab.com/oskay/svg-fonts (`fonts/EMS/`) | SIL OFL 1.1 |
| `EMSAllure.svg` | EMS Allure | https://gitlab.com/oskay/svg-fonts (`fonts/EMS/`) | SIL OFL 1.1 |

Notes:
- `ReliefSingleLineSVG-Regular.svg` omits `horiz-adv-x` on all-vertical glyphs (`I`, `|`, etc., upstream Issue #6). `scripts/annotate_handwrite.py` falls back to the parent `<font horiz-adv-x="280">` default advance width.
- Derived from open-source designs by isdaT (Élisa Garzelli, Noëlie Dayma, François Chastanet) and Windell H. Oskay / Sheldon B. Michaels (Evil Mad Scientist Laboratories).
