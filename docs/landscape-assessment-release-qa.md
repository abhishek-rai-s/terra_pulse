# Landscape assessment release QA

## Automated acceptance

Run:

```powershell
.\scripts\run-tests.ps1
```

Focused report tests:

```powershell
$env:PYTHONPATH="$PWD\backend"   # run from the project folder
.venv\Scripts\python.exe -m pytest backend/tests/test_report.py -q

cd frontend
npm test -- --run src/summary-report.test.tsx
```

Automated coverage:

- Ten named AOI edge cases: reference, very small, large rural, coastal, hill, wells inside, cloudy gaps, missing climate, strong land-cover change, and state boundary.
- Prohibited report language and untraced priority checks.
- Rule-supported integrated assessment and sector priority rows.
- DQ-02, DQ-03, DQ-04, DQ-05, DQ-06, and terrain NoData checks.
- PDF download flow.

## PDF and browser acceptance

For the reference AOI and each edge AOI:

1. Export PDF through Chromium and through the browser print fallback.
2. Confirm A4 size and 20 mm page margins.
3. Confirm cover, executive summary, thematic chapters, integrated assessment, priorities, annex, and footer page numbering.
4. Confirm no heading is isolated at a page break.
5. Confirm tables and figures do not split across pages.
6. Confirm maps use 16:9 presentation where available and chart panels remain fixed-aspect.
7. Confirm HTML and PDF show the same sections, findings, evidence labels, confidence, and priority rows.
8. Confirm unavailable maps and source metadata do not leave placeholder text.
9. Confirm no risk labels, causation wording, endpoint trend claims, groundwater percentages, or raw field names appear.

## Reviewer comprehension test

Ask three reviewers to state:

1. The three main findings.
2. The principal evidence limitations.
3. The next action they would recommend for validation.

Release target: at least 4 of 5 reviewer outcomes are successful.

## Open implementation decisions

- Agreed DQ tolerance values beyond the existing 20-point coverage, 4-season, 3-well, and 50% defaults.
- Fixed-well groundwater comparison availability.
- Whether a per-pixel land-cover change raster can be persisted for LUC-04 location statements.
- Availability and approval of administrative boundaries below subdistrict.
- Which Sankey interactions remain in the annex versus the public report.
- Bundled fonts for deterministic PDF rendering.
