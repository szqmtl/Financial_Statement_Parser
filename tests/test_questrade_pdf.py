"""Tests for position-aware Questrade historical statement PDF imports."""

import csv
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from financial_csv_parser.exporter import export_transactions
from financial_csv_parser.models import Transaction
from financial_csv_parser.parser import UnsupportedFormatError, parse_file


def _pdf_text(value):
    """Escape a plain text value for a minimal PDF text operator."""

    return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _write_text_pdf(path, pages):
    """Write simple text-only PDF pages for parser tests without real statements."""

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


def _header():
    return [
        (20, 570, "Trans", 7),
        (43, 570, "Date.1", 7),
        (76, 570, "Settle", 7),
        (101, 570, "Date.1", 7),
        (130, 570, "Activity", 7),
        (162, 570, "Type", 7),
        (190, 570, "Symbol", 7),
        (240, 570, "Description", 7),
        (500, 600, "CAD"),
        (640, 600, "USD"),
    ]


def _trade(date, activity, quantity, gross, commission, y=530):
    return [
        (25, y, date),
        (86, y, "02-18-2021"),
        (160, y, activity),
        (187, y, "ABC"),
        (236, y, "ACME WE ACTED AS AGENT"),
        (400, y, str(quantity)),
        (584, y, "10.00"),
        (618, y, str(gross)),
        (666, y, str(commission)),
        (712, y, str(Decimal(gross) + Decimal(commission))),
    ]


def _cad_trade(date, y):
    return [
        (25, y, date),
        (86, y, "02-22-2021"),
        (160, y, "Sell"),
        (187, y, "ABC"),
        (236, y, "ACME WE ACTED AS AGENT"),
        (400, y, "1"),
        (430, y, "10.00"),
        (459, y, "10.00"),
        (499, y, "-1.00"),
        (544, y, "9.00"),
    ]


def _statement_pages():
    first_page = [
        (460, 630, "Account"),
        (510, 630, "12345678"),
        *_header(),
        *_trade("02-15-2021", "Buy", "2", "-20.00", "-1.00", y=530),
        (25, 490, "02-16-2021"),
        (86, 490, "02-18-2021"),
        (160, 490, "DIV"),
        (187, 490, "A123456"),
        (236, 490, "ACME CASH DIV ON 10 SHS"),
        (236, 478, "FOR 10 SHARES"),
        (712, 490, "3.00"),
    ]
    second_page = [
        *_header(),
        *_trade("02-20-2021", "Sell", "1", "10.00", "-1.00"),
        *_cad_trade("02-21-2021", 490),
        (25, 450, "Summary"),
        (240, 450, "Statement totals"),
    ]
    return [first_page, second_page]


class QuestradePdfTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.path = Path(self.temp_dir.name) / "statement.pdf"
        _write_text_pdf(self.path, _statement_pages())

    def test_extracts_transactions_across_pages_and_resolves_description_symbols(self):
        result = parse_file(self.path)

        self.assertEqual(result.issues, [])
        self.assertEqual(
            [item.type for item in result.transactions],
            ["buy", "dividend", "sell", "sell"],
        )
        buy, dividend, sell, cad_sell = result.transactions
        self.assertEqual(buy.source_format, "questrade_historical_pdf")
        self.assertEqual(buy.account_id, "12345678")
        self.assertEqual(buy.date, "2021-02-15")
        self.assertEqual(buy.quantity, Decimal("2"))
        self.assertEqual(buy.price, Decimal("10.00"))
        self.assertEqual(buy.trade_amount, Decimal("-20.00"))
        self.assertEqual(buy.fees, Decimal("-1.00"))
        self.assertEqual(buy.source_reference, "statement.pdf:p1:r1")
        self.assertEqual(dividend.symbol, "ABC")
        self.assertIn("FOR 10 SHARES", dividend.description)
        self.assertEqual(dividend.original_values["values"][1], "02-18-2021")
        self.assertEqual(sell.source_reference, "statement.pdf:p2:r1")
        self.assertEqual(sell.account_id, "12345678")
        self.assertEqual(sell.quantity, Decimal("-1"))
        self.assertEqual(sell.original_values["values"][5], "1")
        self.assertEqual(cad_sell.source_reference, "statement.pdf:p2:r2")
        self.assertEqual(cad_sell.currency, "CAD")
        self.assertEqual(cad_sell.trade_amount, Decimal("10.00"))
        self.assertNotIn("Statement totals", cad_sell.description)

    def test_does_not_import_csv_pdf_overlap_and_marks_both_for_review(self):
        parsed = parse_file(self.path)
        csv_trade = Transaction(
            date="2021-02-15",
            type="buy",
            quantity=Decimal("2"),
            price=Decimal("10.00"),
            trade_amount=Decimal("-20.00"),
            currency="USD",
            fees=Decimal("-1.00"),
            fee_currency="USD",
            broker="Questrade",
            account_id="12345678",
            source_document_id="csv-document",
            source_format="questrade_activity_csv",
            symbol="ABC",
            description="ACME stock purchase",
            source_reference="activities.csv:2",
        )

        with tempfile.TemporaryDirectory() as output_dir:
            files = export_transactions(parsed.transactions, output_dir)
            export_transactions(parsed.transactions, output_dir)
            export_transactions([csv_trade], output_dir)
            with files[0].open(newline="", encoding="utf-8") as output_file:
                transactions = [
                    row
                    for row in csv.DictReader(output_file)
                    if row["record_kind"] == "transaction"
                ]

        self.assertEqual(len(transactions), 5)
        overlap = [row for row in transactions if row["date"] == "2021-02-15"]
        self.assertEqual(len(overlap), 2)
        self.assertTrue(all(row["possible_duplicate"] == "true" for row in overlap))

    def test_rejects_scanned_and_unrecognized_pdf_layouts(self):
        empty_path = Path(self.temp_dir.name) / "scanned.pdf"
        _write_text_pdf(empty_path, [[]])
        with self.assertRaisesRegex(UnsupportedFormatError, "no extractable text"):
            parse_file(empty_path)

        unsupported_path = Path(self.temp_dir.name) / "unsupported.pdf"
        _write_text_pdf(unsupported_path, [[(30, 600, "Portfolio summary only")]])
        with self.assertRaisesRegex(UnsupportedFormatError, "no supported"):
            parse_file(unsupported_path)

    def test_reports_unsupported_activity_and_ambiguous_account_identity(self):
        unknown_activity_path = Path(self.temp_dir.name) / "unknown-activity.pdf"
        _write_text_pdf(
            unknown_activity_path,
            [[*_header(), *_trade("02-15-2021", "Other", "1", "-20.00", "-1.00")]],
        )
        unknown_result = parse_file(unknown_activity_path)
        self.assertEqual(unknown_result.transactions, [])
        self.assertEqual(len(unknown_result.issues), 1)
        self.assertIn("unrecognized or ambiguous", unknown_result.issues[0].message)

        ambiguous_account_path = Path(self.temp_dir.name) / "ambiguous-account.pdf"
        _write_text_pdf(
            ambiguous_account_path,
            [
                [
                    (460, 630, "Account"),
                    (510, 630, "12345678"),
                    (600, 630, "Account"),
                    (650, 630, "23456789"),
                    *_header(),
                    *_trade("02-15-2021", "Buy", "1", "-20.00", "-1.00"),
                ]
            ],
        )
        account_result = parse_file(ambiguous_account_path)
        self.assertEqual(account_result.transactions, [])
        self.assertEqual(len(account_result.issues), 1)
        self.assertIn("multiple account numbers", account_result.issues[0].message)


if __name__ == "__main__":
    unittest.main()
