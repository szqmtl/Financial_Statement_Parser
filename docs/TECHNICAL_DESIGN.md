# Financial CSV Parser — MVP Technical Design

## Recommended stack

- **Python** for quick iteration and its data-processing ecosystem.
- Python's **`argparse`**, **`csv`**, **`decimal`**, and date-handling modules for a dependency-free command-line interface, CSV processing, and precise financial values.
- Python dataclasses and explicit validation for normalized transaction records.
- **pdfplumber** for local, position-aware extraction from text-based IBKR and Questrade statement PDFs.
- **`unittest`** for parser, validation, summary, and export tests.

Start without a database or hosted services. Processing files locally keeps the MVP simple and avoids uploading financial data. Add SQLite later if persistent import history becomes a requirement.

## Processing flow

1. Accept one or more CSV or PDF paths, or a folder of reports, and identify each file's supported format from its content; reject or ask the user to select a format when detection is inconclusive.
2. Parse files sequentially with the appropriate broker- and format-specific parser into a shared transaction model. Retain original values and source-row or PDF page references.
3. Validate records and report malformed or unsupported rows and file failures with actionable, per-file details. Flag possible duplicates across the batch and existing output in the preview.
4. Show a combined preview and per-file validation results before export. If any file fails, require the user to explicitly choose whether to export successfully parsed files; otherwise leave output unchanged.
5. Append transactions to one CSV per symbol and a separate account-level CSV for transactions without a symbol. Keep broker/account identities isolated, deduplicate confirmed transaction rows, and recalculate the summaries.

Keep the broker-specific parser separate from the normalized model, summary calculations, and CSV exporter. Future institution formats can then supply their own parsers without changing the rest of the flow.

The MVP recognizes the `Trades`, `Deposits & Withdrawals`, `Dividends`, `Withholding Tax`, `Commission Adjustments`, and `Details of Fees And Charges` sections of an IBKR Activity Statement. Known summary/report sections are ignored; unrecognized data rows are reported as unsupported and not imported. Aggregate `Commissions` in the fee-details section are omitted when per-trade commission values are available, preventing double counting. Transaction `Code` values are retained in the original row data; code `R` marks a dividend-reinvestment (DRIP) trade.

For text-based IBKR Activity Statement PDFs, use a separate parser with pdfplumber, identifying the statement and transaction sections from their content and extracting rows using their positions and headers. Map identifiable trades, dividends, withholding taxes, and deposits and withdrawals into the shared model, preserving currency, signs, source text, document fingerprint, page number, and stable row reference. Keep trade proceeds, fees, and taxes separate, and preserve DRIP indicators when explicitly available. Extract account identity only when reliable and apply the existing account-isolation rules. Ignore holdings and summary totals; report unsupported sections, layouts, malformed or ambiguous rows, and unextractable text instead of guessing. Process locally without OCR; verify layouts across statement years rather than assuming they are identical.

For BMO transaction CSVs, detect the format by its filter metadata line followed by the expected column headers, then use a separate parser. Read account number per row, retaining broker/account identity, the original row, source-document fingerprint, and source-row reference. Use transaction date for ordering and preserve settlement date; parse amounts and quantities as `Decimal`. Map recognizable buys, sells, dividends, reinvestments, and reported non-resident taxes only when their meaning is clear, and mark confirmed reinvestments as DRIP. Route symbol-less activities to the account-level file; flag ambiguous or unsupported activities for review. Ignore recognized separator rows, not transaction rows. Preserve price and total currencies separately in the original values and do not infer missing currencies or convert between them.

The sample has no separate commission column, and trade totals often differ from quantity times price. Preserve the reported total and its currency in the original values; do not use the total as a fee-free trade amount. Apply the missing-amount estimate only when its requirements below are met; otherwise leave the trade amount and fees unset and report it for review.

### BMO commission estimate

The user confirmed that, for these BMO trades, the difference between total and gross reflects trading commissions. For an eligible trade with a calculated signed gross amount and a valid signed `Total Amount` in the same known currency, estimate the signed commission as `Total Amount - gross` using `Decimal`. A zero difference is a zero estimate, not proof that no fee was charged; source price precision and rounding may affect the result. Preserve the original total and currency. Never replace a broker-reported fee; leave the fee unknown and report it for review when inputs, currency, instrument units, signs, or the result are ambiguous. Do not convert currencies.

Mark estimated commissions explicitly in the preview and `fees_calculated` export column, and summarize them separately from broker-reported fees by currency. A positive difference is ambiguous and remains unset. Keep commissions separate from gross trade amounts. Reimport of a matching source row updates a previously unknown fee without duplicating that row, while preserving account isolation and the existing duplicate safeguards.

