# Financial CSV Parser — MVP Product Design

## Purpose

Help investors turn brokerage activity CSVs into clear, auditable transaction records and summaries. The MVP focuses on the Interactive Brokers Activity Statement CSV format, while keeping the normalized data model suitable for adding institutions later.

## Main functions

1. **Import** — Accept a CSV file and identify or ask the user to select its supported format.
2. **Parse and normalize** — Convert supported rows into a consistent transaction record while retaining original values and source-row references.
3. **Validate** — Check required fields and report malformed or unsupported rows with actionable details. Show a preview before export.
4. **Preserve transaction history** — Keep all parsed transactions, including DRIP-related operations. When appending to an existing symbol file, remove duplicate records while retaining the first occurrence and its source reference.
5. **Summarize and export** — Write CSV files to `data/` by default, with one file per symbol and a separate account-level file. List transactions with relevant fields: date, type, quantity, price, trade amount, currency, fees, description, and source reference. Append new transactions to existing files, deduplicate the combined list, and recalculate summaries. Order stock transactions chronologically, oldest first; preserve their original order when their dates or timestamps are equal. Keep fees and dividends separate from trade amounts. Include clearly labeled summaries for buy/sell activity (excluding DRIP-related operations), dividends, fees, and reported taxes, with totals kept separate by currency. Group reported tax totals by tax year.
6. **Retain account-level activity** — Export transactions without a symbol, such as deposits and withdrawals, to a separate account-level CSV rather than dropping them.

## MVP boundaries

Support basic importing, parsing, validation, transaction listing, and CSV export for the chosen IB format. The tax summary covers taxes explicitly reported in the source, such as dividend withholding tax; it is not a calculation of tax owed. Do not provide currency conversion, tax-liability or capital-gains calculations, cost-basis or investment-performance analysis, or broad multi-institution support initially; these can be added later.
