# Financial Statement Parser

A local command-line tool that turns brokerage activity statements into auditable transaction CSVs and summaries.

## Supported inputs

- Interactive Brokers (IBKR) Activity Statement CSVs and text-based PDFs
- Questrade Activities CSVs and text-based historical statement PDFs
- BMO transaction CSVs in the supported export format

The parser can process multiple files and accounts in a batch. It previews results and reports unsupported or malformed rows before export. Not every activity or statement layout is supported; scanned PDFs requiring OCR are not supported.

## Installation

Requires Python 3.9 or later. From the project root:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

On Windows, activate the environment with `.venv\Scripts\activate` instead.

## Usage

Import a single statement, multiple statements, or a folder of reports:

```sh
python -m financial_csv_parser path/to/statement.csv
python -m financial_csv_parser path/to/statement.csv path/to/statement.pdf
python -m financial_csv_parser path/to/reports --output-dir path/to/output
```

Quote paths containing spaces. Folder scans recursively include CSV and PDF files. Review the preview and enter `y` to export. If a file fails, the program asks separately whether to export the successfully parsed files.

The default output directory is `data/`. Use `--yes` to skip the normal confirmation, or `--overwrite` to replace affected output files rather than append. **Overwrite can discard existing transactions.** Run `python -m financial_csv_parser --help` for all options.

## Results and limitations

The output contains a CSV per symbol and an account-level CSV for activity without a symbol. Accounts are kept separate. Symbol transactions are ordered chronologically, with summaries for buy/sell activity excluding DRIP, dividends, interest, fees, and reported withholding taxes, separated by currency.

Possible duplicates, including CSV/PDF overlaps, are flagged rather than automatically removed; they can still affect summaries. Review warnings and source records before relying on totals. Eligible BMO trade amounts are calculated estimates, reported separately; the broker total is preserved and commission estimation is not yet implemented.

Reported taxes are not tax liability calculations. Currency conversion, capital gains, cost basis, and investment performance are not calculated. This tool is not tax or investment advice.

See the [user manual](docs/USER_MANUAL.md) for detailed usage and troubleshooting.

## Tests

```sh
python -m unittest discover -s tests
```

## Privacy

Statements and exported CSVs can contain sensitive financial information. Keep them out of commits and review `git status` before publishing. The default `data/` output directory is ignored, but other input and output directories are not automatically ignored.