Adjacent same-account, same-symbol and same-side BMO trades with matching trade and settlement dates, currency, and description may represent multiple fills sharing a total when some totals are zero and others nonzero. Their order identity and fee allocation are not confirmed by the export, so suppress their estimated commissions and warn for review rather than attribute the combined total to one fill. Mark estimated-commission summaries as incomplete when BMO trade fees are unknown. Reimport removes a stale calculated BMO fee only for the same known source row with unchanged original values and matching remaining transaction fields; reported fees are never replaced.

For BMO trades and reinvestments, the normalized currency describes the reported price currency; it remains empty when that currency is absent. For supported cash activities, it describes the total currency. The parser also recognizes clearly signed interest, foreign exchange, contributions, withdrawals, and certain charges; activities or signs whose meanings are uncertain are reported rather than inferred.

For Questrade Activities CSVs, use a separate parser and validate the expected headers, including transaction and settlement dates, action, activity type, symbol, amounts, currency, and account information. Use `Transaction Date` for chronological ordering and retain `Settlement Date` and the original row for audit. Parse the observed 12-hour timestamps without inventing a timezone. Map confirmed trades using `Gross Amount` as the trade amount and `Commission` separately; preserve `Net Amount` in the original values. Map confirmed dividends, fees, taxes, and reinvestments to the shared model; mark confirmed DRIP records so they are excluded from buy/sell summaries. Validate the meaning and signs of activity fields before mapping them, and report unknown or ambiguous rows instead of guessing.

Questrade dividend, reinvestment, and agency processing fee rows can use internal security IDs rather than trade tickers. Within a single import and the same known account and currency, match recognized descriptions to trade descriptions by exact instrument name, ignoring case and whitespace. Replace the internal ID with the ticker only when the mapping is one-to-one; retain the original ID in the source row. Leave unmatched or ambiguous IDs unchanged and report ambiguous matches for review. Export to a fresh directory to consolidate files produced by earlier versions; existing files are not moved or deleted.

Represent `CIL` (cash in lieu), `MGR` (stock merger), and `REV` (reversal) as distinct corporate-action types, preserving their signed amounts, quantities, symbols, and descriptions where present. Do not treat them as ordinary buys or sells or automatically pair reversals with other records. Activities without a symbol go to the account-level file.

For Questrade historical statement PDFs, use a separate parser with pdfplumber to identify the transaction table and extract columns by position, including wrapped descriptions and tables spanning pages. Map transaction and settlement dates, activity type, symbol, quantity, price, gross amount, commission, net amount, and currency where unambiguous. Use gross amounts and separate commissions consistently with CSV imports; retain settlement dates, net amounts, and source text for audit. Preserve the document fingerprint, page number, and a stable row reference. Extract broker and account identity when reliably available, applying the existing account-isolation rules. Ignore holdings, opening and closing balances, and statement summary totals; report unsupported layouts, unextractable text, and ambiguous or malformed entries rather than guessing. Do not send statements to external services or use OCR in this scope.

Normalize positive PDF sell quantities to the shared model's negative-quantity convention while retaining the source-reported quantity in the original values.

Install the project and its PDF dependency in a virtual environment from the repository root:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

Run the CLI from the repository root with `python -m financial_csv_parser path/to/statement.csv`, multiple input paths, or a folder of reports. It previews parsed rows and asks for confirmation before writing CSV files to `data/`. If any file fails to parse, it lists the failures and requires a separate confirmation before exporting the successfully parsed files, even when `--yes` is supplied. Use `--output-dir PATH` to choose another destination, `--yes` to skip confirmation for a complete batch, and `--overwrite` to replace rather than append to existing output files. A single known broker/account keeps the symbol CSVs directly in the output directory; imports containing multiple identities are partitioned into stable, opaque broker/account subdirectories so different accounts are never combined. Existing CSV parsing uses Python's standard library; PDF support adds pdfplumber. Tests run with `python -m unittest discover -s tests`.

Batch import should retain the existing single-file workflow while accepting multiple paths or a folder. Process each discovered report independently so a failure does not hide results from other files. Present per-file failures alongside the combined preview; `--yes` must not silently approve a partial batch after a file failure. Continue to partition output by broker and account and flag possible cross-file and CSV/PDF overlaps for review.

