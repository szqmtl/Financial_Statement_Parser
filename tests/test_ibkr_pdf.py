"""Tests for position-aware IBKR Activity Statement PDF imports."""

import csv
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from financial_csv_parser.exporter import export_transactions
from financial_csv_parser.parser import UnsupportedFormatError, parse_file


def _pdf_text(value):
    """Escape a plain text value for a minimal PDF text operator."""

    return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _write_text_pdf(path, pages):
    """Create local text-only PDF fixtures without real statement data."""

    objects = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    page_ids = []
    for index, lines in enumerate(pages):
        page_id = 4 + index * 2
        content_id = page_id + 1
        page_ids.append(page_id)
        operators = []
        for line in lines:
            x, y, text, *font_size = line
            size = font_size[0] if font_size else 10
            operators.append(
                f"BT /F1 {size} Tf 1 0 0 1 {x} {y} Tm ({_pdf_text(text)}) Tj ET"
            )
        stream = "\n".join(operators).encode("ascii")
        objects[page_id] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 792 800] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>"
        ).encode("ascii")
        objects[content_id] = (
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"\nendstream"
        )
    objects[2] = (
        f"<< /Type /Pages /Kids [{' '.join(f'{item} 0 R' for item in page_ids)}] "
        f"/Count {len(page_ids)} >>"
    ).encode("ascii")

    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for object_id in range(1, max(objects) + 1):
        offsets.append(len(output))
        output.extend(f"{object_id} 0 obj\n".encode("ascii"))
        output.extend(objects[object_id])
        output.extend(b"\nendobj\n")
    xref_offset = len(output)
    output.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )
    path.write_bytes(output)


def _standard_trade_row(date="2024-01-02,", y=640, amount="-20.00"):
    return [
        (38, y, "ABC"),
        (146, y, f"{date} 09:30:00"),
        (289, y, "2"),
        (334, y, "10.00"),
        (436, y, amount),
        (482, y, "-0.50"),
        (737, y, "O;R"),
    ]


def _standard_trade_header(y=680):
    return [
        (38, y, "Symbol", 8),
        (146, y, "Date/Time", 8),
        (282, y, "Quantity", 8),
        (334, y, "T.", 8),
        (342, y, "Price", 8),
        (436, y, "Proceeds", 8),
        (482, y, "Comm/Fee", 8),
        (737, y, "Code", 8),
    ]


def _simple_trade_page():
    return [
        (30, 750, "Interactive Brokers Activity Statement"),
        (30, 725, "Account"),
        (100, 725, "U1234567"),
        (30, 700, "Trades"),
        (30, 680, "Date/Time", 8),
        (124, 680, "Symbol", 8),
        (254, 680, "Description", 8),
        (512, 680, "Quantity", 8),
        (588, 680, "Trade", 8),
        (608, 680, "Price", 8),
        (687, 680, "Amount", 8),
        (737, 680, "Code", 8),
        (38, 640, "2024-02-01 10:15:00", 7),
        (124, 640, "XYZ"),
        (254, 640, "USD"),
        (280, 640, "XYZ stock"),
        (512, 640, "3"),
        (588, 640, "5.00"),
        (687, 640, "-15.00"),
        (737, 640, "O"),
    ]


class IbkrPdfTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.path = Path(self.temp_dir.name) / "statement.pdf"
        _write_text_pdf(
            self.path,
            [
                [
                    (30, 750, "Interactive Brokers Activity Statement"),
                    (30, 725, "Account"),
                    (100, 725, "U1234567"),
                    (30, 700, "Trades"),
                    *_standard_trade_header(),
                    (38, 660, "USD"),
                    *_standard_trade_row(),
                    (30, 600, "Dividends"),
                    (38, 580, "Date", 8),
                    (107, 580, "Description", 8),
                    (355, 580, "Amount", 8),
                    (412, 580, "Date", 8),
                    (482, 580, "Description", 8),
                    (730, 580, "Amount", 8),
                    (38, 560, "USD"),
                    (412, 560, "CAD"),
                    (38, 540, "2024-01-03"),
                    (107, 540, "ABC(US0000000000) Cash Dividend"),
                    (355, 540, "3.00"),
                    (412, 540, "2024-01-04"),
                    (482, 540, "XYZ(US0000000001) Cash Dividend"),
                    (730, 540, "2.00"),
                ],
                [
                    (30, 750, "Interactive Brokers Activity Statement"),
                    (30, 700, "Withholding Tax"),
                    (38, 680, "Date", 8),
                    (107, 680, "Description", 8),
                    (335, 680, "Amount", 8),
                    (38, 660, "USD"),
                    (38, 640, "2024-01-03"),
                    (107, 640, "ABC(US0000000000) Dividend Tax"),
                    (335, 640, "-0.45"),
                ],
                [
                    (30, 750, "Interactive Brokers Activity Statement"),
                    (30, 700, "Deposits & Withdrawals"),
                    (38, 680, "Date", 8),
                    (107, 680, "Description", 8),
                    (355, 680, "Amount", 8),
                    (38, 660, "CAD"),
                    (38, 640, "2024-01-05"),
                    (107, 640, "Contribution"),
                    (355, 640, "100.00"),
                ],
            ],
        )

    def test_extracts_trades_dividends_and_taxes_with_audit_data(self):
        result = parse_file(self.path)

        self.assertEqual(result.issues, [])
        self.assertEqual(
            [item.type for item in result.transactions],
            ["buy", "dividend", "dividend", "withholding_tax", "deposit"],
        )
        trade, dividend, cad_dividend, tax, deposit = result.transactions
        self.assertEqual(trade.broker, "IBKR")
        self.assertEqual(trade.account_id, "U1234567")
        self.assertEqual(trade.source_format, "ibkr_activity_pdf")
        self.assertEqual(trade.date, "2024-01-02T09:30:00")
        self.assertEqual(trade.quantity, Decimal("2"))
        self.assertEqual(trade.trade_amount, Decimal("-20.00"))
        self.assertEqual(trade.fees, Decimal("-0.50"))
        self.assertEqual(trade.currency, "USD")
        self.assertTrue(trade.is_drip)
        self.assertEqual(trade.source_reference, "statement.pdf:p1:r1")
        self.assertIn("2024-01-02", trade.original_values["source_text"])
        self.assertEqual(dividend.symbol, "ABC")
        self.assertEqual(dividend.trade_amount, Decimal("3.00"))
        self.assertEqual(cad_dividend.currency, "CAD")
        self.assertEqual(cad_dividend.symbol, "XYZ")
        self.assertEqual(tax.type, "withholding_tax")
        self.assertEqual(tax.taxes, Decimal("-0.45"))
        self.assertEqual(tax.source_reference, "statement.pdf:p2:r1")
        self.assertEqual(deposit.type, "deposit")
        self.assertEqual(deposit.symbol, "")
        self.assertEqual(deposit.trade_amount, Decimal("100.00"))
        self.assertEqual(deposit.currency, "CAD")
        self.assertEqual(
            len({item.source_reference for item in result.transactions}),
            len(result.transactions),
        )

    def test_extracts_alternate_trade_layout_with_timestamp(self):
        alternate_path = Path(self.temp_dir.name) / "alternate.pdf"
        _write_text_pdf(alternate_path, [_simple_trade_page()])

        result = parse_file(alternate_path)

        self.assertEqual(result.issues, [])
        self.assertEqual(len(result.transactions), 1)
        trade = result.transactions[0]
        self.assertEqual(trade.type, "buy")
        self.assertEqual(trade.symbol, "XYZ")
        self.assertEqual(trade.date, "2024-02-01T10:15:00")
        self.assertEqual(trade.trade_amount, Decimal("-15.00"))
        self.assertEqual(trade.currency, "USD")
        self.assertEqual(trade.description, "XYZ stock")

    def test_exports_pdf_records_and_detects_csv_pdf_overlap(self):
        parsed = parse_file(self.path)
        csv_trade = parsed.transactions[0]
        csv_trade = replace(
            csv_trade,
            source_format="ibkr_activity_csv",
            source_document_id="different-csv-document",
            source_reference="statement.csv:3",
            description="IBKR trade (Stocks)",
        )

        with tempfile.TemporaryDirectory() as output_dir:
            files = export_transactions([*parsed.transactions, csv_trade], output_dir)
            self.assertIn("account_level.csv", [path.name for path in files])
            self.assertIn("XYZ.csv", [path.name for path in files])
            with files[0].open(newline="", encoding="utf-8") as file:
                transactions = [
                    row
                    for row in csv.DictReader(file)
                    if row["record_kind"] == "transaction"
                ]

        self.assertEqual(len(transactions), 4)
        overlap = [row for row in transactions if row["date"] == "2024-01-02T09:30:00"]
        self.assertEqual(len(overlap), 2)
        self.assertTrue(all(row["possible_duplicate"] == "true" for row in overlap))

    def test_repeated_pdf_import_deduplicates_same_source_rows(self):
        parsed = parse_file(self.path)

        with tempfile.TemporaryDirectory() as output_dir:
            files = export_transactions(parsed.transactions, output_dir)
            export_transactions(parse_file(self.path).transactions, output_dir)
            total_transactions = 0
            for path in files:
                with path.open(newline="", encoding="utf-8") as file:
                    total_transactions += sum(
                        row["record_kind"] == "transaction"
                        for row in csv.DictReader(file)
                    )

        self.assertEqual(total_transactions, len(parsed.transactions))

    def test_rejects_non_statement_and_unextractable_pdfs(self):
        unsupported_path = Path(self.temp_dir.name) / "unsupported.pdf"
        _write_text_pdf(unsupported_path, [[(30, 700, "Portfolio Overview")]])
        with self.assertRaises(UnsupportedFormatError):
            parse_file(unsupported_path)

        scanned_path = Path(self.temp_dir.name) / "scanned.pdf"
        _write_text_pdf(scanned_path, [[]])
        with self.assertRaisesRegex(UnsupportedFormatError, "no extractable text"):
            parse_file(scanned_path)

    def test_reports_malformed_trade_rows_instead_of_importing_them(self):
        malformed_path = Path(self.temp_dir.name) / "malformed.pdf"
        _write_text_pdf(
            malformed_path,
            [
                [
                    (30, 750, "Interactive Brokers Activity Statement"),
                    (30, 700, "Trades"),
                    *_standard_trade_header(),
                    (38, 660, "USD"),
                    *_standard_trade_row(amount="not-an-amount"),
                ]
            ],
        )

        result = parse_file(malformed_path)

        self.assertEqual(result.transactions, [])
        self.assertEqual(len(result.issues), 1)
        self.assertIn("missing a symbol, quantity, price, or proceeds", result.issues[0].message)


if __name__ == "__main__":
    unittest.main()
