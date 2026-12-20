import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from local_cpa.cli import main as cli_main
from local_cpa.mcp_server import (
    LEDGER_WRITE_TOOLS,
    MCP_TOOLS,
    handle_tool_call,
    resolve_confined_1099b_export_path,
)
from local_cpa.smb_chat_tools import SMB_ASK_TOOLS
from local_cpa.tax_1099b import (
    BrokerSummaryTotals,
    Lot1099B,
    classify_holding_period,
    classify_lot,
    export_1099b_csv_bundle,
    export_1099b_txf,
    export_1099b_xlsx,
    mask_account_number,
    parse_1099b_csv,
    parse_1099b_txf,
    parse_1099b_xlsx,
    parse_exact_cents,
    render_1099b_markdown,
    scrub_pii_text,
    split_1099b_input,
    split_1099b_lots,
)


def _build_synthetic_broker_xlsx(dest: Path) -> None:
    """Create a minimal real `.xlsx` with Excel serial dates (numFmtId=14) and banner rows."""
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        "<sheets>"
        '<sheet name="Short-Term Covered" sheetId="1" r:id="rId1"/>'
        '<sheet name="Long-Term Noncovered" sheetId="2" r:id="rId2"/>'
        "</sheets></workbook>"
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rIdStyles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
        "</Relationships>"
    )
    # xf index 0 = general, xf index 1 = built-in date numFmtId 14
    styles = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<cellXfs count="2">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>'
        '<xf numFmtId="14" fontId="0" fillId="0" borderId="0" applyNumberFormat="1"/>'
        "</cellXfs></styleSheet>"
    )
    # Serial 45672 = 2025-01-15, Serial 45762 = 2025-04-15 (Excel 1900 date system: 1899-12-30 + days)
    sheet1 = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        '<row r="1"><c r="A1" t="inlineStr"><is><t>Form 1099-B Statement — Account 9988-7766</t></is></c></row>'
        '<row r="2"><c r="A2" t="inlineStr"><is><t>Taxpayer Name: Jane Doe 123 Main St</t></is></c></row>'
        '<row r="4">'
        '<c r="A4" t="inlineStr"><is><t>Description</t></is></c>'
        '<c r="B4" t="inlineStr"><is><t>Date Acquired</t></is></c>'
        '<c r="C4" t="inlineStr"><is><t>Date Sold</t></is></c>'
        '<c r="D4" t="inlineStr"><is><t>Proceeds</t></is></c>'
        '<c r="E4" t="inlineStr"><is><t>Cost Basis</t></is></c>'
        '<c r="F4" t="inlineStr"><is><t>Wash Sale</t></is></c>'
        "</row>"
        '<row r="5">'
        '<c r="A5" t="inlineStr"><is><t>10 SH MSFT</t></is></c>'
        '<c r="B5" s="1"><v>45672</v></c>'
        '<c r="C5" s="1"><v>45762</v></c>'
        '<c r="D5"><v>4200.00</v></c>'
        '<c r="E5"><v>4000.00</v></c>'
        '<c r="F5"><v>0.00</v></c>'
        "</row>"
        "</sheetData></worksheet>"
    )
    # Serial 43831 = 2020-01-01, Serial 45800 = 2025-05-23
    sheet2 = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        '<row r="1">'
        '<c r="A1" t="inlineStr"><is><t>Description</t></is></c>'
        '<c r="B1" t="inlineStr"><is><t>Date Acquired</t></is></c>'
        '<c r="C1" t="inlineStr"><is><t>Date Sold</t></is></c>'
        '<c r="D1" t="inlineStr"><is><t>Proceeds</t></is></c>'
        '<c r="E1" t="inlineStr"><is><t>Cost Basis</t></is></c>'
        "</row>"
        '<row r="2">'
        '<c r="A2" t="inlineStr"><is><t>50 SH VTI</t></is></c>'
        '<c r="B2" s="1"><v>43831</v></c>'
        '<c r="C2" s="1"><v>45800</v></c>'
        '<c r="D2"><v>15000.00</v></c>'
        '<c r="E2"><v>9000.00</v></c>'
        "</row>"
        "</sheetData></worksheet>"
    )
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/styles.xml", styles)
        zf.writestr("xl/worksheets/sheet1.xml", sheet1)
        zf.writestr("xl/worksheets/sheet2.xml", sheet2)