For each destination file, load existing transaction rows and ignore prior summary rows. Append incoming records, then identify duplicate candidates using broker and account identity along with date, type, DRIP status, symbol, quantity, price, trade amount, currency, fees, fee currency, taxes, tax currency, and description; numeric values compare numerically. Preserve broker and account identity across exports so repeated imports can be compared. Never automatically deduplicate across brokers or accounts, or when either account identity is unknown, including legacy output without that information. A duplicate is confirmed only when its source-row reference and source-document fingerprint also match; matching transaction fields alone may describe distinct transactions, so retain and flag ambiguous matches for review. For confirmed duplicates, keep the first occurrence and its source reference. Rebuild summaries from the resulting transaction list, and write through a temporary file before replacing the destination.

PDF and CSV records for the same activity have different source references and fingerprints. Flag possible cross-format overlaps for review, but retain them rather than automatically merging them; summaries therefore include both until the overlap is resolved.

For symbol files, sort the deduplicated transactions chronologically, oldest first, using the transaction timestamp when available and the date otherwise. Use a stable sort so equal dates or timestamps retain their order in the combined list: existing rows first, followed by incoming rows in source order. Do not invent a time for date-only records.

### Symbol-change consolidation

Use an explicit FB-to-META mapping to route verified historical FB and META transactions for the same security to a single `META.csv` per broker and account. Preserve the original symbol and source reference on every transaction so the mapping is auditable. Do not infer identity from company name alone or merge ambiguous, reused, or unrelated tickers; report uncertain matches for review.

Route FB from 2012-05-18 through 2022-06-08, and META from 2022-06-09 onward, only in USD with a recognizable Facebook/Meta identity, the US30303M1027 security identifier, or an IBKR trade explicitly classified as stocks. Unsupported types, conflicting identifiers, asset classes, and instrument descriptions remain unverified. Unverified FB and META rows go to separately named `FB-unverified.csv` and `META-unverified.csv`, with import review issues.

Existing `FB.csv` files require an explicit, reviewable migration: inspect the destination and legacy records, preserve a backup, merge only verified matching securities within the same broker/account, apply the existing duplicate rules, and rebuild chronological ordering and summaries. Normal META exports are blocked while a matching legacy FB report exists. The migration requires confirmation even with `--yes`, moves the legacy file to `FB.csv.backup`, and uses a pending marker to block imports after interruption. A fresh output directory and reimporting source statements is an alternative.

## Financial data and summaries

Use `Decimal`, not floating-point values, for quantities, prices, amounts, and fees. Preserve all transactions, including DRIP-related operations. Summaries should:

- Exclude DRIP-related operations from buy/sell activity summaries.
- Show DRIP buy/sell amounts separately by currency and estimate status; identify Questrade CSV reinvestment amounts as net including fees.
- Report dividends and fees separately without adding them to or subtracting them from trade amounts.
- Report imported interest separately by currency in the relevant symbol or account-level file.
- Report source-recorded taxes, such as dividend withholding tax, separately from dividends and fees in each symbol file, grouped by the transaction's tax year and currency. Keep tax transactions without a symbol in the account-level file rather than attributing them to a stock.
- Keep totals separate by currency; do not perform currency conversion.

### Missing trade amount estimate

For a buy or sell with no verified gross trade amount, calculate `abs(quantity) * price` using `Decimal`, negative for a buy and positive for a sell. Require a nonzero valid quantity, a positive valid price, a known price currency, and a supported instrument for which quantity times price represents gross value without an additional multiplier or conversion. Never replace a verified broker-reported gross amount. If any requirement is unmet, leave the amount empty and report the reason for review.

The current estimate applies to BMO rows with CAD or USD price currency and descriptions ending in `COM`, `COMMON SHARE(S)`, `SHARE(S)`, `SHS`, or `ETF`. It also recognizes the exact identity `NVDA` / `NVIDIA` / `USD` as shares. For other unlabeled instruments, ordinary alphabetic tickers of one to six letters, optionally followed by a dot or hyphen and one to three letters, are assumed to be share-priced; each such estimate raises a review warning. This is not proof of instrument type or multiplier. Descriptions indicating derivatives, debt, or preferred shares and option-style symbols are excluded; other instruments remain unknown. Reimporting a previously exported unknown amount upgrades the existing row only when its known identity, source fingerprint and reference, and other transaction fields match.

Store and export an explicit calculated-amount indicator alongside the amount, preserve the original source values and currency, and show that the result is an estimate in the preview. Do not silently round; the estimate can differ from broker values because of source price precision, rounding, or instrument rules. Report calculated buy/sell totals separately from broker-reported totals, still grouped by currency and excluding DRIP; leave unknown amounts out of both. Keep fees separate, and do not infer a fee-free amount from an unverified BMO total.

BMO symbol files use the same summary rules: label available buy and sell totals as reported or calculated estimates, group by currency, and exclude DRIP and unknown amounts. Report estimated commissions in separate per-currency summary rows. Recalculate these summaries when records are appended or upgraded.

