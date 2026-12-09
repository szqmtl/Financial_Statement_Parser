"""Tests for BMO transaction CSV parsing and exports."""

import csv
import contextlib
import io
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from financial_csv_parser.bmo import HEADERS, _estimate_commission, _estimate_trade
from financial_csv_parser.cli import main
from financial_csv_parser.exporter import export_transactions, flag_existing_duplicates
from financial_csv_parser.models import Transaction
from financial_csv_parser.parser import UnsupportedFormatError, parse_file


METADATA = ["Transaction Type=ALL", "Product Type=ALL", "Symbol=", "From=2024-01-01", "To=2024-12-31"]
SEPARATOR = ["-" * len(header) for header in HEADERS]


def row(activity, **overrides):
    """Create an anonymous BMO activity row."""

    fields = {
        "Transaction Date": "2024-01-02",
        "Settlement Date": "2024-01-04",
        "Account name": "Example",
        "Account type": "TFSA",
        "Account number": "ACCOUNT-1",
        "Activity Description": activity,
        "Description": "Example security",
        "Symbol": "ABC",
        "Quantity": "1",
        "Price": "0",
        "Price Currency": "",
        "Total Amount": "5",
        "Total Currency": "USD",
    }
    fields.update(overrides)
    return [fields[header] for header in HEADERS]


