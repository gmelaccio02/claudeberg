# LedgerLite v2.4.0

Release date: 2026-03-15

## Summary

LedgerLite v2.4.0 introduces stricter date parsing, flexible CSV exports, progress hooks for large ledger imports, and key accuracy fixes for tax rounding and timezone offsets. Minimum Python support has been raised to Python 3.10.

## Breaking Changes

- `parse_date(value, fmt)` now requires an explicit `fmt` argument rather than silently defaulting to `"%Y-%m-%d"`.
- Support for Python 3.8 and 3.9 has been removed; LedgerLite now requires Python 3.10 or newer.

## New Features

- `export_csv()` accepts an optional `delimiter` parameter (defaulting to `","`) to support semicolon or tab-delimited exports.
- `import_batch()` now supports an optional `on_progress(done, total)` callback so callers can report progress while ingesting large ledgers.

## Bug Fixes

- Resolved half-up currency rounding drift when calculating three-decimal tax rates.
- Fixed parsing errors on ledger timestamps containing negative UTC timezone offsets.

## Migration Guide

1. Upgrade your runtime environment to Python 3.10 or later before installing v2.4.0.
2. Search your codebase for single-argument `parse_date(s)` calls and replace them with either `parse_date(s, "%Y-%m-%d")` or the new `parse_iso_date(s)` helper.
3. Re-run ledger reconciliation tests if your workflows previously worked around three-decimal tax rounding differences.
