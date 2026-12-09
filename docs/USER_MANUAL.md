# Financial Statement Parser: User Manual

## What it does

The parser processes brokerage statements locally, previews transactions and validation issues, and exports transaction CSVs and summaries. It supports:

- Interactive Brokers (IBKR) Activity Statement CSVs and text-based PDFs.
- Questrade Activities CSVs and text-based historical statement PDFs.
- BMO transaction CSVs with the filter line and column headers from the supported export format.

Not every activity or statement layout is supported. Review the validation details: unsupported or malformed rows may be omitted. Scanned PDFs requiring OCR are not supported.

## Installation

Install Python 3.9 or later. From the project root, create a virtual environment and install the project and its dependencies:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

On Windows, activate the environment with `.venv\Scripts\activate` instead. Repeat the activation step when opening a new terminal. To see the available options:

```sh
python -m financial_csv_parser --help
```

## Import statements

From the project root, import one report:

```sh
python -m financial_csv_parser path/to/statement.csv
```

Import multiple files, including CSVs and PDFs, or scan a folder recursively:

```sh
python -m financial_csv_parser path/to/statement.csv path/to/statement.pdf
python -m financial_csv_parser path/to/reports
```

Quote paths containing spaces. Folder scans include CSV and PDF files in subfolders, so keep unrelated or previously exported CSVs outside the input folder. The parser detects each file's format automatically.

The preview shows per-file results, transaction and issue counts, duplicate counts, the first ten transactions, and validation details. Enter `y` or `yes` to export; any other response cancels. A row needing review may have been skipped or may be a valid transaction with a warning, so read its message and check the source.

If a file cannot be parsed, the program lists the failure and asks separately whether to export transactions from the successfully parsed files. This confirmation is required even with `--yes`. A file with row-level issues is not necessarily a failed file.

## Output options

By default, output goes to `data/` relative to the current working directory. To choose another directory:

```sh
python -m financial_csv_parser path/to/reports --output-dir path/to/output
```

Use `--yes` to skip the normal confirmation when no files fail. Use `--overwrite` to replace the affected destination files instead of appending to them:

```sh
python -m financial_csv_parser path/to/statement.csv --output-dir path/to/output --yes
python -m financial_csv_parser path/to/statement.csv --output-dir path/to/output --overwrite
```

`--overwrite` can discard existing transactions in affected files; back up output first. It does not clear unrelated files in the output directory.

## Reading the exports

The program creates one CSV per symbol and an `account_level.csv` for transactions without a symbol. Broker and account identities are kept separate. Depending on existing output and the accounts imported, files may be directly under the output directory or in broker/account subdirectories with opaque identifiers. The program prints the paths it updates.

Symbol transactions are sorted oldest first. Rows with equal dates or timestamps retain their order; records without a usable date appear last. Exported fields include the broker and account, transaction values, source reference, original values, and duplicate flag. Summary rows are identified by `record_kind` and `summary_label`.

Summaries show buy and sell activity excluding DRIP transactions, with separate DRIP activity rows, plus dividends, interest, fees, and reported withholding taxes. Questrade CSV DRIP amounts are net and include fees; do not add those fees again when reconciling cash flow. Interest is summarized in the relevant symbol or account-level file. Calculated and broker-reported trade amounts have separate summary rows. Totals are separated by currency, and tax totals by year. Taxes are amounts reported by the broker, **not tax owed**. No currency conversion, capital gains, cost basis, or investment performance is calculated.