class TestTax1099BSplitter(unittest.TestCase):
    def test_rev_rul_66_7_and_irc_1223_holding_periods(self) -> None:
        # Reverse leap-year (last day of Feb 2023 -> leap day 2024-02-29 is SHORT-TERM!)
        self.assertEqual(classify_holding_period("2023-02-28", "2024-02-29"), ("short", False, False))
        self.assertEqual(classify_holding_period("2023-02-28", "2024-03-01"), ("long", False, False))

        # Leap-day acquisition (2024-02-29 -> 2025-02-28 is SHORT-TERM, 2025-03-01 is LONG-TERM)
        self.assertEqual(classify_holding_period("2024-02-29", "2025-02-28"), ("short", False, False))
        self.assertEqual(classify_holding_period("2024-02-29", "2025-03-01"), ("long", False, False))

        # Mid-month anniversary (exact 1 year = SHORT-TERM; +1 day = LONG-TERM)
        self.assertEqual(classify_holding_period("2024-03-15", "2025-03-15"), ("short", False, False))
        self.assertEqual(classify_holding_period("2024-03-15", "2025-03-16"), ("long", False, False))

        # Year-end last day of Dec
        self.assertEqual(classify_holding_period("2023-12-31", "2024-12-31"), ("short", False, False))
        self.assertEqual(classify_holding_period("2023-12-31", "2025-01-01"), ("long", False, False))

        # IRC § 1223(9) INHERITED property = automatically LONG-TERM
        self.assertEqual(classify_holding_period("INHERITED", "2025-02-01"), ("long", True, False))

        # Inverted dates (short-sale / bad mapping)
        self.assertEqual(classify_holding_period("2025-06-01", "2025-05-01"), ("unknown", False, True))

        # Wash-sale tacking (IRC § 1223(3)): explicit broker "long" overrides 6-month dates with advisory
        # Unconfirmed broker="long" with short-term dates MUST route to exceptions (NEEDS_FACTS)!
        lot_unconfirmed = Lot1099B(
            lot_id="ws-conflict",
            description="10 SH AAPL",
            date_acquired="2024-03-15",
            date_sold="2025-03-15",  # Exactly 1 year = SHORT-TERM under Rev. Rul. 66-7
            term="long",
            basis_reported_to_irs=True,
            proceeds_cents=200_000,
            cost_basis_cents=150_000,
        )
        res_unconf = classify_lot(lot_unconfirmed, tax_year=2025)
        self.assertEqual(res_unconf.bucket, "exceptions")
        self.assertIn("TERM_DATE_CONFLICT_REVIEW", res_unconf.exception_reasons)
        self.assertTrue(any(f.startswith("TERM_DATE_CONFLICT:") for f in res_unconf.advisory_flags))

        # Explicitly confirmed IRC § 1223(3) wash-sale tacking (`holding_period_tacked=True`) -> sched_d_8a + advisory
        lot_tacked = Lot1099B(
            lot_id="ws-tack",
            description="10 SH AAPL",
            date_acquired="2025-01-10",
            date_sold="2025-06-10",
            term="long",
            basis_reported_to_irs=True,
            proceeds_cents=200_000,
            cost_basis_cents=150_000,
            holding_period_tacked=True,
        )
        res_tack = classify_lot(lot_tacked, tax_year=2025)
        self.assertEqual(res_tack.bucket, "sched_d_8a")
        self.assertTrue(any(f.startswith("HOLDING_PERIOD_TACKED_CONFIRMED") for f in res_tack.advisory_flags))

    def test_term_date_conflict_surfaces_across_all_outputs_and_tacked_override(self) -> None:
        # Lot 1: Unconfirmed conflict (exact 1-year date labeled long) -> Tab 4 exceptions + warnings + MD + CSV + XLSX
        # Lot 2: Explicitly confirmed IRC § 1223(3) tacking -> Tab 2 sched_d_8a + Audit Advisories + warnings
        # Lot 3: Sub-cent decimal input -> surfaces SUBCENT_VALUES_ROUNDED warning + Audit Advisories
        res = split_1099b_input(
            lots_data=[
                {
                    "lot_id": "CONF-1",
                    "description": "10 SH AAPL",
                    "date_acquired": "2024-03-15",
                    "date_sold": "2025-03-15",
                    "term": "long",
                    "basis_reported_to_irs": True,
                    "proceeds": "2000.00",
                    "cost_basis": "1500.00",
                },
                {
                    "lot_id": "TACK-2",
                    "description": "10 SH MSFT",
                    "date_acquired": "2025-01-10",
                    "date_sold": "2025-06-10",
                    "term": "long",
                    "holding_period_tacked": True,
                    "basis_reported_to_irs": True,
                    "proceeds": "3000.00",
                    "cost_basis": "2000.00",
                },
                {
                    "lot_id": "SUB-3",
                    "description": "5 SH VOO",
                    "date_acquired": "2025-01-10",
                    "date_sold": "2025-04-10",
                    "term": "short",
                    "basis_reported_to_irs": True,
                    "proceeds": "1000.126",
                    "cost_basis": "900.00",
                },
            ],
            tax_year=2025,
        )

        # Overall status MUST flip to NEEDS_CPA_REVIEW (never silently READY!)
        self.assertEqual(res["overall_status"], "NEEDS_CPA_REVIEW")
        self.assertEqual([x["lot_id"] for x in res["buckets"]["exceptions"]], ["CONF-1"])
        self.assertEqual([x["lot_id"] for x in res["buckets"]["sched_d_8a"]], ["TACK-2"])
        self.assertEqual([x["lot_id"] for x in res["buckets"]["sched_d_1a"]], ["SUB-3"])

        # Top-level warnings must include all 3 notices
        self.assertTrue(any("TERM_DATE_CONFLICT_DETECTED" in w and "CONF-1" in w for w in res["warnings"]))
        self.assertTrue(any("HOLDING_PERIOD_TACKED_CONFIRMED" in w and "TACK-2" in w for w in res["warnings"]))
        self.assertTrue(any("SUBCENT_VALUES_ROUNDED" in w and "SUB-3" in w for w in res["warnings"]))

        # Markdown memo surfaces BOTH the Exceptions table and the Warnings section
        md = render_1099b_markdown(res)
        self.assertIn("Exceptions Requiring CPA Review", md)
        self.assertIn("CONF-1", md)
        self.assertIn("TERM_DATE_CONFLICT_REVIEW", md)
        self.assertIn("TERM_DATE_CONFLICT_DETECTED", md)

        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            xlsx_p = tdir / "audit_out.xlsx"
            export_1099b_xlsx(res, dest_path=xlsx_p)
            with zipfile.ZipFile(xlsx_p, "r") as zf:
                s1 = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
                s2 = zf.read("xl/worksheets/sheet2.xml").decode("utf-8")
                s4 = zf.read("xl/worksheets/sheet4.xml").decode("utf-8")
                self.assertIn("TERM_DATE_CONFLICT_DETECTED", s1)
                self.assertIn("HOLDING_PERIOD_TACKED_CONFIRMED", s2)
                self.assertIn("SUBCENT_ROUNDED:proceeds", s2)
                self.assertIn("TERM_DATE_CONFLICT_REVIEW", s4)

            csvs = export_1099b_csv_bundle(res, tdir / "csvs")
            sd_csv = Path(csvs["sched_d_direct_csv"]).read_text(encoding="utf-8")
            exc_csv = Path(csvs["exceptions_csv"]).read_text(encoding="utf-8")
            self.assertIn("advisory_flags", sd_csv)
            self.assertIn("HOLDING_PERIOD_TACKED_CONFIRMED", sd_csv)
            self.assertIn("SUBCENT_ROUNDED:proceeds", sd_csv)
            self.assertIn("TERM_DATE_CONFLICT_REVIEW", exc_csv)

    def test_schedule_d_exception_1_vs_form_8949_and_disqualifiers(self) -> None:
        lots = [
            # 1. Clean ST Covered -> sched_d_1a
            Lot1099B("L1", "10 SH AAPL", date_acquired="2025-01-10", date_sold="2025-04-10",
                     term="short", basis_reported_to_irs=True, proceeds_cents=200_000, cost_basis_cents=180_000),
            # 2. ST Covered WITH Wash Sale -> f8949_A (Code W inferred, +$500)
            Lot1099B("L2", "10 SH NVDA", date_acquired="2025-02-01", date_sold="2025-03-01",
                     term="short", basis_reported_to_irs=True, proceeds_cents=100_000, cost_basis_cents=150_000,
                     wash_sale_cents=50_000),
            # 3. ST Covered with explicit Code W even at $0.00 -> still disqualified from 1a -> f8949_A
            Lot1099B("L3", "5 SH META", date_acquired="2025-02-01", date_sold="2025-03-01",
                     term="short", basis_reported_to_irs=True, proceeds_cents=100_000, cost_basis_cents=90_000,
                     wash_sale_cents=0, adjustment_codes=("W",)),
            # 4. ST Non-Covered (known basis) -> f8949_B
            Lot1099B("L4", "10 SH XYZ", date_acquired="2025-01-01", date_sold="2025-05-01",
                     term="short", basis_reported_to_irs=False, proceeds_cents=50_000, cost_basis_cents=40_000),
            # 5. Clean LT Covered -> sched_d_8a
            Lot1099B("L5", "20 SH VOO", date_acquired="2020-01-10", date_sold="2025-06-10",
                     term="long", basis_reported_to_irs=True, proceeds_cents=1_000_000, cost_basis_cents=600_000),
            # 6. LT Non-Covered (known basis) -> f8949_E
            Lot1099B("L6", "100 SH KO", date_acquired="2005-01-01", date_sold="2025-07-01",
                     term="long", basis_reported_to_irs=False, proceeds_cents=600_000, cost_basis_cents=200_000),
            # 7. LT Covered Box 7 Loss Not Allowed -> f8949_D (Code L, +$200 disallowing -$200 loss -> $0 gain)
            Lot1099B("L7", "REORG CORP", date_acquired="2020-01-01", date_sold="2025-08-01",
                     term="long", basis_reported_to_irs=True, proceeds_cents=80_000, cost_basis_cents=100_000,
                     loss_not_allowed_box7=True),
            # 8. LT Covered Collectibles 28% (GLD) -> f8949_D + Schedule D Line 18 pickup (no fake code)
            Lot1099B("L8", "50 SH GLD", date_acquired="2020-01-01", date_sold="2025-09-01",
                     term="long", basis_reported_to_irs=True, proceeds_cents=1_200_000, cost_basis_cents=900_000,
                     is_collectible_28pct=True),
            # 9. LT Covered QSBS § 1202 -> f8949_D with Code Q
            Lot1099B("L9", "STARTUP INC", date_acquired="2018-01-01", date_sold="2025-10-01",
                     term="long", basis_reported_to_irs=True, proceeds_cents=500_000, cost_basis_cents=100_000,
                     is_qsbs_1202=True),
            # 10. RSU with Box 1e = $0 and Supplemental Basis = $10,000 -> f8949_A with Code B (-$10,000, gain $2,000)
            Lot1099B("L10", "100 SH RSU", date_acquired="2025-01-15", date_sold="2025-01-16",
                     term="short", basis_reported_to_irs=True, proceeds_cents=1_200_000, cost_basis_cents=0,
                     supplemental_basis_cents=1_000_000),
            # 11. Box 4 Federal Tax Withheld on clean LT lot -> stays sched_d_8a AND surfaces Box 4 pickup!
            Lot1099B("L11", "10 SH JNJ", date_acquired="2020-01-01", date_sold="2025-11-01",
                     term="long", basis_reported_to_irs=True, proceeds_cents=150_000, cost_basis_cents=100_000,
                     federal_tax_withheld_cents=36_000),
        ]

        res = split_1099b_lots(lots, tax_year=2025)
        self.assertEqual(res["totals"]["exceptions"]["lot_count"], 0)
        self.assertEqual([x["lot_id"] for x in res["buckets"]["sched_d_1a"]], ["L1"])
        self.assertEqual([x["lot_id"] for x in res["buckets"]["sched_d_8a"]], ["L5", "L11"])
        self.assertEqual([x["lot_id"] for x in res["buckets"]["f8949_A"]], ["L2", "L3", "L10"])
        self.assertEqual([x["lot_id"] for x in res["buckets"]["f8949_B"]], ["L4"])
        self.assertEqual([x["lot_id"] for x in res["buckets"]["f8949_D"]], ["L7", "L8", "L9"])
        self.assertEqual([x["lot_id"] for x in res["buckets"]["f8949_E"]], ["L6"])

        # Verify L7 Box 7 Code L disallowed the -$200 loss to $0
        l7 = next(x for x in res["buckets"]["f8949_D"] if x["lot_id"] == "L7")
        self.assertEqual(l7["adjustment_codes"], "L")
        self.assertEqual(l7["total_adjustment_cents"], 20_000)
        self.assertEqual(l7["form_8949_gain_loss_cents"], 0)

        # Verify L8 Collectibles 28% surfaced in pickups without fabricating a Col (f) code
        l8 = next(x for x in res["buckets"]["f8949_D"] if x["lot_id"] == "L8")
        self.assertEqual(l8["adjustment_codes"], "")
        self.assertEqual(res["pickups"]["collectibles_28pct"]["net_gain_loss_cents"], 300_000)

        # Verify L10 RSU Code B kept Box 1e=$0 in Col (e) and applied -$10,000 in Col (g) -> $2,000 gain
        l10 = next(x for x in res["buckets"]["f8949_A"] if x["lot_id"] == "L10")
        self.assertEqual(l10["adjustment_codes"], "B")
        self.assertEqual(l10["cost_basis_cents"], 0)
        self.assertEqual(l10["total_adjustment_cents"], -1_000_000)
        self.assertEqual(l10["form_8949_gain_loss_cents"], 200_000)

        # Verify Box 4 Federal Tax Withheld pickup
        self.assertEqual(res["pickups"]["box4_federal_tax_withheld_cents"], 36_000)

    def test_accrued_market_discount_irc_1276_a_1_exact_worksheet(self) -> None:
        # Case 1: Gain ($100) > Box 1f ($40) -> Col (g) = -$40, Sched B pickup = +$40, Capital Gain = $60
        l_full = Lot1099B("MD1", "CORP BOND A", date_acquired="2020-01-01", date_sold="2025-06-01",
                          term="long", basis_reported_to_irs=True,
                          proceeds_cents=110_000, cost_basis_cents=100_000, market_discount_cents=4_000,
                          reported_gain_loss_cents=10_000)  # Broker prints P - B without deducting Box 1f!
        # Case 2: Gain ($20) < Box 1f ($40) -> Capped at -$20 Col (g), Sched B pickup = +$20, Capital Gain = $0
        l_cap = Lot1099B("MD2", "CORP BOND B", date_acquired="2020-01-01", date_sold="2025-06-01",
                         term="long", basis_reported_to_irs=True,
                         proceeds_cents=102_000, cost_basis_cents=100_000, market_discount_cents=4_000)
        # Case 3: Sold at a loss (-$50) with Box 1f ($40) -> Col (g) = $0, Sched B pickup = $0 (NO fake -$90 loss!)
        l_loss = Lot1099B("MD3", "CORP BOND C", date_acquired="2020-01-01", date_sold="2025-06-01",
                          term="long", basis_reported_to_irs=True,
                          proceeds_cents=95_000, cost_basis_cents=100_000, market_discount_cents=4_000)
        # Case 4: § 1278(b) election -> routed to exceptions (MARKET_DISCOUNT_AMBIGUOUS)
        l_elec = Lot1099B("MD4", "CORP BOND D", date_acquired="2020-01-01", date_sold="2025-06-01",
                          term="long", basis_reported_to_irs=True,
                          proceeds_cents=110_000, cost_basis_cents=100_000, market_discount_cents=4_000,
                          sec_1278b_election=True)

        res = split_1099b_lots([l_full, l_cap, l_loss, l_elec], tax_year=2025)
        md1 = next(x for x in res["buckets"]["f8949_D"] if x["lot_id"] == "MD1")
        self.assertEqual(md1["adjustment_codes"], "D")
        self.assertEqual(md1["market_discount_col_g_cents"], -4_000)
        self.assertEqual(md1["form_8949_gain_loss_cents"], 6_000)
        self.assertEqual(md1["sched_b_ordinary_interest_cents"], 4_000)

        md2 = next(x for x in res["buckets"]["f8949_D"] if x["lot_id"] == "MD2")
        self.assertEqual(md2["market_discount_col_g_cents"], -2_000)
        self.assertEqual(md2["form_8949_gain_loss_cents"], 0)
        self.assertEqual(md2["sched_b_ordinary_interest_cents"], 2_000)

        # MD3 sold at loss: $0 Col (g) -> clean Box D (or advisories), zero Sched B pickup, -$50 capital loss preserved
        md3 = next(x for x in res["buckets"]["sched_d_8a"] if x["lot_id"] == "MD3")
        self.assertEqual(md3["market_discount_col_g_cents"], 0)
        self.assertEqual(md3["form_8949_gain_loss_cents"], -5_000)
        self.assertEqual(md3["sched_b_ordinary_interest_cents"], 0)

        # Total Schedule B pickup = $40 + $20 = $60 (MD4 exception NOT included!)
        self.assertEqual(res["pickups"]["sched_b_ordinary_interest_cents"], 6_000)
        self.assertEqual(res["buckets"]["exceptions"][0]["lot_id"], "MD4")
        self.assertIn("MARKET_DISCOUNT_AMBIGUOUS", res["buckets"]["exceptions"][0]["exception_reasons"])

    def test_all_needs_facts_and_hard_exclusions(self) -> None:
        bad_lots = [
            Lot1099B("E1", "FUTURES ES", date_acquired="2025-01-01", date_sold="2025-02-01",
                     term="short", basis_reported_to_irs=True, proceeds_cents=10_000, cost_basis_cents=8_000,
                     is_section_1256=True),
            Lot1099B("E2", "FX 988", date_acquired="2025-01-01", date_sold="2025-02-01",
                     term="short", basis_reported_to_irs=True, proceeds_cents=10_000, cost_basis_cents=8_000,
                     is_ordinary=True),
            Lot1099B("E3", "QOF FUND", date_acquired="2020-01-01", date_sold="2025-02-01",
                     term="long", basis_reported_to_irs=True, proceeds_cents=50_000, cost_basis_cents=40_000,
                     is_qof=True),
            Lot1099B("E4", "BTC 1099-DA", date_acquired="2025-01-01", date_sold="2025-02-01",
                     term="short", basis_reported_to_irs=True, proceeds_cents=50_000, cost_basis_cents=40_000,
                     is_digital_asset_1099da=True),
            Lot1099B("E5", "MISSING BASIS", date_acquired="2008-01-01", date_sold="2025-02-01",
                     term="long", basis_reported_to_irs=False, proceeds_cents=50_000, cost_basis_cents=None),
            Lot1099B("E6", "ZERO BASIS RSU", date_acquired="2025-01-01", date_sold="2025-02-01",
                     term="short", basis_reported_to_irs=True, proceeds_cents=50_000, cost_basis_cents=0),
            Lot1099B("E7", "NEG PROCEEDS OPT", date_acquired="2025-01-01", date_sold="2025-02-01",
                     term="short", basis_reported_to_irs=True, proceeds_cents=-5_000, cost_basis_cents=1_000),
            Lot1099B("E8", "GROSS BOX 6", date_acquired="2025-01-01", date_sold="2025-02-01",
                     term="short", basis_reported_to_irs=True, proceeds_cents=50_000, cost_basis_cents=40_000,
                     gross_proceeds_reported=True),
            Lot1099B("E9", "PRIOR YEAR SALE", date_acquired="2023-01-01", date_sold="2024-12-31",
                     term="long", basis_reported_to_irs=True, proceeds_cents=50_000, cost_basis_cents=40_000),
            Lot1099B("E10", "MATH MISMATCH", date_acquired="2025-01-01", date_sold="2025-03-01",
                     term="short", basis_reported_to_irs=True, proceeds_cents=50_000, cost_basis_cents=40_000,
                     reported_gain_loss_cents=99_999),
            Lot1099B("E11", "VARIOUS UNKNOWN", date_acquired="VARIOUS", date_sold="2025-03-01",
                     term="unknown", basis_reported_to_irs=None, proceeds_cents=50_000, cost_basis_cents=40_000),
        ]
        res = split_1099b_lots(bad_lots, tax_year=2025)
        self.assertEqual(res["totals"]["exceptions"]["lot_count"], len(bad_lots))
        self.assertEqual(res["tie_out"]["level1_row_math_mismatches"], 1)
        by_id = {x["lot_id"]: set(x["exception_reasons"]) for x in res["buckets"]["exceptions"]}
        self.assertIn("SECTION_1256_FORM_6781", by_id["E1"])
        self.assertIn("ORDINARY_GAIN_LOSS", by_id["E2"])
        self.assertIn("QOF_FORM_8997_REQUIRED", by_id["E3"])
        self.assertIn("DIGITAL_ASSET_1099DA", by_id["E4"])
        self.assertIn("NONCOVERED_MISSING_BASIS", by_id["E5"])
        self.assertIn("ZERO_COST_BASIS_REVIEW", by_id["E6"])
        self.assertIn("NEGATIVE_PROCEEDS_REVIEW", by_id["E7"])
        self.assertIn("GROSS_PROCEEDS_BOX6_REVIEW", by_id["E8"])
        self.assertIn("OUT_OF_TAX_YEAR", by_id["E9"])
        self.assertIn("ROW_MATH_MISMATCH", by_id["E10"])
        self.assertIn("MISSING_TERM", by_id["E11"])
        self.assertIn("MISSING_BASIS_REPORTED_FLAG", by_id["E11"])

    def test_csv_inline_subtotals_not_double_counted_and_unofficial_flag(self) -> None:
        csv_text = "\n".join([
            "Charles Schwab Realized Gain/Loss — Account 1122-3344",
            "Taxpayer Name: Bob Smith SSN: 123-45-6789 Payer EIN: 94-1737782",
            "Short-Term Transactions for Which Basis Is Reported to the IRS (Box A)",
            "Description,Symbol,CUSIP,Date Acquired,Date Sold,Proceeds,Cost Basis,Wash Sale Loss Disallowed,Gain/Loss",
            "10 SH AAPL,AAPL,037833100,01/10/2025,04/10/2025,$2000.00,$1800.00,$0.00,$200.00",
            "10 SH NVDA,NVDA,67066G104,02/01/2025,03/01/2025,$1000.00,$1500.00,$500.00,$0.00",
            "Total Short-Term Covered,,,,,\"$3,000.00\",\"$3,300.00\",\"$500.00\",\"$200.00\"",
            "Long-Term Transactions for Which Basis Is NOT Reported to the IRS (Box E)",
            "50 SH KO,KO,191216100,01/01/2008,07/01/2025,$3000.00,$1000.00,$0.00,$2000.00",
            "Total Long-Term Noncovered,,,,,\"$3,000.00\",\"$1,000.00\",\"$0.00\",\"$2,000.00\"",
            "Grand Total,,,,,\"$6,000.00\",\"$4,300.00\",\"$500.00\",\"$2,200.00\"",
            "Disclaimer: Consult your tax advisor.",
        ])
        res = split_1099b_input(csv_text=csv_text, tax_year=2025)
        # Must parse EXACTLY 3 lots (NOT 6 — subtotals captured as Level 3 summary!)
        self.assertEqual(res["totals"]["all_input_lots"]["lot_count"], 3)
        self.assertEqual(res["totals"]["all_input_lots"]["proceeds_cents"], 600_000)
        self.assertEqual(res["tie_out"]["level3_broker_summary"]["status"], "TIED_EXACT")
        # Flagged as unofficial Realized Gain/Loss CSV!
        self.assertEqual(res["source_trust"], "UNOFFICIAL_GAIN_LOSS_CSV")
        self.assertTrue(any("UNOFFICIAL_GAIN_LOSS_CSV_NOT_1099B" in w for w in res["warnings"]))
        # CUSIP 037833100 preserved; Account masked; Payer EIN preserved; SSN absent!
        aapl = res["buckets"]["sched_d_1a"][0]
        self.assertEqual(aapl["cusip"], "037833100")
        self.assertEqual(aapl["account_masked"], "****3344")
        self.assertEqual(aapl["payer_ein"], "94-1737782")
        self.assertNotIn("123-45-6789", json.dumps(res))
        self.assertNotIn("Bob Smith", json.dumps(res))

    def test_level3_rounding_bound_and_material_variance_failure(self) -> None:
        lots = [
            Lot1099B("R1", "SH A", date_acquired="2025-01-01", date_sold="2025-02-01",
                     term="short", basis_reported_to_irs=True, proceeds_cents=100_00, cost_basis_cents=80_00),
            Lot1099B("R2", "SH B", date_acquired="2025-01-01", date_sold="2025-02-01",
                     term="short", basis_reported_to_irs=True, proceeds_cents=100_00, cost_basis_cents=80_00),
        ]
        # 2 lots -> max rounding bound = ceil(2/2) = 1 cent. 1-cent diff with matching count -> WARNING
        s_round = BrokerSummaryTotals(grand_total={"lot_count": 2, "proceeds_cents": 200_01})
        res_warn = split_1099b_lots(lots, tax_year=2025, broker_summary=s_round)
        self.assertEqual(res_warn["tie_out"]["level3_broker_summary"]["status"], "TIED_WITH_ROUNDING_WARNING")
        self.assertEqual(res_warn["overall_status"], "TIED_WITH_ROUNDING_WARNING")

        # 2-cent diff exceeds ceil(2/2)=1 -> HARD FAIL (never silently passes dropped fractional lots!)
        s_bad = BrokerSummaryTotals(grand_total={"lot_count": 2, "proceeds_cents": 200_02})
        res_fail = split_1099b_lots(lots, tax_year=2025, broker_summary=s_bad)
        self.assertEqual(res_fail["tie_out"]["level3_broker_summary"]["status"], "UNTIED_VARIANCE")
        self.assertEqual(res_fail["overall_status"], "FAILED_TIE_OUT")

    def test_xlsx_input_serial_dates_and_multi_sheet_and_xlsx_export_formulas(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src_xlsx = Path(td) / "broker_1099b.xlsx"
            _build_synthetic_broker_xlsx(src_xlsx)
            res = split_1099b_input(file_path=src_xlsx, tax_year=2025)
            self.assertEqual(res["totals"]["all_input_lots"]["lot_count"], 2)
            # Sheet 1 MSFT: serial 45672 -> 2025-01-15, serial 45762 -> 2025-04-15 -> sched_d_1a
            msft = res["buckets"]["sched_d_1a"][0]
            self.assertEqual(msft["date_acquired"], "2025-01-15")
            self.assertEqual(msft["date_sold"], "2025-04-15")
            # Sheet 2 VTI: Long-Term Noncovered -> f8949_E
            vti = res["buckets"]["f8949_E"][0]
            self.assertEqual(vti["date_acquired"], "2020-01-01")
            self.assertEqual(vti["date_sold"], "2025-05-23")

            # Export standardized 4-tab .xlsx workpaper and inspect XML!
            out_xlsx = Path(td) / "workpaper_1099b.xlsx"
            export_1099b_xlsx(res, dest_path=out_xlsx)
            if os.name == "posix":
                mode = stat.S_IMODE(os.stat(out_xlsx).st_mode)
                self.assertEqual(mode, 0o600)

            with zipfile.ZipFile(out_xlsx, "r") as zf:
                s1_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
                # Digit-prefixed sheet names MUST be single-quoted in cross-sheet formulas!
                self.assertIn("COUNTIF('2_SchedD_Direct_1a_8a'!$A$2:$A$2,\"sched_d_1a\")", s1_xml)
                self.assertIn("SUMIF('3_Form_8949_Itemized'!$A$2:$A$2,\"f8949_E\",'3_Form_8949_Itemized'!$H$2:$H$2)", s1_xml)
                # formula_int_cell must cache integer "1" (NOT "0.01"!)
                self.assertIn("<f>COUNTIF('2_SchedD_Direct_1a_8a'!$A$2:$A$2,\"sched_d_1a\")</f><v>1</v>", s1_xml)

            # Empty detail tabs guard (all lots in exceptions -> Tabs 2 & 3 empty -> no D2:D1 reversed ranges!)
            empty_res = split_1099b_lots([
                Lot1099B("X1", "=CMD|' /C calc'!A0", date_acquired="VARIOUS", date_sold="2025-05-01",
                         term="unknown", basis_reported_to_irs=None, proceeds_cents=100_00, cost_basis_cents=None)
            ], tax_year=2025)
            out_empty = Path(td) / "empty_detail.xlsx"
            export_1099b_xlsx(empty_res, dest_path=out_empty)
            with zipfile.ZipFile(out_empty, "r") as zf:
                s1_e = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
                s4_e = zf.read("xl/worksheets/sheet4.xml").decode("utf-8")
                self.assertNotIn(":$A$1", s1_e)  # No reversed $A$2:$A$1!
                self.assertIn("'=CMD|", s4_e)     # Formula injection neutralized!

    def test_txf_v042_parse_pre_v042_refusal_and_lossless_export(self) -> None:
        # Pre-V042 must set basis_reported_to_irs=None -> exceptions!
        txf_v041 = "V041\nATest\n^\nTD\nN321\nC1\nL1\nP10 SH AAPL\nD01/10/2025\nD04/10/2025\n$1000.00\n$1200.00\n^\n"
        res_old = split_1099b_input(txf_text=txf_v041, tax_year=2025)
        self.assertEqual(res_old["totals"]["exceptions"]["lot_count"], 1)
        self.assertIn("MISSING_BASIS_REPORTED_FLAG", res_old["buckets"]["exceptions"][0]["exception_reasons"])

        # V042 inverted money order ($1 = basis $1500, $2 = proceeds $1000, $3 = wash $500)
        txf_v042 = "V042\nATest\n^\nTD\nN321\nC1\nL1\nP10 SH NVDA\nD02/01/2025\nD03/01/2025\n$1500.00\n$1000.00\n$500.00\n^\n"
        res_v42 = split_1099b_input(txf_text=txf_v042, tax_year=2025)
        nvda = res_v42["buckets"]["f8949_A"][0]
        self.assertEqual(nvda["cost_basis_cents"], 150_000)
        self.assertEqual(nvda["proceeds_cents"], 100_000)
        self.assertEqual(nvda["wash_sale_col_g_cents"], 50_000)
        self.assertEqual(nvda["form_8949_gain_loss_cents"], 0)

        # Lossless TXF export refuses Code D / Code B / Collectibles lots while exporting pure Wash Sale!
        mixed = split_1099b_lots([
            Lot1099B("W1", "10 SH NVDA", date_acquired="2025-02-01", date_sold="2025-03-01",
                     term="short", basis_reported_to_irs=True, proceeds_cents=100_000, cost_basis_cents=150_000,
                     wash_sale_cents=50_000),
            Lot1099B("D1", "BOND MD", date_acquired="2020-01-01", date_sold="2025-06-01",
                     term="long", basis_reported_to_irs=True, proceeds_cents=110_000, cost_basis_cents=100_000,
                     market_discount_cents=4_000),
            Lot1099B("C1", "50 SH GLD", date_acquired="2020-01-01", date_sold="2025-06-01",
                     term="long", basis_reported_to_irs=True, proceeds_cents=120_000, cost_basis_cents=90_000,
                     is_collectible_28pct=True),
        ], tax_year=2025)
        txf_out, refused = export_1099b_txf(mixed)
        self.assertIn("N321\nC1\nL1\nP10 SH NVDA\nD02/01/2025\nD03/01/2025\n$1500.00\n$1000.00\n$500.00", txf_out)
        self.assertEqual({r["lot_id"] for r in refused}, {"D1", "C1"})

    def test_mcp_security_read_only_vs_write_gated_and_claude_json_workflow(self) -> None:
        # Invariant: SMB_ASK_TOOLS must stay <= 8 and NOT include 1099-B tools
        self.assertLessEqual(len(SMB_ASK_TOOLS), 8)
        smb_tool_names = {t["function"]["name"] if "function" in t else t["name"] for t in SMB_ASK_TOOLS}
        self.assertNotIn("split_1099b_statement", smb_tool_names)
        self.assertIn("export_1099b_workpaper", LEDGER_WRITE_TOOLS)
        self.assertNotIn("split_1099b_statement", LEDGER_WRITE_TOOLS)

        with tempfile.TemporaryDirectory() as td:
            ddir = Path(td)
            # Plant a fake ledger.sqlite to prove export_1099b_workpaper can NEVER overwrite it
            ledger_file = ddir / "ledger.sqlite"
            ledger_file.write_bytes(b"SACRED_LEDGER")

            # 1. Claude-first JSON lots + broker_summary works in strict read-only mode (allow_ledger_writes=False)
            lots_payload = [
                {
                    "description": "100 SH AAPL",
                    "cusip": "037833100",
                    "date_acquired": "2025-01-10",
                    "date_sold": "2025-04-10",
                    "term": "short",
                    "basis_reported_to_irs": True,
                    "proceeds": "20000.00",
                    "cost_basis": "18000.00",
                },
                {
                    "description": "50 SH TSLA",
                    "date_acquired": "2025-02-01",
                    "date_sold": "2025-02-20",
                    "term": "short",
                    "basis_reported_to_irs": True,
                    "proceeds": "10000.00",
                    "cost_basis": "12000.00",
                    "wash_sale": "2000.00",
                },
            ]
            summary_payload = {
                "by_box": {
                    "A": {"lot_count": 2, "proceeds": "30000.00", "cost_basis": "30000.00", "wash_sale": "2000.00"}
                }
            }
            ro_res = handle_tool_call(
                "split_1099b_statement",
                {"lots": lots_payload, "broker_summary": summary_payload, "tax_year": 2025},
                allow_ledger_writes=False,
                data_dir=ddir,
            )
            self.assertEqual(ro_res["overall_status"], "READY_TIED_EXACT")
            self.assertEqual(ro_res["totals"]["by_bucket"]["sched_d_1a"]["lot_count"], 1)
            self.assertEqual(ro_res["totals"]["by_bucket"]["f8949_A"]["lot_count"], 1)

            # 2. split_1099b_statement rejects reading ledger.sqlite!
            bad_read = handle_tool_call(
                "split_1099b_statement",
                {"file_path": "ledger.sqlite"},
                allow_ledger_writes=False,
                data_dir=ddir,
            )
            self.assertIn("error", bad_read)

            # 3. export_1099b_workpaper is BLOCKED when allow_ledger_writes=False
            blocked = handle_tool_call(
                "export_1099b_workpaper",
                {"lots": lots_payload, "output_filename": "client_2025.xlsx"},
                allow_ledger_writes=False,
                data_dir=ddir,
            )
            self.assertIn("blocked in read-only mode", blocked["error"])

            # 4. Even when allow_ledger_writes=True, traversal / non-.xlsx paths are REJECTED
            for evil in ("../ledger.sqlite", "books/acme/books.sqlite", "ledger.sqlite", ".hidden.xlsx", "sub/a.xlsx"):
                evil_res = handle_tool_call(
                    "export_1099b_workpaper",
                    {"lots": lots_payload, "output_filename": evil},
                    allow_ledger_writes=True,
                    data_dir=ddir,
                )
                self.assertIn("error", evil_res, f"Expected rejection for {evil!r}")
            self.assertEqual(ledger_file.read_bytes(), b"SACRED_LEDGER")

            # 5. Legitimate basename writes strictly inside LOCAL_CPA_HOME/exports/1099b/
            ok_exp = handle_tool_call(
                "export_1099b_workpaper",
                {"lots": lots_payload, "broker_summary": summary_payload, "tax_year": 2025, "output_filename": "client_2025.xlsx"},
                allow_ledger_writes=True,
                data_dir=ddir,
            )
            exp_p = Path(ok_exp["exported_path"])
            self.assertTrue(exp_p.is_file())
            self.assertEqual(exp_p.parent, (ddir / "exports" / "1099b").resolve())
            self.assertEqual(ok_exp["overall_status"], "READY_TIED_EXACT")

    def test_cli_1099b_split_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            csv_p = tdir / "broker.csv"
            csv_p.write_text(
                "description,date_acquired,date_sold,proceeds,cost_basis,term,basis_reported,wash_sale\n"
                "10 SH AAPL,2025-01-10,2025-04-10,2000.00,1800.00,short,yes,0.00\n"
                "10 SH NVDA,2025-02-01,2025-03-01,1000.00,1500.00,short,yes,500.00\n",
                encoding="utf-8",
            )
            out_xlsx = tdir / "split.xlsx"
            csv_dir = tdir / "csvs"
            txf_out = tdir / "itemized.txf"

            env = dict(os.environ)
            env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
            proc = subprocess.run(
                [
                    sys.executable, "-m", "local_cpa.cli",
                    "1099b", "split", str(csv_p),
                    "--tax-year", "2025",
                    "--out", str(out_xlsx),
                    "--csv-dir", str(csv_dir),
                    "--txf-out", str(txf_out),
                    "--json",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            parsed = json.loads(proc.stdout)
            self.assertEqual(parsed["totals"]["by_bucket"]["sched_d_1a"]["lot_count"], 1)
            self.assertEqual(parsed["totals"]["by_bucket"]["f8949_A"]["lot_count"], 1)
            self.assertTrue(out_xlsx.is_file())
            self.assertTrue((csv_dir / "sched_d_direct.csv").is_file())
            self.assertTrue((csv_dir / "form_8949_itemized.csv").is_file())
            self.assertTrue((csv_dir / "exceptions.csv").is_file())
            self.assertTrue(txf_out.is_file())

    def test_pii_scrubber_preserves_cusip_and_ein_while_redacting_ssn_and_account(self) -> None:
        self.assertEqual(mask_account_number("1234-5678-9012"), "****9012")
        txt = "Account # 8899-1122 SSN: 123-45-6789 Payer EIN 94-1737782 CUSIP 037833100"
        cleaned = scrub_pii_text(txt)
        self.assertNotIn("123-45-6789", cleaned)
        self.assertNotIn("8899-1122", cleaned)
        self.assertIn("****1122", cleaned)
        self.assertIn("94-1737782", cleaned)
        self.assertIn("037833100", cleaned)

    def test_subcent_rounding_warning_and_trailing_minus_money(self) -> None:
        cents, subc, err = parse_exact_cents("123.4567-")
        self.assertEqual(err, "")
        self.assertEqual(cents, -12346)
        self.assertTrue(subc)
        cents_na, subc_na, err_na = parse_exact_cents("N/A", allow_blank=True)
        self.assertIsNone(cents_na)
        self.assertFalse(subc_na)
        self.assertEqual(err_na, "")


if __name__ == "__main__":
    unittest.main()