class BmoTests(unittest.TestCase):
    """Exercise BMO detection, normalization, auditing, and export behavior."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.path = Path(self.temp_dir.name) / "bmo.csv"

    def write_rows(self, *rows, metadata=METADATA, headers=HEADERS):
        """Write a test CSV without real account or financial information."""

        with self.path.open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(metadata)
            writer.writerow(headers)
            writer.writerows(rows)

    def test_supported_activities_and_audit_fields(self):
        """Retain supported activities and leave uncertain trade amounts unset."""

        self.write_rows(
            SEPARATOR,
            row("Buy", **{"Description": "Example bond", "Quantity": "10", "Price": "12.5", "Price Currency": "USD", "Total Amount": "-130", "Total Currency": "CAD"}),
            row("Sell", **{"Description": "Example bond", "Quantity": "-2", "Price": "15", "Price Currency": "USD", "Total Amount": "29"}),
            row("Reinvestment", **{"Quantity": "0.5", "Total Amount": "-5"}),
            row("Dividend"),
            row("Non resident tax", **{"Total Amount": "-0.75"}),
            row("Foreign Exchange", **{"Symbol": "", "Quantity": "0", "Total Amount": "-25"}),
            row("Interest", **{"Symbol": "", "Quantity": "0", "Total Amount": "2"}),
        )
        result = parse_file(self.path)
        self.assertEqual([item.type for item in result.transactions], [
            "buy", "sell", "buy", "dividend", "withholding_tax", "fx_conversion", "interest",
        ])
        self.assertEqual(len(result.issues), 6)
        buy, sell, drip, dividend, tax, exchange, _ = result.transactions
        self.assertEqual((buy.date, buy.quantity, buy.price), ("2024-01-02", Decimal("10"), Decimal("12.5")))
        self.assertEqual((buy.currency, buy.trade_amount, buy.fees), ("USD", None, None))
        original = dict(zip(buy.original_values["headers"], buy.original_values["values"]))
        self.assertEqual((original["Settlement Date"], original["Total Amount"], original["Total Currency"]), ("2024-01-04", "-130", "CAD"))
        self.assertEqual(buy.source_reference, "bmo.csv:4")
        self.assertEqual((buy.broker, buy.account_id, buy.source_format), ("BMO", "ACCOUNT-1", "bmo_transaction_csv"))
        self.assertTrue(buy.source_document_id)
        self.assertEqual(sell.quantity, Decimal("-2"))
        self.assertTrue(drip.is_drip)
        self.assertIsNone(drip.trade_amount)
        self.assertEqual(dividend.trade_amount, Decimal("5"))
        self.assertEqual((tax.taxes, tax.tax_currency), (Decimal("-0.75"), "USD"))
        self.assertEqual(exchange.symbol, "")

    def test_missing_currencies_and_symbols_are_not_inferred(self):
        """Keep symbol-less rows at account level and report unknown currencies."""

        self.write_rows(
            row("Buy", **{"Symbol": "", "Price": "10", "Price Currency": "", "Total Amount": "-10", "Total Currency": "CAD"}),
            row("Dividend", **{"Symbol": "", "Total Currency": ""}),
            row("Non resident tax", **{"Symbol": "", "Total Amount": "-1", "Total Currency": ""}),
        )
        result = parse_file(self.path)
        self.assertEqual(len(result.transactions), 3)
        self.assertEqual([item.currency for item in result.transactions], ["", "", ""])
        self.assertEqual(len(result.issues), 5)
        with tempfile.TemporaryDirectory() as output:
            paths = export_transactions(result.transactions, output)
            self.assertEqual([path.name for path in paths], ["account_level.csv"])

    def test_ambiguous_malformed_and_separator_rows_are_reported(self):
        """Do not silently discard malformed or unknown activity rows."""

        self.write_rows(
            SEPARATOR,
            row("Mystery"),
            row("Sell", **{"Quantity": "2", "Total Amount": "10"}),
            row("Dividend", **{"Total Amount": "-2"}),
            row("Buy", **{"Transaction Date": "bad", "Total Amount": "-10"}),
            ["transaction", "with too few columns"],
            ["-"] * 12 + ["activity"],
        )
        result = parse_file(self.path)
        self.assertEqual(result.transactions, [])
        self.assertEqual(len(result.issues), 6)
        self.assertIn("malformed", result.issues[4].message)
        self.assertIn("invalid date", result.issues[5].message)

    def test_detection_requires_metadata_and_headers(self):
        """Reject missing filters and incompatible BMO headers."""

        self.write_rows(row("Dividend"), metadata=["Transaction Type=ALL"])
        with self.assertRaises(UnsupportedFormatError):
            parse_file(self.path)
        self.write_rows(row("Dividend"), headers=HEADERS[:-1])
        with self.assertRaises(UnsupportedFormatError):
            parse_file(self.path)
        self.write_rows(row("Dividend"), metadata=["not a BMO filter"])
        with self.assertRaises(UnsupportedFormatError):
            parse_file(self.path)

    def test_exports_repeat_imports_summaries_and_mixed_accounts(self):
        """Keep accounts isolated and exclude unknown trade amounts from summaries."""

        self.write_rows(
            row("Buy", **{"Description": "Example bond", "Price": "10", "Price Currency": "USD", "Total Amount": "-11"}),
            row("Reinvestment", **{"Total Amount": "-5"}),
            row("Dividend"),
            row("Non resident tax", **{"Total Amount": "-1"}),
            row("Dividend", **{"Account number": "ACCOUNT-2"}),
        )
        result = parse_file(self.path)
        with tempfile.TemporaryDirectory() as output:
            paths = export_transactions(result.transactions, output)
            export_transactions(parse_file(self.path).transactions, output)
            self.assertEqual(len(paths), 2)
            for path in paths:
                with path.open(encoding="utf-8", newline="") as file:
                    records = list(csv.DictReader(file))
                transactions = [r for r in records if r["record_kind"] == "transaction"]
                summaries = [r for r in records if r["record_kind"] == "summary"]
                self.assertEqual(len({r["account_id"] for r in transactions}), 1)
                self.assertFalse(any("activity" in r["summary_label"] for r in summaries))
                self.assertEqual(len(transactions), 4 if transactions[0]["account_id"] == "ACCOUNT-1" else 1)
                if transactions[0]["account_id"] == "ACCOUNT-1":
                    self.assertEqual(next(r for r in summaries if r["summary_label"] == "Dividends")["trade_amount"], "5")
                    self.assertEqual(next(r for r in summaries if r["summary_label"] == "Reported taxes (2024)")["taxes"], "-1")

    def test_mixed_broker_batch_keeps_same_account_number_separate(self):
        """Separate BMO and IBKR records even when their account IDs coincide."""

        self.write_rows(row("Dividend"))
        ibkr = Path(self.temp_dir.name) / "ibkr.csv"
        ibkr.write_text(
            "Statement,Header,Field Name,Field Value\n"
            "Account Information,Header,Field Name,Field Value\n"
            "Account Information,Data,Account,ACCOUNT-1\n"
            "Dividends,Header,Currency,Date,Description,Amount\n"
            "Dividends,Data,USD,2024-01-02,ABC(US123) CASH DIVIDEND,5\n",
            encoding="utf-8",
        )
        ibkr_result = parse_file(ibkr)
        self.assertEqual(len(ibkr_result.transactions), 1)
        with tempfile.TemporaryDirectory() as output:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([str(self.path), str(ibkr), "--output-dir", output, "--yes"]), 0)
            paths = list(Path(output).rglob("ABC.csv"))
            self.assertEqual(len(paths), 2)
            self.assertEqual(len({path.parent for path in paths}), 2)

    def test_interest_summaries_per_currency_and_account_refresh(self):
        """Summarize imported interest separately by destination and currency."""

        self.write_rows(
            row("Interest", **{"Symbol": "ABC", "Total Amount": "1.25", "Total Currency": "USD"}),
            row("Interest", **{"Symbol": "ABC", "Total Amount": "2.50", "Total Currency": "USD"}),
            row("Interest", **{"Symbol": "ABC", "Total Amount": "3", "Total Currency": "CAD"}),
            row("Dividend", **{"Symbol": "ABC", "Total Amount": "7", "Total Currency": "USD"}),
            row("Interest", **{"Symbol": "", "Total Amount": "4", "Total Currency": "USD"}),
        )
        with tempfile.TemporaryDirectory() as output:
            paths = export_transactions(parse_file(self.path).transactions, output)
            export_transactions(parse_file(self.path).transactions, output)
            summaries = {}
            for path in paths:
                with path.open(encoding="utf-8", newline="") as file:
                    summaries[path.name] = {
                        (record["summary_label"], record["currency"]): record["trade_amount"]
                        for record in csv.DictReader(file)
                        if record["record_kind"] == "summary"
                        and not record["summary_label"].startswith("Net cash flow")
                    }
            self.assertEqual(summaries["ABC.csv"], {
                ("Dividends", "USD"): "7",
                ("Interest", "CAD"): "3",
                ("Interest", "USD"): "3.75",
            })
            self.assertEqual(summaries["account_level.csv"], {("Interest", "USD"): "4"})

    def test_duplicates_unknown_accounts_and_invalid_values(self):
        """Flag repeated candidates without deduplicating unknown accounts."""

        duplicate = row("Dividend")
        self.write_rows(
            duplicate,
            duplicate,
            row("Dividend", **{"Account number": ""}),
            row("Dividend", **{"Total Amount": "NaN"}),
            row("Dividend", **{"Settlement Date": "bad"}),
        )
        result = parse_file(self.path)
        self.assertEqual([item.possible_duplicate for item in result.transactions], [True, True, False])
        self.assertEqual(len(result.issues), 3)
        self.assertIn("account identity is unknown", result.issues[0].message)
        with tempfile.TemporaryDirectory() as output:
            export_transactions(result.transactions, output)
            with self.assertRaisesRegex(ValueError, "identity is unknown"):
                export_transactions(parse_file(self.path).transactions, output)
            paths = list(Path(output).rglob("ABC.csv"))
            records = []
            for path in paths:
                with path.open(encoding="utf-8", newline="") as file:
                    records.extend(r for r in csv.DictReader(file) if r["record_kind"] == "transaction")
            self.assertEqual(sum(r["account_id"] == "ACCOUNT-1" for r in records), 2)
            self.assertEqual(sum(r["account_id"] == "" for r in records), 1)

    def test_calculates_only_supported_trades_and_shows_preview(self):
        """Calculate precise signed estimates and preserve unverified source totals."""

        self.write_rows(
            row("Buy", **{"Description": "ACME COMMON SHARES", "Quantity": "12345678901234567890123456789", "Price": "0.123456789", "Price Currency": "USD", "Total Amount": "-999"}),
            row("Sell", **{"Description": "ACME ETF", "Quantity": "-2.50", "Price": "4.123", "Price Currency": "CAD", "Total Amount": "11", "Total Currency": "USD"}),
            row("Reinvestment", **{"Description": "ACME SHS", "Quantity": "0.5", "Price": "10", "Price Currency": "USD", "Total Amount": "-5"}),
        )
        result = parse_file(self.path)
        buy, sell, drip = result.transactions
        self.assertEqual(buy.trade_amount, Decimal("-1524157875171467887517146788.750190521"))
        self.assertEqual(sell.trade_amount, Decimal("10.30750"))
        self.assertEqual(drip.trade_amount, Decimal("-5.0"))
        self.assertTrue(all(item.trade_amount_calculated for item in result.transactions))
        self.assertTrue(drip.is_drip)
        self.assertEqual([item.fees for item in result.transactions], [None, None, Decimal("0.0")])
        self.assertTrue(drip.fees_calculated)
        self.assertEqual(buy.original_values["values"][11], "-999")
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as output_dir:
            with contextlib.redirect_stdout(output):
                self.assertEqual(main([str(self.path), "--output-dir", output_dir, "--yes"]), 0)
            self.assertIn("(calculated estimate)", output.getvalue())
            with (Path(output_dir) / "ABC.csv").open(newline="", encoding="utf-8") as file:
                records = list(csv.DictReader(file))
            txs = [record for record in records if record["record_kind"] == "transaction"]
            self.assertTrue(all(record["trade_amount_calculated"] == "true" for record in txs))
            summaries = {record["summary_label"]: record for record in records if record["record_kind"] == "summary"}
            self.assertEqual(summaries["Buy activity (calculated estimate, excludes DRIP)"]["trade_amount"], str(buy.trade_amount))
            self.assertEqual(summaries["Sell activity (calculated estimate, excludes DRIP)"]["currency"], "CAD")

    def test_unreliable_estimates_are_left_empty(self):
        """Report missing, invalid, ambiguous, or unsupported estimate inputs."""

        self.write_rows(*(
            row("Buy", **dict({"Description": "ACME COMMON SHARES", "Quantity": "1", "Price": "10", "Price Currency": "USD", "Total Amount": "-10"}, **fields))
            for fields in (
                {"Quantity": ""}, {"Quantity": "NaN"}, {"Quantity": "0"},
                {"Price": ""}, {"Price": "0"}, {"Price": "-2"}, {"Price": "bad"},
                {"Price Currency": ""}, {"Price Currency": "XYZ"},
                {"Description": "ACME", "Symbol": ""}, {"Description": "ACME CALL ETF"},
                {"Description": "ACME BOND"}, {"Symbol": "", "Description": "ACME"},
                {"Symbol": "ABC240101C00010000"},
            )
        ))
        result = parse_file(self.path)
        self.assertEqual(len(result.transactions), 14)
        self.assertTrue(all(item.trade_amount is None and not item.trade_amount_calculated for item in result.transactions))
        messages = [issue.message for issue in result.issues]
        for reason in ("quantity is missing or invalid", "price is missing or invalid", "price currency is missing or unsupported", "instrument units are unknown or unsupported"):
            self.assertTrue(any(reason in message for message in messages))

    def test_nvidia_trades_estimate_and_upgrade_existing_output(self):
        """Recognize NVDA shares and refresh estimates without duplicating old rows."""

        self.write_rows(
            row("Buy", **{"Symbol": "NVDA", "Description": "NVIDIA", "Quantity": "2", "Price": "10", "Price Currency": "USD", "Total Amount": "-21"}),
            row("Sell", **{"Symbol": "NVDA", "Description": "NVIDIA", "Quantity": "-1", "Price": "12", "Price Currency": "USD", "Total Amount": "11"}),
        )
        result = parse_file(self.path)
        self.assertEqual([t.trade_amount for t in result.transactions], [Decimal("-20"), Decimal("12")])
        self.assertTrue(all(t.trade_amount_calculated for t in result.transactions))
        with tempfile.TemporaryDirectory() as output:
            old = [Transaction(**vars(t)) for t in result.transactions]
            for transaction in old:
                transaction.trade_amount = None
                transaction.trade_amount_calculated = False
                transaction.fees = None
                transaction.fee_currency = ""
                transaction.fees_calculated = False
            path = export_transactions(old, output)[0]
            export_transactions(result.transactions, output)
            export_transactions(result.transactions, output)
            with path.open(newline="", encoding="utf-8") as file:
                records = list(csv.DictReader(file))
            trades = [r for r in records if r["record_kind"] == "transaction"]
            self.assertEqual(len(trades), 2)
            self.assertTrue(all(r["trade_amount_calculated"] == "true" for r in trades))
            summaries = {r["summary_label"]: r["trade_amount"] for r in records if r["record_kind"] == "summary"}
            self.assertEqual(summaries["Buy activity (calculated estimate, excludes DRIP)"], "-20")
            self.assertEqual(summaries["Sell activity (calculated estimate, excludes DRIP)"], "12")

    def test_plain_tickers_assume_share_units_and_warn(self):
        """Estimate unlabeled securities with ordinary tickers and disclose the assumption."""

        self.write_rows(
            row("Buy", **{"Symbol": "MSFT", "Description": "MICROSOFT", "Price": "10", "Price Currency": "USD", "Total Amount": "-11"}),
            row("Sell", **{"Symbol": "BRK.B", "Description": "EXAMPLE CLASS B", "Quantity": "-2", "Price": "5", "Price Currency": "CAD", "Total Amount": "9", "Total Currency": "CAD"}),
            row("Reinvestment", **{"Symbol": "XYZ", "Description": "EXAMPLE", "Price": "10", "Price Currency": "USD", "Total Amount": "-10"}),
        )
        result = parse_file(self.path)
        self.assertEqual([t.trade_amount for t in result.transactions], [Decimal("-10"), Decimal("10"), Decimal("-10")])
        self.assertTrue(all(t.trade_amount_calculated for t in result.transactions))
        self.assertTrue(result.transactions[2].is_drip)
        self.assertEqual(sum("assumed" in i.message for i in result.issues), 3)
        with tempfile.TemporaryDirectory() as output:
            old = Transaction(**vars(result.transactions[0]))
            old.trade_amount = None
            old.trade_amount_calculated = False
            old.fees = None
            old.fee_currency = ""
            old.fees_calculated = False
            path = export_transactions([old], output)[0]
            export_transactions([result.transactions[0]], output)
            export_transactions([result.transactions[0]], output)
            with path.open(newline="", encoding="utf-8") as file:
                records = list(csv.DictReader(file))
            trades = [r for r in records if r["record_kind"] == "transaction"]
            self.assertEqual(len(trades), 1)
            self.assertEqual((trades[0]["trade_amount"], trades[0]["trade_amount_calculated"]), ("-10", "true"))
            self.assertTrue(any(r["summary_label"] == "Buy activity (calculated estimate, excludes DRIP)" and r["trade_amount"] == "-10" for r in records))

    def test_assumed_share_units_reject_obvious_unsupported_instruments(self):
        """Leave derivatives, debt, and unidentifiable ticker formats unestimated."""

        self.write_rows(*(
            row("Buy", **dict({"Symbol": "ABC", "Description": "EXAMPLE", "Price": "10", "Price Currency": "USD", "Total Amount": "-10"}, **fields))
            for fields in (
                {"Symbol": ""}, {"Symbol": "ABC240101C00010000"},
                {"Symbol": "ABC 250101 C 10"}, {"Description": "EXAMPLE CALL"},
                {"Description": "EXAMPLE BOND"}, {"Description": "EXAMPLE PREFERRED"},
                {"Price Currency": "XYZ"},
            )
        ))
        result = parse_file(self.path)
        self.assertTrue(all(t.trade_amount is None for t in result.transactions))
        self.assertFalse(any("assumed" in i.message for i in result.issues))

    def test_explicit_share_units_without_symbol_are_account_level(self):
        """A missing ticker does not invalidate explicit per-share units."""

        self.write_rows(row("Buy", **{"Symbol": "", "Description": "ACME COMMON SHARES", "Price": "10", "Price Currency": "USD", "Total Amount": "-10"}))
        transaction = parse_file(self.path).transactions[0]
        self.assertEqual(transaction.trade_amount, Decimal("-10"))
        with tempfile.TemporaryDirectory() as output:
            self.assertEqual(export_transactions([transaction], output)[0].name, "account_level.csv")

    def test_verified_trade_and_fees_are_never_replaced(self):
        """Leave broker-reported gross and commission unchanged."""

        transaction = Transaction(type="buy", symbol="ABC", description="ACME COMMON SHARES", quantity=Decimal("2"), price=Decimal("10"), currency="USD", trade_amount=Decimal("-19"), fees=Decimal("-1"))
        self.assertEqual(_estimate_trade(transaction), "")
        self.assertEqual(_estimate_commission(transaction, Decimal("-21"), "USD"), "")
        self.assertEqual((transaction.trade_amount, transaction.fees, transaction.trade_amount_calculated), (Decimal("-19"), Decimal("-1"), False))
        self.assertFalse(transaction.fees_calculated)

    def test_commission_estimates_preview_and_separate_summaries(self):
        """Estimate signed and zero commissions exactly without mixing reported fees."""

        self.write_rows(
            row("Buy", **{"Description": "ACME COM", "Price": "10", "Price Currency": "USD", "Total Amount": "-10.25"}),
            row("Sell", **{"Description": "ACME ETF", "Quantity": "-2", "Price": "10", "Price Currency": "USD", "Total Amount": "19.70"}),
            row("Buy", **{"Description": "ACME COM", "Price": "10", "Price Currency": "USD", "Total Amount": "-10"}),
            row("Reinvestment", **{"Description": "ACME SHS", "Price": "10", "Price Currency": "USD", "Total Amount": "-10.10"}),
            row("Buy", **{"Description": "ACME COM", "Price": "12345678901234567890123456789.123", "Price Currency": "USD", "Total Amount": "-12345678901234567890123456789.124"}),
            row("Sell", **{"Description": "ACME COM", "Quantity": "-1", "Price": "10", "Price Currency": "CAD", "Total Amount": "10", "Total Currency": "CAD"}),
            row("Other Charge", **{"Quantity": "0", "Total Amount": "-2"}),
        )
        result = parse_file(self.path)
        self.assertEqual(
            [item.fees for item in result.transactions],
            [Decimal("-0.25"), Decimal("-0.30"), Decimal("0"), Decimal("-0.10"), Decimal("-0.001"), Decimal("0"), Decimal("-2")],
        )
        self.assertTrue(all(item.fees_calculated for item in result.transactions[:6]))
        self.assertFalse(result.transactions[-1].fees_calculated)
        with tempfile.TemporaryDirectory() as output:
            preview = io.StringIO()
            with contextlib.redirect_stdout(preview):
                self.assertEqual(main([str(self.path), "--output-dir", output, "--yes"]), 0)
            self.assertIn("fee -0.25 USD (estimated commission)", preview.getvalue())
            with (Path(output) / "ABC.csv").open(newline="", encoding="utf-8") as file:
                records = list(csv.DictReader(file))
            txs = [record for record in records if record["record_kind"] == "transaction"]
            self.assertEqual([record["fees_calculated"] for record in txs], ["true"] * 6 + ["false"])
            summaries = {(record["summary_label"], record["currency"]): record for record in records if record["record_kind"] == "summary"}
            self.assertEqual(summaries[("Estimated commissions", "USD")]["fees"], "-0.651")
            self.assertEqual(summaries[("Estimated commissions", "CAD")]["fees"], "0")
            self.assertEqual(summaries[("Fees", "USD")]["fees"], "-2")

    def test_trade_summaries_refresh_after_append_and_estimate_upgrade(self):
        """Refresh BMO symbol summaries without mixing currencies, DRIP, or unknowns."""

        self.write_rows(
            row("Buy", **{"Description": "ACME COM", "Price": "10", "Price Currency": "USD", "Total Amount": "-10.50"}),
            row("Sell", **{"Description": "ACME ETF", "Quantity": "-2", "Price": "10", "Price Currency": "CAD", "Total Amount": "19.50", "Total Currency": "CAD"}),
            row("Reinvestment", **{"Description": "ACME COM", "Price": "5", "Price Currency": "USD", "Total Amount": "-5.20"}),
            row("Buy", **{"Description": "Example bond", "Price": "10", "Price Currency": "USD", "Total Amount": "-10"}),
        )
        buy, sell, drip, unknown = parse_file(self.path).transactions
        old_buy = Transaction(**vars(buy))
        old_buy.trade_amount = None
        old_buy.trade_amount_calculated = False
        old_buy.fees = None
        old_buy.fee_currency = ""
        old_buy.fees_calculated = False
        reported = Transaction(
            type="buy", symbol="ABC", broker="BMO", account_id="ACCOUNT-1",
            currency="USD", trade_amount=Decimal("-2"), fees=Decimal("-0.30"),
            fee_currency="USD", source_document_id="other", source_reference="other.csv:2",
        )

        def summaries(path):
            """Read summary values by label and currency."""

            with path.open(newline="", encoding="utf-8") as file:
                return {
                    (record["summary_label"], record["currency"]):
                    (record["trade_amount"], record["fees"])
                    for record in csv.DictReader(file)
                    if record["record_kind"] == "summary"
                    and not record["summary_label"].startswith("Net cash flow")
                }

        with tempfile.TemporaryDirectory() as output:
            path = export_transactions([old_buy], output)[0]
            self.assertEqual(summaries(path), {})
            export_transactions([buy, sell, drip, unknown, reported], output)
            expected = {
                ("Buy activity (calculated estimate, excludes DRIP)", "USD"): ("-10", ""),
                ("Buy activity (calculated estimate, DRIP)", "USD"): ("-5", ""),
                ("Buy activity (reported, excludes DRIP)", "USD"): ("-2", ""),
                ("Sell activity (calculated estimate, excludes DRIP)", "CAD"): ("20", ""),
                ("Estimated commissions", "USD"): ("", "-0.70"),
                ("Estimated commissions", "CAD"): ("", "-0.50"),
                ("Fees", "USD"): ("", "-0.30"),
            }
            self.assertEqual(summaries(path), expected)
            export_transactions([buy, sell, drip, unknown, reported], output)
            self.assertEqual(summaries(path), expected)
            with path.open(newline="", encoding="utf-8") as file:
                self.assertEqual(
                    sum(record["record_kind"] == "transaction" for record in csv.DictReader(file)),
                    5,
                )

    def test_commission_rejects_ambiguous_values(self):
        """Retain trades but leave commissions unknown for unreliable inputs."""

        overrides = (
            {"Total Amount": ""}, {"Total Amount": "NaN"},
            {"Total Currency": ""}, {"Total Currency": "CAD"},
            {"Total Amount": "10"}, {"Total Amount": "0"},
            {"Total Amount": "-9"}, {"Price": ""},
            {"Description": "ACME CALL ETF"},
        )
        base = {"Description": "ACME COM", "Price": "10", "Price Currency": "USD", "Total Amount": "-10"}
        self.write_rows(
            *(row("Buy", **dict(base, **values)) for values in overrides),
            row("Sell", **dict(base, **{"Quantity": "-1", "Total Amount": "11"})),
            row("Sell", **dict(base, **{"Quantity": "-1", "Total Amount": "-10"})),
        )
        result = parse_file(self.path)
        self.assertEqual(len(result.transactions), len(overrides) + 2)
        self.assertTrue(all(item.fees is None and not item.fees_calculated for item in result.transactions))
        self.assertEqual(sum("commission cannot be estimated" in issue.message for issue in result.issues), len(overrides) + 2)
        self.assertTrue(any("positive and ambiguous" in issue.message for issue in result.issues))

    def test_combined_trade_total_invalidates_stale_commission(self):
        """Do not attribute an apparent multi-fill total to one fill on reimport."""

        self.write_rows(
            row("Buy", **{"Description": "ACME COM", "Quantity": "3", "Price": "10", "Price Currency": "USD", "Total Amount": "-81"}),
            row("Buy", **{"Description": "ACME COM", "Quantity": "5", "Price": "10", "Price Currency": "USD", "Total Amount": "0"}),
            row("Buy", **{"Description": "ACME COM", "Quantity": "1", "Price": "10", "Price Currency": "USD", "Total Amount": "-11", "Transaction Date": "2024-01-03"}),
        )
        result = parse_file(self.path)
        first, second, unrelated = result.transactions
        self.assertEqual([t.trade_amount for t in result.transactions], [Decimal("-30"), Decimal("-50"), Decimal("-10")])
        self.assertEqual([t.fees for t in result.transactions], [None, None, Decimal("-1")])
        self.assertEqual(sum("possible combined trade total" in i.message for i in result.issues), 2)
        with tempfile.TemporaryDirectory() as output:
            old = Transaction(**vars(first))
            old.fees = Decimal("-51")
            old.fee_currency = "USD"
            old.fees_calculated = True
            path = export_transactions([old, second, unrelated], output)[0]
            self.assertEqual(flag_existing_duplicates(result.transactions, output), 3)
            export_transactions(result.transactions, output)
            export_transactions(result.transactions, output)
            with path.open(newline="", encoding="utf-8") as file:
                records = list(csv.DictReader(file))
            trades = [r for r in records if r["record_kind"] == "transaction"]
            self.assertEqual(len(trades), 3)
            self.assertEqual([(t["fees"], t["fees_calculated"]) for t in trades], [("", "false"), ("", "false"), ("-1", "true")])
            summary = next(r for r in records if r["summary_label"] == "Estimated commissions")
            self.assertEqual(summary["fees"], "-1")
            self.assertIn("incomplete", summary["description"])
            self.assertTrue(any("missing trade fee" in r["description"] for r in records if r["summary_label"].startswith("Net cash flow")))

    def test_combined_trade_detection_respects_identity_and_adjacency(self):
        """Do not suppress estimates for unrelated, interrupted, or zero-only rows."""

        base = {"Description": "ACME COM", "Price": "10", "Price Currency": "USD"}
        self.write_rows(
            row("Buy", **dict(base, **{"Total Amount": "-11"})),
            row("Buy", **dict(base, **{"Total Amount": "0", "Account number": "OTHER"})),
            row("Buy", **dict(base, **{"Total Amount": "-12", "Settlement Date": "2024-01-05"})),
            row("Dividend"),
            row("Buy", **dict(base, **{"Total Amount": "0"})),
        )
        result = parse_file(self.path)
        self.assertEqual(result.transactions[0].fees, Decimal("-1"))
        self.assertEqual(result.transactions[2].fees, Decimal("-2"))
        self.assertFalse(any("possible combined trade total" in i.message for i in result.issues))

    def test_commission_invalidation_preserves_unverified_or_reported_fees(self):
        """Only invalidate calculated fees from an unchanged known source row."""

        self.write_rows(
            row("Buy", **{"Description": "ACME COM", "Price": "10", "Price Currency": "USD", "Total Amount": "-21"}),
            row("Buy", **{"Description": "ACME COM", "Price": "10", "Price Currency": "USD", "Total Amount": "0"}),
        )
        incoming = parse_file(self.path).transactions[0]
        for variant in ("reported", "different_document", "different_original"):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as output:
                old = Transaction(**vars(incoming))
                old.fees = Decimal("-11")
                old.fee_currency = "USD"
                old.fees_calculated = variant != "reported"
                if variant == "different_document":
                    old.source_document_id = "different"
                if variant == "different_original":
                    old.original_values = dict(old.original_values, values=["different"])
                path = export_transactions([old], output)[0]
                export_transactions([incoming], output)
                with path.open(newline="", encoding="utf-8") as file:
                    records = [r for r in csv.DictReader(file) if r["record_kind"] == "transaction"]
                self.assertEqual(len(records), 2)
                self.assertEqual(records[0]["fees"], "-11")

    def test_fee_upgrade_of_prior_exports_requires_same_source(self):
        """Upgrade old fees without merging other rows or changing reported fees."""

        self.write_rows(row("Buy", **{"Description": "ACME COM", "Price": "10", "Price Currency": "USD", "Total Amount": "-11"}))
        incoming = parse_file(self.path).transactions[0]
        for omit_gross in (False, True):
            with self.subTest(omit_gross=omit_gross), tempfile.TemporaryDirectory() as output:
                old = Transaction(**vars(incoming))
                old.fees = None
                old.fee_currency = ""
                old.fees_calculated = False
                if omit_gross:
                    old.trade_amount = None
                    old.trade_amount_calculated = False
                path = export_transactions([old], output)[0]
                with path.open(newline="", encoding="utf-8") as file:
                    reader = csv.DictReader(file)
                    fields = [
                        field for field in reader.fieldnames
                        if field != "fees_calculated" and not (omit_gross and field == "trade_amount_calculated")
                    ]
                    records = [{field: record[field] for field in fields} for record in reader]
                with path.open("w", newline="", encoding="utf-8") as file:
                    writer = csv.DictWriter(file, fieldnames=fields)
                    writer.writeheader()
                    writer.writerows(records)
                self.assertEqual(flag_existing_duplicates([incoming], output), 1)
                export_transactions([incoming], output)
                export_transactions([incoming], output)
                with path.open(newline="", encoding="utf-8") as file:
                    records = [r for r in csv.DictReader(file) if r["record_kind"] == "transaction"]
                self.assertEqual(len(records), 1)
                self.assertEqual((records[0]["trade_amount"], records[0]["fees"], records[0]["fees_calculated"]), ("-10", "-1", "true"))

        with tempfile.TemporaryDirectory() as output:
            old = Transaction(**vars(incoming))
            old.fees = Decimal("-2")
            old.fees_calculated = False
            path = export_transactions([old], output)[0]
            self.assertEqual(flag_existing_duplicates([incoming], output), 0)
            export_transactions([incoming], output)
            with path.open(newline="", encoding="utf-8") as file:
                records = [r for r in csv.DictReader(file) if r["record_kind"] == "transaction"]
            self.assertEqual([(r["fees"], r["fees_calculated"]) for r in records], [("-2", "false"), ("-1", "true")])

        with tempfile.TemporaryDirectory() as output:
            old = Transaction(**vars(incoming))
            old.fees = None
            old.fee_currency = ""
            old.fees_calculated = False
            old.source_document_id = "another-document"
            path = export_transactions([old], output)[0]
            self.assertEqual(flag_existing_duplicates([incoming], output), 0)
            export_transactions([incoming], output)
            with path.open(newline="", encoding="utf-8") as file:
                records = [r for r in csv.DictReader(file) if r["record_kind"] == "transaction"]
            self.assertEqual(len(records), 2)

    def test_legacy_reimport_upgrades_only_matching_source(self):
        """Upgrade old unknown BMO amounts without duplicating their source rows."""

        self.write_rows(row("Buy", **{"Description": "ACME COMMON SHARES", "Price": "10", "Price Currency": "USD", "Total Amount": "-11"}))
        transaction = parse_file(self.path).transactions[0]
        with tempfile.TemporaryDirectory() as output:
            legacy = Transaction(**vars(transaction))
            legacy.trade_amount = None
            legacy.trade_amount_calculated = False
            path = export_transactions([legacy], output)[0]
            with path.open(newline="", encoding="utf-8") as file:
                reader = csv.DictReader(file)
                fields = [field for field in reader.fieldnames if field != "trade_amount_calculated"]
                rows = [{field: record[field] for field in fields} for record in reader]
            with path.open("w", newline="", encoding="utf-8") as file:
                writer = csv.DictWriter(file, fieldnames=fields)
                writer.writeheader()
                writer.writerows(rows)
            self.assertEqual(flag_existing_duplicates([transaction], output), 1)
            export_transactions([transaction], output)
            export_transactions([transaction], output)
            with path.open(newline="", encoding="utf-8") as file:
                records = [record for record in csv.DictReader(file) if record["record_kind"] == "transaction"]
            self.assertEqual(len(records), 1)
            self.assertEqual((records[0]["trade_amount"], records[0]["trade_amount_calculated"]), ("-10", "true"))


if __name__ == "__main__":
    unittest.main()
