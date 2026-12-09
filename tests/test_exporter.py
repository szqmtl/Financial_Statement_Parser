import csv
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from financial_csv_parser.exporter import export_transactions
from financial_csv_parser.models import Transaction


class ExporterTests(unittest.TestCase):
    def test_estimated_and_reported_summaries_remain_separate_and_exact(self):
        """Group estimated and reported amounts separately without decimal rounding."""

        base = dict(type="buy", symbol="ABC", currency="USD", broker="BMO", account_id="A")
        transactions = [
            Transaction(**base, trade_amount=Decimal("-9"), fees=Decimal("-1"), fee_currency="USD"),
            Transaction(**base, trade_amount=Decimal("-12345678901234567890123456789.123"), trade_amount_calculated=True),
            Transaction(**base, trade_amount=Decimal("-0.001"), trade_amount_calculated=True),
            Transaction(**base, trade_amount=Decimal("-100"), trade_amount_calculated=True, is_drip=True),
            Transaction(**base),
        ]
        with tempfile.TemporaryDirectory() as output:
            path = export_transactions(transactions, output)[0]
            with path.open(newline="", encoding="utf-8") as file:
                summaries = {row["summary_label"]: row for row in csv.DictReader(file) if row["record_kind"] == "summary"}
        self.assertEqual(summaries["Buy activity (reported, excludes DRIP)"]["trade_amount"], "-9")
        self.assertEqual(summaries["Buy activity (calculated estimate, excludes DRIP)"]["trade_amount"], "-12345678901234567890123456789.124")
        self.assertEqual(summaries["Buy activity (calculated estimate, DRIP)"]["trade_amount"], "-100")
        self.assertEqual(summaries["Fees"]["fees"], "-1")

    def test_exports_symbol_and_account_files_with_currency_summaries(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            transactions = [
                Transaction(
                    date="2024-01-01",
                    type="buy",
                    quantity=Decimal(2),
                    price=Decimal(5),
                    trade_amount=Decimal(-10),
                    currency="USD",
                    fees=Decimal(-1),
                    fee_currency="USD",
                    symbol="ABC",
                    source_reference="input.csv:2",
                ),
                Transaction(
                    date="2024-01-02",
                    type="buy",
                    quantity=Decimal(1),
                    price=Decimal(5),
                    trade_amount=Decimal(-5),
                    currency="USD",
                    fees=Decimal("-0.5"),
                    fee_currency="USD",
                    symbol="ABC",
                    is_drip=True,
                ),
                Transaction(
                    date="2024-01-03",
                    type="deposit",
                    trade_amount=Decimal(100),
                    currency="CAD",
                    description="Contribution",
                    source_reference="input.csv:4",
                ),
                Transaction(
                    date="2024-01-04",
                    type="dividend",
                    trade_amount=Decimal(2),
                    currency="USD",
                    symbol="ABC",
                ),
                Transaction(
                    date="2024-01-05",
                    type="buy",
                    quantity=Decimal(1),
                    price=Decimal(7),
                    trade_amount=Decimal(-7),
                    currency="CAD",
                    fees=Decimal("-0.3"),
                    fee_currency="USD",
                    symbol="ABC",
                ),
            ]
            paths = export_transactions(transactions, temp_dir)
            self.assertEqual({path.name for path in paths}, {"ABC.csv", "account_level.csv"})

            symbol_file = next(path for path in paths if path.name == "ABC.csv")
            with symbol_file.open(newline="", encoding="utf-8") as file:
                rows = list(csv.DictReader(file))
            summaries = {
                row["summary_label"]: row for row in rows if row["record_kind"] == "summary"
            }
            self.assertEqual(len([row for row in rows if row["record_kind"] == "transaction"]), 4)
            buys = [row for row in rows if row["summary_label"] == "Buy activity (reported, excludes DRIP)"]
            self.assertEqual(
                {row["currency"]: row["trade_amount"] for row in buys},
                {"CAD": "-7", "USD": "-10"},
            )
            self.assertEqual(summaries["Dividends"]["trade_amount"], "2")
            self.assertEqual(summaries["Fees"]["fees"], "-1.8")

    def test_drip_summaries_explain_net_cash_flow(self):
        """Separate DRIP amounts by currency, origin, and net versus gross."""

        base = dict(symbol="ABC", broker="IBKR", account_id="A", type="buy")
        transactions = [
            Transaction(**base, currency="USD", trade_amount=Decimal("-6083"), fees=Decimal("-4"), fee_currency="USD"),
            Transaction(**base, currency="USD", trade_amount=Decimal("-2175.5"), fees=Decimal("-2"), fee_currency="USD", is_drip=True),
            Transaction(**base, currency="CAD", trade_amount=Decimal("-5"), fees=Decimal("0"), fee_currency="CAD", is_drip=True),
            Transaction(**base, currency="USD", trade_amount=Decimal("-11"), fees=Decimal("-1"), fee_currency="USD", is_drip=True, source_format="questrade_activity_csv", original_values={"headers": ["Activity Type", "Action"], "values": ["Dividend reinvestment", "REI"]}),
            Transaction(symbol="ABC", broker="IBKR", account_id="A", type="dividend", trade_amount=Decimal("2222"), currency="USD"),
        ]
        with tempfile.TemporaryDirectory() as output:
            path = export_transactions(transactions, output)[0]
            with path.open(newline="", encoding="utf-8") as file:
                summaries = {(r["summary_label"], r["currency"]): r for r in csv.DictReader(file) if r["record_kind"] == "summary"}
        self.assertEqual(summaries[("Buy activity (reported, excludes DRIP)", "USD")]["trade_amount"], "-6083")
        self.assertEqual(summaries[("Buy activity (reported, DRIP)", "USD")]["trade_amount"], "-2175.5")
        self.assertEqual(summaries[("Buy activity (reported, DRIP)", "CAD")]["trade_amount"], "-5")
        self.assertEqual(summaries[("Buy activity (reported net, includes fees, DRIP)", "USD")]["trade_amount"], "-11")
        self.assertEqual(summaries[("Net cash flow", "USD")]["trade_amount"], "-3868")

    def test_appends_unique_transactions_deduplicates_and_refreshes_summaries(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            initial = [
                Transaction(
                    date="2024-01-01",
                    type="buy",
                    quantity=Decimal(2),
                    price=Decimal(5),
                    trade_amount=Decimal(-10),
                    currency="USD",
                    fees=Decimal(-1),
                    fee_currency="USD",
                    symbol="ABC",
                    description="IBKR trade",
                    source_reference="first.csv:2",
                    source_document_id="statement-1",
                    broker="IBKR",
                    account_id="ACCT-1",
                ),
                Transaction(
                    date="2024-01-02",
                    type="dividend",
                    trade_amount=Decimal(2),
                    currency="USD",
                    symbol="ABC",
                    description="Dividend",
                    source_reference="first.csv:3",
                    source_document_id="statement-1",
                    broker="IBKR",
                    account_id="ACCT-1",
                ),
            ]
            export_transactions(initial, temp_dir)
            additional = [
                Transaction(
                    date="2024-01-01",
                    type="buy",
                    quantity=Decimal("2.0"),
                    price=Decimal("5.00"),
                    trade_amount=Decimal("-10.0"),
                    currency="USD",
                    fees=Decimal("-1.00"),
                    fee_currency="USD",
                    symbol="ABC",
                    description="IBKR trade",
                    source_reference="first.csv:2",
                    source_document_id="statement-1",
                    possible_duplicate=True,
                    broker="IBKR",
                    account_id="ACCT-1",
                ),
                Transaction(
                    date="2024-01-03",
                    type="sell",
                    quantity=Decimal(1),
                    price=Decimal(12),
                    trade_amount=Decimal(12),
                    currency="USD",
                    fees=Decimal("-0.25"),
                    fee_currency="USD",
                    symbol="ABC",
                    description="IBKR trade",
                    source_reference="second.csv:9",
                    source_document_id="statement-2",
                    broker="IBKR",
                    account_id="ACCT-1",
                ),
                Transaction(
                    date="2024-01-03",
                    type="sell",
                    quantity=Decimal(1),
                    price=Decimal(12),
                    trade_amount=Decimal(12),
                    currency="USD",
                    fees=Decimal("-0.25"),
                    fee_currency="USD",
                    symbol="ABC",
                    description="IBKR trade",
                    possible_duplicate=True,
                    source_reference="second.csv:9",
                    source_document_id="statement-2",
                    broker="IBKR",
                    account_id="ACCT-1",
                ),
                Transaction(
                    date="2024-01-01",
                    type="buy",
                    quantity=Decimal("2"),
                    price=Decimal("5"),
                    trade_amount=Decimal("-10"),
                    currency="USD",
                    fees=Decimal("-1"),
                    fee_currency="USD",
                    symbol="ABC",
                    description="IBKR trade",
                    source_reference="renamed.csv:2",
                    source_document_id="statement-2",
                    possible_duplicate=True,
                    broker="IBKR",
                    account_id="ACCT-1",
                ),
            ]
            export_transactions(additional, temp_dir)

            with next(Path(temp_dir).rglob("ABC.csv")).open(
                newline="", encoding="utf-8"
            ) as file:
                rows = list(csv.DictReader(file))
            transactions = [row for row in rows if row["record_kind"] == "transaction"]
            self.assertEqual(len(transactions), 4)
            self.assertEqual(
                [row["source_reference"] for row in transactions if row["type"] == "buy"],
                ["first.csv:2", "renamed.csv:2"],
            )
            self.assertEqual(
                [row["possible_duplicate"] for row in transactions],
                ["true", "true", "false", "false"],
            )
            self.assertEqual(
                {
                    row["summary_label"]: (row["trade_amount"], row["fees"])
                    for row in rows
                    if row["record_kind"] == "summary"
                    and not row["summary_label"].startswith("Net cash flow")
                },
                {
                    "Buy activity (reported, excludes DRIP)": ("-20", ""),
                    "Sell activity (reported, excludes DRIP)": ("12", ""),
                    "Dividends": ("2", ""),
                    "Fees": ("", "-2.25"),
                },
            )

    def test_net_cash_flow_components_currencies_and_drip(self):
        """Exclude DRIP buys but include other components by currency and account."""

        base = dict(symbol="ABC", broker="BMO", account_id="A")
        transactions = [
            Transaction(**base, type="buy", trade_amount=Decimal("-100"), currency="USD", fees=Decimal("-1"), fee_currency="USD"),
            Transaction(**base, type="sell", trade_amount=Decimal("50"), currency="USD", fees=Decimal("-2"), fee_currency="CAD", trade_amount_calculated=True),
            Transaction(**base, type="buy", trade_amount=Decimal("-5"), currency="USD", fees=Decimal("0"), fee_currency="USD", is_drip=True),
            Transaction(**base, type="dividend", trade_amount=Decimal("8"), currency="USD"),
            Transaction(**base, type="interest", trade_amount=Decimal("3"), currency="CAD"),
            Transaction(**base, type="withholding_tax", taxes=Decimal("-1.5"), tax_currency="USD"),
            Transaction(**base, type="fee", fees=Decimal("-0.5"), fee_currency="USD", fees_calculated=True),
            Transaction(symbol="ABC", broker="BMO", account_id="B", type="dividend", trade_amount=Decimal("99"), currency="USD"),
            Transaction(symbol="", broker="BMO", account_id="A", type="deposit", trade_amount=Decimal("1000"), currency="USD"),
        ]
        with tempfile.TemporaryDirectory() as output:
            paths = export_transactions(transactions, output)
            by_account = {}
            for path in paths:
                with path.open(newline="", encoding="utf-8") as file:
                    records = list(csv.DictReader(file))
                net = [r for r in records if r["summary_label"].startswith("Net cash flow")]
                if path.name == "account_level.csv":
                    self.assertEqual(net, [])
                else:
                    self.assertTrue(all(r["summary_label"].startswith("Net cash flow") for r in records[-len(net):]))
                    account = next(r["account_id"] for r in records if r["record_kind"] == "transaction")
                    by_account[account] = {r["currency"]: r for r in net}
            self.assertEqual(by_account["A"]["USD"]["trade_amount"], "-45.0")
            self.assertIn("estimated", by_account["A"]["USD"]["summary_label"])
            self.assertEqual(by_account["A"]["CAD"]["trade_amount"], "1")
            self.assertEqual(by_account["B"]["USD"]["trade_amount"], "99")
            self.assertIn("not profit or loss", by_account["A"]["USD"]["description"])

    def test_net_cash_flow_reports_missing_ambiguous_and_duplicates(self):
        """Do not treat missing or unclassified cash flows as zero."""

        base = dict(symbol="ABC", broker="BMO", account_id="A", currency="USD")
        txs = [
            Transaction(**base, type="buy", trade_amount=Decimal("-10"), fees=None),
            Transaction(**base, type="sell", trade_amount=None, fees=Decimal("-1"), fee_currency="USD"),
            Transaction(**base, type="cash_in_lieu", trade_amount=Decimal("7")),
            Transaction(**base, type="dividend", trade_amount=Decimal("5"), source_document_id="a", source_reference="a:1"),
            Transaction(**base, type="dividend", trade_amount=Decimal("5"), source_document_id="b", source_reference="b:1"),
            Transaction(symbol="ABC", broker="BMO", account_id="A", type="interest", trade_amount=Decimal("4")),
        ]
        with tempfile.TemporaryDirectory() as output:
            path = export_transactions(txs, output)[0]
            with path.open(newline="", encoding="utf-8") as file:
                net = [r for r in csv.DictReader(file) if r["summary_label"].startswith("Net cash flow")]
            self.assertEqual(len(net), 1)
            self.assertEqual(net[0]["trade_amount"], "-1")
            self.assertIn("incomplete", net[0]["summary_label"])
            self.assertIn("possible duplicates", net[0]["summary_label"])

    def test_net_cash_flow_questrade_net_reinvestment_and_refresh(self):
        """Exclude a net reinvestment amount but retain its separately reported fee."""

        from financial_csv_parser.parser import parse_file

        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "questrade.csv"
            source.write_text(
                "Transaction Date,Settlement Date,Action,Symbol,Description,Quantity,Price,"
                "Gross Amount,Commission,Net Amount,Currency,Account #,Activity Type,Account Type\n"
                "2024-01-02 03:04:05 PM,2024-01-04,REI,ABC,ACME REINV,1,10,0,-1,-11,USD,A,Dividend reinvestment,TFSA\n",
                encoding="utf-8",
            )
            transactions = parse_file(source).transactions
            path = export_transactions(transactions, Path(temp) / "out")[0]
            export_transactions(parse_file(source).transactions, Path(temp) / "out")
            with path.open(newline="", encoding="utf-8") as file:
                records = list(csv.DictReader(file))
            net = [r for r in records if r["summary_label"].startswith("Net cash flow")]
            self.assertEqual(len(net), 1)
            self.assertEqual(net[0]["trade_amount"], "-1")
            self.assertEqual(net[0]["summary_label"], "Net cash flow")
            self.assertIn("excluding DRIP purchase amounts", net[0]["description"])
            self.assertEqual(sum(r["record_kind"] == "transaction" for r in records), 1)

    def test_net_cash_flow_excludes_only_drip_purchase_amount(self):
        """Include DRIP fees and sell amounts, but not missing or estimated buy amounts."""

        base = dict(symbol="ABC", broker="IBKR", account_id="A", currency="USD")
        transactions = [
            Transaction(**base, type="buy", is_drip=True, trade_amount=None,
                        fees=Decimal("-1"), fee_currency="USD"),
            Transaction(**base, type="buy", is_drip=True, trade_amount=Decimal("-10"),
                        trade_amount_calculated=True, fees=Decimal("-2"), fee_currency="USD"),
            Transaction(**base, type="sell", is_drip=True, trade_amount=Decimal("20"),
                        fees=Decimal("-3"), fee_currency="USD"),
        ]
        with tempfile.TemporaryDirectory() as output:
            path = export_transactions(transactions, output)[0]
            with path.open(newline="", encoding="utf-8") as file:
                net = [r for r in csv.DictReader(file) if r["summary_label"].startswith("Net cash flow")]
        self.assertEqual(len(net), 1)
        self.assertEqual(net[0]["trade_amount"], "14")
        self.assertEqual(net[0]["summary_label"], "Net cash flow")

    def test_net_cash_flow_unknown_currency_estimated_fee_and_upgrade(self):
        """Report unknown currency and refresh estimated amounts after source upgrades."""

        base = dict(symbol="ABC", broker="BMO", account_id="A", source_document_id="doc", source_reference="doc:1")
        previous = Transaction(**base, type="buy", currency="USD")
        upgraded = Transaction(
            **base, type="buy", currency="USD", trade_amount=Decimal("-5"),
            trade_amount_calculated=True, fees=Decimal("-0.25"), fee_currency="USD",
            fees_calculated=True,
        )
        with tempfile.TemporaryDirectory() as output:
            path = export_transactions([previous], output)[0]
            export_transactions([upgraded], output)
            export_transactions([
                Transaction(symbol="ABC", broker="BMO", account_id="A", type="fee",
                            fees=Decimal("-1"), fee_currency="CAD", fees_calculated=True),
                Transaction(symbol="ABC", broker="BMO", account_id="A", type="interest",
                            trade_amount=Decimal("3")),
            ], output)
            with path.open(newline="", encoding="utf-8") as file:
                records = list(csv.DictReader(file))
            net = {r["currency"]: r for r in records if r["summary_label"].startswith("Net cash flow")}
            self.assertEqual(net["USD"]["trade_amount"], "-5.25")
            self.assertEqual(net["CAD"]["trade_amount"], "-1")
            self.assertTrue(all("estimated" in item["summary_label"] and "incomplete" in item["summary_label"] for item in net.values()))
            self.assertTrue(all("unknown currency" in item["description"] for item in net.values()))
            self.assertEqual(sum(r["record_kind"] == "transaction" for r in records), 3)

        with tempfile.TemporaryDirectory() as output:
            path = export_transactions([
                Transaction(symbol="ABC", type="interest", trade_amount=Decimal("3"))
            ], output)[0]
            with path.open(newline="", encoding="utf-8") as file:
                net = [r for r in csv.DictReader(file) if r["summary_label"].startswith("Net cash flow")]
            self.assertEqual((net[0]["currency"], net[0]["trade_amount"]), ("", ""))
            self.assertIn("incomplete", net[0]["summary_label"])

    def test_refuses_to_append_across_or_without_account_identity(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            original = export_transactions(
                [
                    Transaction(
                        date="2024-01-01",
                        type="buy",
                        symbol="ABC",
                        broker="Questrade",
                        account_id="ACCT-1",
                        source_reference="first.csv:2",
                    )
                ],
                temp_dir,
            )
            other_account = export_transactions(
                [
                    Transaction(
                        date="2024-01-02",
                        type="buy",
                        symbol="ABC",
                        broker="Questrade",
                        account_id="ACCT-2",
                        source_reference="second.csv:2",
                    )
                ],
                temp_dir,
            )
            unknown_account = export_transactions(
                [
                    Transaction(
                        date="2024-01-03",
                        type="buy",
                        symbol="ABC",
                        broker="Questrade",
                        source_reference="unknown.csv:2",
                    )
                ],
                temp_dir,
            )
            self.assertNotEqual(original[0], other_account[0])
            self.assertNotEqual(original[0], unknown_account[0])
            self.assertEqual(len(list(Path(temp_dir).rglob("ABC.csv"))), 3)
            with self.assertRaisesRegex(ValueError, "identity is unknown or differs"):
                export_transactions(
                    [
                        Transaction(
                            date="2024-01-04",
                            type="buy",
                            symbol="ABC",
                            broker="Questrade",
                            source_reference="unknown-again.csv:2",
                        )
                    ],
                    temp_dir,
                )

    def test_partitions_multi_account_imports(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            transactions = [
                Transaction(
                    date="2024-01-01",
                    type="buy",
                    symbol="ABC",
                    broker="Questrade",
                    account_id=account,
                    source_document_id="multi-account-statement",
                    source_reference="statement.csv:{}".format(line),
                )
                for account, line in (("ACCT-1", 2), ("ACCT-2", 3))
            ]
            paths = export_transactions(transactions, temp_dir)
            self.assertEqual(len(paths), 2)
            self.assertEqual(len({path.parent for path in paths}), 2)

            repeated_paths = export_transactions(transactions, temp_dir)
            self.assertEqual(set(repeated_paths), set(paths))
            account_ids = set()
            for path in paths:
                with path.open(newline="", encoding="utf-8") as file:
                    account_ids.update(
                        row["account_id"]
                        for row in csv.DictReader(file)
                        if row["record_kind"] == "transaction"
                    )
            self.assertEqual(account_ids, {"ACCT-1", "ACCT-2"})

    def test_same_row_reference_from_different_source_documents_is_ambiguous(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            common = dict(
                date="2024-01-01",
                type="buy",
                quantity=Decimal("1"),
                price=Decimal("10"),
                trade_amount=Decimal("-10"),
                currency="USD",
                symbol="ABC",
                description="IBKR trade",
                source_reference="statement.csv:2",
                broker="IBKR",
                account_id="ACCT-1",
            )
            export_transactions(
                [Transaction(**common, source_document_id="document-a")], temp_dir
            )
            export_transactions(
                [Transaction(**common, source_document_id="document-b")], temp_dir
            )

            with next(Path(temp_dir).rglob("ABC.csv")).open(
                newline="", encoding="utf-8"
            ) as file:
                transactions = [
                    row
                    for row in csv.DictReader(file)
                    if row["record_kind"] == "transaction"
                ]
            self.assertEqual(len(transactions), 2)
            self.assertTrue(all(row["possible_duplicate"] == "true" for row in transactions))

    def test_overwrite_replaces_existing_transactions(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            export_transactions(
                [
                    Transaction(
                        date="2024-01-01",
                        symbol="ABC",
                        broker="IBKR",
                        account_id="ACCT-1",
                    )
                ],
                temp_dir,
            )
            export_transactions(
                [
                    Transaction(
                        date="2024-01-02",
                        symbol="ABC",
                        broker="IBKR",
                        account_id="ACCT-1",
                    )
                ],
                temp_dir,
                overwrite=True,
            )
            with next(Path(temp_dir).rglob("ABC.csv")).open(
                newline="", encoding="utf-8"
            ) as file:
                rows = list(csv.DictReader(file))
            transactions = [row for row in rows if row["record_kind"] == "transaction"]
            self.assertEqual([row["date"] for row in transactions], ["2024-01-02"])

    def test_groups_reported_taxes_by_year_and_currency(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            transactions = [
                Transaction(
                    date="2023-12-31",
                    type="withholding_tax",
                    taxes=Decimal("-1"),
                    tax_currency="USD",
                    symbol="ABC",
                    description="ABC tax",
                ),
                Transaction(
                    date="2024-01-01",
                    type="withholding_tax",
                    taxes=Decimal("-2"),
                    tax_currency="USD",
                    symbol="ABC",
                    description="ABC tax",
                ),
                Transaction(
                    date="2024-02-01",
                    type="withholding_tax",
                    taxes=Decimal("-3"),
                    tax_currency="CAD",
                    symbol="ABC",
                    description="ABC tax",
                ),
                Transaction(
                    date="2024-03-01",
                    type="withholding_tax",
                    taxes=Decimal("-4"),
                    tax_currency="USD",
                    description="General tax",
                ),
            ]
            paths = export_transactions(transactions, temp_dir)

            with next(Path(temp_dir).rglob("ABC.csv")).open(
                newline="", encoding="utf-8"
            ) as file:
                symbol_rows = list(csv.DictReader(file))
            tax_summaries = [
                (row["summary_label"], row["currency"], row["taxes"])
                for row in symbol_rows
                if row["record_kind"] == "summary" and row["summary_label"].startswith("Reported taxes")
            ]
            self.assertEqual(
                tax_summaries,
                [
                    ("Reported taxes (2023)", "USD", "-1"),
                    ("Reported taxes (2024)", "CAD", "-3"),
                    ("Reported taxes (2024)", "USD", "-2"),
                ],
            )

            with next(Path(temp_dir).rglob("account_level.csv")).open(
                newline="", encoding="utf-8"
            ) as file:
                account_rows = list(csv.DictReader(file))
            account_taxes = [
                row for row in account_rows if row["record_kind"] == "transaction"
            ]
            self.assertEqual(len(account_taxes), 1)
            self.assertEqual(account_taxes[0]["symbol"], "")
            self.assertEqual(account_taxes[0]["taxes"], "-4")

    def test_symbol_transactions_sort_stably_across_appends(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            export_transactions(
                [
                    Transaction(
                        date="2024-01-03",
                        type="sell",
                        symbol="ABC",
                        description="existing later",
                        source_reference="first.csv:2",
                        broker="IBKR",
                        account_id="ACCT-1",
                    ),
                    Transaction(
                        date="2024-01-01",
                        type="buy",
                        symbol="ABC",
                        description="existing first",
                        source_reference="first.csv:1",
                        broker="IBKR",
                        account_id="ACCT-1",
                    ),
                ],
                temp_dir,
            )
            export_transactions(
                [
                    Transaction(
                        date="2024-01-02",
                        type="buy",
                        symbol="ABC",
                        description="incoming date only",
                        source_reference="second.csv:1",
                        broker="IBKR",
                        account_id="ACCT-1",
                    ),
                    Transaction(
                        date="2024-01-02T09:30:00",
                        type="buy",
                        symbol="ABC",
                        description="incoming timestamp first",
                        source_reference="second.csv:2",
                        broker="IBKR",
                        account_id="ACCT-1",
                    ),
                    Transaction(
                        date="2024-01-02T09:30:00",
                        type="buy",
                        symbol="ABC",
                        description="incoming timestamp equal",
                        source_reference="second.csv:3",
                        broker="IBKR",
                        account_id="ACCT-1",
                    ),
                ],
                temp_dir,
            )

            with next(Path(temp_dir).rglob("ABC.csv")).open(
                newline="", encoding="utf-8"
            ) as file:
                rows = list(csv.DictReader(file))
            transactions = [row for row in rows if row["record_kind"] == "transaction"]
            self.assertEqual(
                [row["description"] for row in transactions],
                [
                    "existing first",
                    "incoming date only",
                    "incoming timestamp first",
                    "incoming timestamp equal",
                    "existing later",
                ],
            )

    def test_refuses_to_append_to_legacy_output_with_unknown_account(self):
        from financial_csv_parser.exporter import CSV_FIELDS

        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "ABC.csv"
            legacy_fields = [
                field
                for field in CSV_FIELDS
                if field not in {"broker", "account_id", "source_document_id"}
            ]
            row = {field: "" for field in legacy_fields}
            row.update(
                record_kind="transaction",
                date="2024-01-01",
                type="buy",
                symbol="ABC",
                currency="USD",
                source_reference="legacy.csv:2",
                is_drip="false",
                possible_duplicate="false",
            )
            with path.open("w", newline="", encoding="utf-8") as file:
                writer = csv.DictWriter(file, fieldnames=legacy_fields)
                writer.writeheader()
                writer.writerow(row)

            with self.assertRaisesRegex(ValueError, "legacy output"):
                export_transactions(
                    [
                        Transaction(
                            date="2024-01-02",
                            type="buy",
                            symbol="ABC",
                            broker="IBKR",
                            account_id="ACCT-1",
                            source_reference="incoming.csv:2",
                        )
                    ],
                    temp_dir,
                )


if __name__ == "__main__":
    unittest.main()
