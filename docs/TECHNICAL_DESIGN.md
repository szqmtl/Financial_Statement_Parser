# Financial CSV Parser — MVP Technical Design

## Recommended stack

- **Python** for quick iteration and its data-processing ecosystem.
- **Typer** for a local command-line interface.
- Python's **`csv`**, **`decimal`**, and date-handling modules for CSV processing and precise financial values.
- **Pydantic** for validating normalized transaction records.
- **pytest** for parser, validation, summary, and export tests.

Start without a database or hosted services. Processing files locally keeps the MVP simple and avoids uploading financial data. Add SQLite later if persistent import history becomes a requirement.

## Processing flow

1. Accept a CSV path and detect the supported Interactive Brokers format or ask the user to select it.
2. Parse rows with an IB-specific parser into a shared transaction model. Retain original values and source-row references.
3. Validate records and report malformed or unsupported rows with actionable details. Flag possible duplicates for review without removing them.
4. Show a preview and validation results before export.
5. Export one CSV per symbol and a separate account-level CSV for transactions without a symbol.

Keep the broker-specific parser separate from the normalized model, summary calculations, and CSV exporter. Future institution formats can then supply their own parsers without changing the rest of the flow.

## Financial data and summaries

Use `Decimal`, not floating-point values, for quantities, prices, amounts, and fees. Preserve all transactions, including DRIP-related operations. Summaries should:

- Exclude DRIP-related operations from buy/sell activity summaries.
- Report dividends and fees separately without adding them to or subtracting them from trade amounts.
- Keep totals separate by currency; do not perform currency conversion.

The MVP does not calculate taxes, cost basis, or investment performance.

## Testing priorities

Use representative IB CSV fixtures to test parsing and source references, malformed and unsupported rows, duplicate flags, DRIP handling, per-currency summaries, and symbol and account-level exports.

## Alternative: Go

Go is a good choice if distributing a single executable becomes the main priority. Python is the recommended starting point for faster iteration; a Go implementation would need a decimal arithmetic library and could otherwise follow the same architecture.
