# Financial CSV Parser — MVP Product Design

## Purpose

Help investors turn brokerage activity CSVs into clear, auditable transaction records and summaries. The MVP focuses on the Interactive Brokers Activity Statement CSV format, while keeping the normalized data model suitable for adding institutions later.

## Main functions

1. **Import** — Accept a CSV file and identify or ask the user to select its supported format.
2. **Parse and normalize** — Convert supported rows into a consistent transaction record while retaining original values and source-row references.
3. **Validate** — Check required fields and report malformed or unsupported rows with actionable details. Show a preview before export.
4. **Preserve transaction history** — Keep all parsed transactions, including DRIP-related operations, and flag possible duplicates for review.
5. **Summarize and export** — Create one CSV per symbol, listing all its transactions with relevant fields: date, type, quantity, price, trade amount, currency, fees, description, and source reference. Keep fees and dividends in separate fields and summary totals; do not add them to or subtract them from trade amounts. Append clearly labeled summaries for buy/sell activity (excluding DRIP-related operations), dividends, and fees. Keep totals separate by currency.
6. **Retain account-level activity** — Export transactions without a symbol, such as deposits and withdrawals, to a separate account-level CSV rather than dropping them.

## MVP boundaries

Support basic importing, parsing, validation, transaction listing, and CSV export for the chosen IB format. Do not provide currency conversion, tax calculations, cost-basis or investment-performance analysis, or broad multi-institution support initially; these can be added later.