### Symbol net cash-flow summary

Append clearly labeled `Net cash flow` summary rows after the other summary rows in each symbol CSV, one per currency, scoped to that file's broker and account. This is a separate aggregate and does not alter existing trade, dividend, interest, fee, or tax summaries. Recalculate it from the merged transaction records on export, not from existing summary rows.

Sum signed buy and sell gross amounts, dividends, interest, fees, and reported taxes once each using `Decimal`, grouping each amount by its own currency without conversion. Exclude DRIP purchase amounts, but include their separately reported fees and taxes. Consequently, the summary is not actual cash flow. Avoid counting a net amount in addition to its gross and fee components; leave ambiguous activity out and flag it for review.

Identify any row that includes calculated amounts or fees as estimated. If relevant values or currencies are unknown, or activity cannot be safely classified, label affected totals as incomplete and report the limitation rather than treating missing values as zero. Flag potential duplicate records for review; retained duplicates affect totals. The summary covers imported records only and cannot establish that the account's history is complete. It is not realized or unrealized P&L, and does not include the value of shares still held.

The summary uses `trade_amount` for its value, with status in `summary_label` and details in `description`. Missing-currency components make every currency total incomplete; if no currency is known, an incomplete row has an empty currency and amount. Other unclassified activities are omitted and marked incomplete. Questrade CSV reinvestment purchases contain a net amount, which is excluded; their separately reported fee remains included. Skipped input rows cannot be assigned reliably to a symbol; review import warnings for omissions not reflected in the summary.

The tax summary reports source amounts, not tax liability. The MVP does not calculate tax owed, capital gains, cost basis, or investment performance.

## Testing priorities

Use representative IB CSV fixtures to test parsing and source references, malformed and unsupported rows, duplicate flags, DRIP handling, per-currency summaries, and symbol and account-level exports.
Also test repeated exports, duplicate removal across and within imports, summary refresh, the default `data/` directory, and explicit overwrite behavior.
Test tax summaries across years and currencies, including tax rows without a symbol, and chronological ordering across appended imports, including equal timestamps and date-only entries.
Use anonymized Questrade fixtures to test format detection, timestamps, gross and net amounts, commissions, dividends, taxes, DRIP, the three corporate-action codes, and unsupported or ambiguous activities. Test repeated imports and ensure transactions from different accounts or brokers, and legacy rows with unknown accounts, are not silently merged.
Use anonymized text-based PDF fixtures to test transaction extraction across pages, wrapped descriptions, multiple currencies, source references, and exclusion of holdings and summary rows. Test unsupported or scanned PDFs, ambiguous entries, repeated PDF imports, and flagged CSV/PDF overlaps without automatic removal.
Use anonymized IBKR PDF fixtures representing supported statement years to test format detection, trades, dividends, withholding taxes, account-level activity, currencies, source references, and exclusion of holdings and totals. Test changed layouts, unextractable text, repeated imports, and CSV/PDF overlap warnings without automatic removal.
Use anonymized BMO CSV fixtures to test metadata and header detection, separator rows, multiple accounts, transaction and settlement dates, trades with unverified totals, dividends, reinvestments, non-resident taxes, missing symbols and currencies, and ambiguous activities. Verify that unknown trade amounts do not affect buy/sell totals, accounts remain isolated in mixed-format batches, and repeated imports follow the existing duplicate rules.
Test estimate buy and sell signs, decimal precision, calculated labels and separate summaries, reported amounts remaining unchanged, unknown currency or instrument units, missing or invalid inputs, DRIP exclusion, and unchanged fees.
Test BMO commission estimates for buys and sells with and without a difference, decimal precision, estimated labels and separate fee summaries, currency mismatches, missing or invalid inputs, ambiguous signs, reported fees remaining unchanged, and repeat-import upgrades.
Test net cash flow for signed components and DRIP, multiple currencies and account isolation, estimated and missing values, ambiguous activities, retained duplicates, and summary refresh after repeated imports.
Test FB and META consolidation across imports and accounts, preservation of original symbols and source references, ambiguous or reused tickers, migration of existing reports, duplicate handling, and summary recalculation.
Test batch imports from multiple paths and a folder, mixed formats and accounts, cross-file duplicates, and a failed file. Verify that partial export requires an explicit decision, including with `--yes`, and that declining leaves output unchanged.

## Alternative: Go

Go is a good choice if distributing a single executable becomes the main priority. Python is the recommended starting point for faster iteration; a Go implementation would need a decimal arithmetic library and could otherwise follow the same architecture.