For BMO trades and reinvestments, the reported total remains in `original_values`. Where a CAD or USD price and an explicitly supported share or ETF description establish the units, gross is estimated from quantity times price. The exact `NVDA` / `NVIDIA` / `USD` identity is also recognized as shares. Other ordinary alphabetic tickers are assumed to be share-priced when the description lacks units; the preview warns for each assumption. Check these against the source: a ticker does not prove instrument type or multiplier, and an incorrect assumption also affects commission estimates and summaries. Obvious derivatives, debt, and preferred shares are excluded. When the total has a valid sign and matching currency, commission is estimated as total minus gross; positive differences are ambiguous and left blank. The preview and `trade_amount_calculated` and `fees_calculated` columns identify estimates, and estimated commissions are summarized separately from reported fees. Estimates can differ from broker values due to price precision or rounding; a zero estimate does not prove that no fee was charged. Unknown amounts and fees remain blank with a review warning. Reimporting a matching old source row upgrades its previously unknown estimates without duplicating it.

Adjacent matching BMO trade rows with both zero and nonzero totals may share a combined total. Their commissions remain unknown rather than being assigned to one row; check the source statement. Estimated-commission summaries say when BMO trade fees are incomplete. Reimporting the same unchanged source removes a previously calculated fee that is no longer reliable.

BMO symbol files include separate buy and sell summary rows for available trade amounts, grouped by currency and labeled as reported or calculated estimates. DRIP trades appear in their own activity rows. Rows with unknown trade amounts do not contribute to these totals, so the summaries may be incomplete. Estimated commissions appear separately under `Estimated commissions`.

Each symbol file ends with net cash-flow summaries by currency. They include represented DRIP cash movements and identify estimates, incomplete values, and possible duplicates; check the description and import warnings for limitations. Unknown currencies make every currency summary incomplete. Questrade CSV reinvestments use their net amount without adding the fee a second time. These totals cover imported records only, are not profit or loss, and do not value shares still held.

## Duplicates and review

By default, imports append to existing output and recalculate summaries. A repeated transaction is removed automatically only when its matching transaction fields, known broker/account, source-document fingerprint, and source reference confirm the same source row. Records with unknown account identity are not automatically deduplicated. IBKR activity rows from different statement files are also merged when every transaction field and the original statement row are identical, which handles overlapping statement periods; each earlier row absorbs at most one later row, so genuinely repeated fills remain.

Possible duplicates, including potential CSV/PDF overlaps, are flagged rather than automatically removed. Detection is not guaranteed to find every overlap; retained duplicates are included in summaries. Check flagged records and their sources before relying on totals. Keep original statements and review or reconcile output separately; the CLI does not offer an interactive duplicate-resolution editor.

Questrade security IDs may be matched to trade symbols when an unambiguous match exists within an import. Unmatched or ambiguous IDs can remain separate in the output.

Verified historical FB and META shares are routed to `META.csv` per broker/account while retaining each transaction's original symbol. Tickers outside the supported dates, ambiguous instruments, or rows without sufficient identity evidence remain in `FB-unverified.csv` or `META-unverified.csv` and are reported for review. Existing `FB.csv` reports are never merged automatically; use a fresh output directory and reimport statements, or review and explicitly migrate one report:

```sh
python -m financial_csv_parser --migrate-fb path/to/FB.csv
```

The command previews the resulting rows and always requires confirmation. It refuses unknown or mixed identities and retains the old file as `FB.csv.backup`. If migration is interrupted, imports are blocked by `FB.csv.migration-pending`; inspect the backup and destination, restore or complete the migration manually as appropriate, then remove the marker after review.

## Troubleshooting

- **Unsupported format or unexpected headers:** Check that the input is one of the supported brokerage export formats and has not been edited.
- **PDF dependency missing:** Activate the virtual environment and run `python -m pip install -e .` with the same Python interpreter used to run the CLI.
- **No valid transactions:** Check the per-file errors and validation details; a report may contain only unsupported rows or an unsupported layout.
- **Cannot append because account identity differs or is unknown:** Preserve the existing files and use a separate `--output-dir`. Review the output before using `--overwrite`.
- **Unexpected or invalid output format:** Use a fresh output directory rather than replacing or editing existing records blindly.

Statements and exported CSVs contain sensitive financial information. Store them securely and review them before sharing.
