# Financial CSV Parser — MVP Technical Design

## Recommended stack

- **Python** for quick iteration and its data-processing ecosystem.
- Python's **`argparse`**, **`csv`**, **`decimal`**, and date-handling modules for a dependency-free command-line interface, CSV processing, and precise financial values.
- Python dataclasses and explicit validation for normalized transaction records.
- **`unittest`** for parser, validation, summary, and export tests.

Start without a database or hosted services. Processing files locally keeps the MVP simple and avoids uploading financial data. Add SQLite later if persistent import history becomes a requirement.

## Processing flow

1. Accept a CSV path and detect the supported Interactive Brokers Activity Statement CSV format.
2. Parse rows with an IB-specific parser into a shared transaction model. Retain original values and source-row references.
3. Validate records and report malformed or unsupported rows with actionable details. Flag possible duplicates in the input preview.
4. Show a preview and validation results before export.
5. Append transactions to one CSV per symbol and a separate account-level CSV for transactions without a symbol. Deduplicate transaction rows and recalculate the summaries.

Keep the broker-specific parser separate from the normalized model, summary calculations, and CSV exporter. Future institution formats can then supply their own parsers without changing the rest of the flow.

The MVP recognizes the `Trades`, `Deposits & Withdrawals`, `Dividends`, `Withholding Tax`, `Commission Adjustments`, and `Details of Fees And Charges` sections of an IBKR Activity Statement. Known summary/report sections are ignored; unrecognized data rows are reported as unsupported and not imported. Aggregate `Commissions` in the fee-details section are omitted when per-trade commission values are available, preventing double counting. Transaction `Code` values are retained in the original row data; code `R` marks a dividend-reinvestment (DRIP) trade.

Run the CLI from the repository root with `python -m financial_csv_parser path/to/statement.csv`. It previews parsed rows and asks for confirmation before writing CSV files to `data/`. Use `--output-dir PATH` to choose another destination, `--yes` to skip confirmation, and `--overwrite` to replace rather than append to existing output files. The implementation uses Python's standard library so local parsing requires no third-party packages; tests run with `python -m unittest discover -s tests`.

For each destination file, load existing transaction rows and ignore prior summary rows. Append incoming records, then deduplicate by date, type, symbol, quantity, price, trade amount, currency, fees, fee currency, and description; numeric values compare numerically. Keep the first occurrence and its source reference. Rebuild summaries from the resulting transaction list, and write through a temporary file before replacing the destination.

For symbol files, sort the deduplicated transactions chronologically, oldest first, using the transaction timestamp when available and the date otherwise. Use a stable sort so equal dates or timestamps retain their order in the combined list: existing rows first, followed by incoming rows in source order. Do not invent a time for date-only records.

## Financial data and summaries

Use `Decimal`, not floating-point values, for quantities, prices, amounts, and fees. Preserve all transactions, including DRIP-related operations. Summaries should:

- Exclude DRIP-related operations from buy/sell activity summaries.
- Report dividends and fees separately without adding them to or subtracting them from trade amounts.
- Report source-recorded taxes, such as dividend withholding tax, separately from dividends and fees in each symbol file, grouped by the transaction's tax year and currency. Keep tax transactions without a symbol in the account-level file rather than attributing them to a stock.
- Keep totals separate by currency; do not perform currency conversion.

The tax summary reports source amounts, not tax liability. The MVP does not calculate tax owed, capital gains, cost basis, or investment performance.

## Testing priorities

Use representative IB CSV fixtures to test parsing and source references, malformed and unsupported rows, duplicate flags, DRIP handling, per-currency summaries, and symbol and account-level exports.
Also test repeated exports, duplicate removal across and within imports, summary refresh, the default `data/` directory, and explicit overwrite behavior.
Test tax summaries across years and currencies, including tax rows without a symbol, and chronological ordering across appended imports, including equal timestamps and date-only entries.

## Alternative: Go

Go is a good choice if distributing a single executable becomes the main priority. Python is the recommended starting point for faster iteration; a Go implementation would need a decimal arithmetic library and could otherwise follow the same architecture.
