import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from financial_csv_parser.parser import UnsupportedFormatError, parse_file


FIXTURE = """Statement,Header,Field Name,Field Value
Trades,Header,DataDiscriminator,Asset Category,Currency,Symbol,Date/Time,Quantity,T. Price,Proceeds,Comm/Fee,Code
Trades,Data,Order,Stocks,USD,ABC,"2024-01-02, 09:30:00",2,10,-20,-0.5,O
Trades,Data,Order,Stocks,USD,ABC,"2024-01-02, 09:30:00",2,10,-20,-0.5,O
Trades,Data,Order,Stocks,USD,ABC,"2024-01-02, 09:30:00",1,10,-10,-0.2,O;R
Trades,Data,Order,Stocks,USD,ABC,not-a-date,1,10,-10,-0.2,O
Deposits & Withdrawals,Header,Currency,Settle Date,Description,Amount
Deposits & Withdrawals,Data,USD,2024-01-03,Contribution,100
Dividends,Header,Currency,Date,Description,Amount
Dividends,Data,USD,2024-01-04,ABC(US0000000000) Cash Dividend,3
Dividends,Data,Total,,,,3
Withholding Tax,Header,Currency,Date,Description,Amount,Code
Withholding Tax,Data,USD,2024-01-04,ABC(US0000000000) Dividend Tax,-1,
Details of Fees And Charges,Header,Subtitle,Currency,Description,Amount
Details of Fees And Charges,Data,Transaction Charges,USD,Service Fee,-2
"""


class ParserTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.path = Path(self.temp_dir.name) / "statement.csv"
        self.path.write_text(FIXTURE, encoding="utf-8")

    def test_parses_transactions_preserves_rows_and_flags_duplicates_and_drips(self):
        result = parse_file(self.path)

        self.assertEqual(len(result.transactions), 7)
        trades = [item for item in result.transactions if item.type in {"buy", "sell"}]
        self.assertEqual([item.type for item in trades], ["buy", "buy", "buy"])
        self.assertTrue(all(item.possible_duplicate for item in trades[:2]))
        self.assertTrue(trades[2].is_drip)
        self.assertEqual(trades[0].source_reference, "statement.csv:3")
        if "values" not in trades[0].original_values:
            self.fail("original row values were not preserved")
        self.assertEqual(trades[0].original_values["values"][3], "ABC")
        self.assertEqual([issue.source_reference for issue in result.issues], ["statement.csv:6"])

    def test_parses_account_activity_and_symbol_from_event_description(self):
        result = parse_file(self.path)
        by_type = {item.type: item for item in result.transactions if item.type not in {"buy"}}

        self.assertEqual(by_type["deposit"].trade_amount, 100)
        self.assertEqual(by_type["dividend"].symbol, "ABC")
        self.assertEqual(by_type["withholding_tax"].symbol, "ABC")
        self.assertEqual(by_type["fee"].fees, -2)
        self.assertEqual(by_type["fee"].trade_amount, None)

    def test_rejects_non_activity_statement_csv(self):
        self.path.write_text("Date,Symbol,Quantity\n2024-01-01,ABC,1\n", encoding="utf-8")
        with self.assertRaises(UnsupportedFormatError):
            parse_file(self.path)

    def test_skips_ibkr_section_totals(self):
        result = parse_file(self.path)
        self.assertEqual(len(result.issues), 1)
        self.assertEqual(sum(item.type == "dividend" for item in result.transactions), 1)

    def test_reads_ibkr_commission_in_usd_and_reports_unknown_sections(self):
        self.path.write_text(
            'Statement,Header,Field Name,Field Value\n'
            'Trades,Header,DataDiscriminator,Asset Category,Currency,Symbol,Date/Time,'
            'Quantity,T. Price,,Proceeds,Comm in USD,,,Code\n'
            'Trades,Data,Order,Forex,CAD,USD.CAD,"2024-01-02, 09:30:00",1,1.3,,-1.3,'
            '-0.01,,,,\n'
            'Unrecognized Activity,Data,example row\n',
            encoding="utf-8",
        )
        result = parse_file(self.path)

        self.assertEqual(len(result.transactions), 1)
        self.assertEqual(result.transactions[0].fees, Decimal("-0.01"))
        self.assertEqual(result.transactions[0].fee_currency, "USD")
        self.assertEqual(result.issues[0].section, "Unrecognized Activity")
        self.assertIn("not imported", result.issues[0].message)

    def test_avoids_double_counting_aggregate_commissions(self):
        self.path.write_text(
            FIXTURE
            + "Details of Fees And Charges,Data,Transaction Charges,USD,Commissions,-2\n",
            encoding="utf-8",
        )
        result = parse_file(self.path)

        self.assertFalse(any(item.description == "Commissions" for item in result.transactions))
        self.assertTrue(any("aggregate commissions omitted" in item.message for item in result.issues))

    def test_keeps_unattributed_withholding_tax_in_account_activity(self):
        self.path.write_text(
            'Statement,Header,Field Name,Field Value\n'
            'Withholding Tax,Header,Currency,Date,Description,Amount,Code\n'
            'Withholding Tax,Data,USD,2024-06-30,Dividend Tax,-4.25,\n',
            encoding="utf-8",
        )
        result = parse_file(self.path)

        self.assertEqual(len(result.transactions), 1)
        tax = result.transactions[0]
        self.assertEqual(tax.type, "withholding_tax")
        self.assertEqual(tax.symbol, "")
        self.assertEqual(tax.taxes, Decimal("-4.25"))
        self.assertEqual(tax.tax_currency, "USD")

    def test_extracts_ibkr_account_identity_for_export_isolation(self):
        self.path.write_text(
            'Statement,Header,Field Name,Field Value\n'
            'Account Information,Header,Field Name,Field Value\n'
            'Account Information,Data,Account,TEST-ACCOUNT\n'
            + FIXTURE.split("\n", 1)[1],
            encoding="utf-8",
        )
        result = parse_file(self.path)

        self.assertTrue(result.transactions)
        self.assertEqual(result.transactions[0].broker, "IBKR")
        self.assertEqual(result.transactions[0].account_id, "TEST-ACCOUNT")


if __name__ == "__main__":
    unittest.main()
