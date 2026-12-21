"""
End-to-end tests for LocalCPA v0.5.8:
1. C-Corporation (`c-corp-1120` / IRS Form 1120) SMB Workspace, Intake Guardrails (EFTPS -> 6980),
   Form 1120 Lead Sheet (Schedule M-1 Line 2 Federal Income Tax, Line 5b 50% Meals, Line 5c Penalties,
   IRC § 11(b) 21% Corporate Tax, IRC § 170(b)(2)(A) 10% Charitable Cap, Form 1099-DIV Dividend Memo),
   Form 1120-W / IRC § 6655 Corporate Estimated Tax Safe Harbor, Roll-Forward, Live-Formula `.xlsx`,
   and SHA-256 `.zip` Year-End CPA Packet.
2. Deterministic Prior-Bookkeeper Forensic Audit (`audit_prior_bookkeeper`, CLI `smb audit-prior-books`,
   MCP `smb_audit_prior_books`, and Web HTTP `POST /api/smb/audit-prior-books`).
"""
from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.request
import zipfile
from contextlib import redirect_stdout
from pathlib import Path

from local_cpa import cli
from local_cpa.agent_mcp import handle_smb_agent_tool_call
from local_cpa.packet import build_year_end_packet
from local_cpa.prior_book_audit import audit_prior_bookkeeper, render_prior_book_audit_md
from local_cpa.reconcile import finalize_reconciliation
from local_cpa.reports import balance_sheet, entity_lead_sheet, estimate_1040_es_safe_harbor
from local_cpa.review import approve_transactions, get_review_queue, mark_owner_draw, post_ready_transactions, split_transaction
from local_cpa.roll_forward import roll_forward_workspace
from local_cpa.schema_smb import set_period_lock
from local_cpa.smb_chat_tools import dispatch_smb_ask_tool
from local_cpa.smb_intake import import_bank_csv
from local_cpa.web import create_server
from local_cpa.workbook_audit import inspect_workbook
from local_cpa.workspaces import add_bank_account, create_workspace, resolve_workspace_paths, upsert_tax_profile


class TestV058CCorpAndPriorBookAudit(unittest.TestCase):
    def _build_reconciled_ccorp_workspace(self, data_dir: Path, slug: str = "duca-corp-2026") -> int:
        ws = create_workspace(
            slug,
            "Duca Services Inc.",
            template="c-corp-1120",
            tax_year=2026,
            industry="B2B Software & Advisory",
            ein_last4="8842",
            data_dir=data_dir,
        )
        self.assertEqual(ws["template"], "c-corp-1120")
        self.assertEqual(ws["entity_type"], "c_corp")

        ba = add_bank_account(
            slug,
            account_code="1010",
            account_name="Operating Checking",
            institution="Mercury",
            last4="4410",
            kind="checking",
            sign_convention="positive_inflow",
            opening_balance_cents=5_000_000,  # $50,000.00
            opening_date="2026-01-01",
            data_dir=data_dir,
        )
        ba_id = int(ba["id"])

        # Transactions:
        # 1. Stripe payout $194,200.00 (gross $200,000.00 sales - $5,800.00 Stripe fees)
        # 2. Officer payroll $60,000.00 -> 6070
        # 3. Business meals $4,000.00 -> 6197 (50% = $2,000 disallowed)
        # 4. EFTPS federal corporate tax payment $10,000.00 -> guardrail suggests 6980 (M-1 Line 2, 0% deductible)
        # 5. Nondeductible municipal fine $500.00 -> 6990 (M-1 Line 5c, 0% deductible)
        # 6. Charitable gift $20,000.00 -> 6135 (exceeds 10% cap -> advisory)
        # 7. Shareholder dividend $15,000.00 -> 3200 (equity M-2, Form 1099-DIV memo)
        # 8. Shareholder capital contribution +$25,000.00 -> 3300 (APIC)
        # Net movement = +194,200 - 60,000 - 4,000 - 10,000 - 500 - 20,000 - 15,000 + 25,000 = +$109,700.00
        # Closing balance = $50,000 + $109,700 = $159,700.00 (15,970,000 cents)
        csv_bytes = (
            "Date,Description,Amount\n"
            "2026-02-15,STRIPE TRANSFER PAYOUT,194200.00\n"
            "2026-03-31,GUSTO OFFICER PAYROLL,-60000.00\n"
            "2026-05-12,CAPITAL GRILLE CLIENT DINNER,-4000.00\n"
            "2026-06-15,IRS USATAXPYMT EFTPS,-10000.00\n"
            "2026-07-10,CITY CODE PENALTY FINE,-500.00\n"
            "2026-09-20,UNITED WAY CHARITABLE CONTRIBUTION,-20000.00\n"
            "2026-11-15,SHAREHOLDER DIVIDEND DISTRIBUTION,-15000.00\n"
            "2026-12-01,FOUNDER PAID IN CAPITAL WIRE,25000.00\n"
        ).encode("utf-8")

        imp = import_bank_csv(
            slug,
            ba_id,
            csv_bytes,
            filename="mercury_2026.csv",
            opening_balance_cents=5_000_000,
            closing_balance_cents=15_970_000,
            period_start="2026-01-01",
            period_end="2026-12-31",
            data_dir=data_dir,
        )
        self.assertTrue(imp["reconciled_tie_out"])
        self.assertEqual(imp["variance_cents"], 0)

        # Verify EFTPS guardrail translated Schedule C 3300 -> C-Corp 6980 (Federal Income Tax Expense)
        q = get_review_queue(slug, data_dir=data_dir)
        by_desc = {
            t["raw_description"]: t
            for g in q["groups"]
            for t in g["transactions"]
        }
        self.assertEqual(by_desc["IRS USATAXPYMT EFTPS"]["target_account_code"], "6980")
        self.assertEqual(by_desc["IRS USATAXPYMT EFTPS"]["status"], "needs_review")

        # 1. Gross up Stripe payout ($200,000 sales 4010 - $5,800 processing fees 6199)
        split_transaction(
            slug,
            by_desc["STRIPE TRANSFER PAYOUT"]["bank_txn_id"],
            [
                {"account_code": "4010", "signed_cents": 20_000_000, "memo": "Gross 1099-K SaaS revenue"},
                {"account_code": "6199", "signed_cents": -580_000, "memo": "Stripe merchant fees"},
            ],
            data_dir=data_dir,
        )
        # 2. Approve operating expenses & M-1 items
        approve_transactions(slug, [by_desc["GUSTO OFFICER PAYROLL"]["bank_txn_id"]], target_account_code="6070", data_dir=data_dir)
        approve_transactions(slug, [by_desc["CAPITAL GRILLE CLIENT DINNER"]["bank_txn_id"]], target_account_code="6197", data_dir=data_dir)
        approve_transactions(slug, [by_desc["IRS USATAXPYMT EFTPS"]["bank_txn_id"]], target_account_code="6980", data_dir=data_dir)
        approve_transactions(slug, [by_desc["CITY CODE PENALTY FINE"]["bank_txn_id"]], target_account_code="6990", data_dir=data_dir)
        approve_transactions(slug, [by_desc["UNITED WAY CHARITABLE CONTRIBUTION"]["bank_txn_id"]], target_account_code="6135", data_dir=data_dir)
        # 3. Mark shareholder dividend (-$15k -> 3200) and capital contribution (+$25k -> 3300)
        mark_owner_draw(
            slug,
            [
                by_desc["SHAREHOLDER DIVIDEND DISTRIBUTION"]["bank_txn_id"],
                by_desc["FOUNDER PAID IN CAPITAL WIRE"]["bank_txn_id"],
            ],
            data_dir=data_dir,
        )

        posted = post_ready_transactions(slug, data_dir=data_dir)
        self.assertEqual(posted["posted_txns"], 8)

        rec = finalize_reconciliation(
            slug,
            ba_id,
            period_start="2026-01-01",
            period_end="2026-12-31",
            opening_cents=5_000_000,
            closing_cents=15_970_000,
            data_dir=data_dir,
        )
        self.assertEqual(rec["variance_cents"], 0)
        return ba_id

    def test_ccorp_1120_lead_sheet_estimated_tax_roll_forward_and_packet(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            slug = "duca-corp-2026"
            self._build_reconciled_ccorp_workspace(data_dir, slug=slug)

            # Book P&L:
            #   Revenue (4010) = $200,000.00
            #   Book Expenses = $60,000 (6070) + $4,000 (6197) + $5,800 (6199) + $20,000 (6135) + $10,000 (6980) + $500 (6990) = $100,300.00
            #   Book Net Income = $99,700.00 (9,970,000 cents)
            # Schedule M-1 Add-Backs:
            #   + $10,000.00 Federal Income Tax (6980, M-1 Line 2)
            #   + $2,000.00 50% Meals (6197, M-1 Line 5b)
            #   + $500.00 Nondeductible Penalties (6990, M-1 Line 5c)
            #   Total Add-Backs = $12,500.00 -> Form 1120 Line 30 Taxable Income = $112,200.00 (11,220,000 cents)
            #   21% IRC § 11(b) Corporate Tax = 21% * $112,200.00 = $23,562.00 (2,356,200 cents)
            lead = entity_lead_sheet(slug, tax_year=2026, data_dir=data_dir)
            self.assertEqual(lead["template"], "c-corp-1120")
            self.assertEqual(lead["line_1a_gross_receipts_cents"], 20_000_000)
            self.assertEqual(lead["line_12_officer_comp_cents"], 6_000_000)
            self.assertEqual(lead["line_19_charitable_cents"], 2_000_000)
            self.assertTrue(lead["charitable_excess_review_flag"])  # $20k > 10% of ($112.2k + $20k) = $13,220
            self.assertEqual(lead["line_30_taxable_income_cents"], 11_220_000)
            self.assertEqual(lead["estimated_corp_tax_21pct_cents"], 2_356_200)

            bridge = lead["book_to_tax_bridge"]
            self.assertTrue(bridge["reconciles"])
            self.assertEqual(bridge["book_net_income_cents"], 9_970_000)
            self.assertEqual(bridge["federal_income_tax_m1_cents"], 1_000_000)
            self.assertEqual(bridge["meals_50pct_disallowed_cents"], 200_000)
            self.assertEqual(bridge["nondeductible_penalties_cents"], 50_000)
            self.assertEqual(bridge["other_disallowed_cents"], 1_000_000)
            self.assertEqual(bridge["total_addbacks_cents"], 1_250_000)

            eq = lead["shareholder_equity_memo"]
            self.assertEqual(eq["dividends_distributions_cents"], 1_500_000)
            self.assertEqual(eq["shareholder_contributions_cents"], 2_500_000)
            self.assertTrue(eq["form_1099_div_review_flag"])

            # Ask tool compact lead sheet works for c-corp-1120
            raw_ask = dispatch_smb_ask_tool("smb_schedule_c_lead_sheet", {}, slug=slug, data_dir=data_dir)
            ask_lead = json.loads(raw_ask) if isinstance(raw_ask, str) else raw_ask
            self.assertEqual(ask_lead["template"], "c-corp-1120")
            self.assertEqual(ask_lead["line_30_taxable_income"], "$112,200.00")
            self.assertEqual(ask_lead["estimated_corp_tax_21pct"], "$23,562.00")

            # Corporate Estimated Tax (IRC § 6655):
            # With $0 prior-year tax, C-Corp CANNOT use $0 prior-year safe harbor (IRC § 6655(d)(1)(B)(ii)) -> 100% current year ($23,562.00)
            es_zero_prior = estimate_1040_es_safe_harbor(slug, tax_year=2026, data_dir=data_dir)
            self.assertEqual(es_zero_prior["ordinary_income_tax_cents"], 2_356_200)
            self.assertEqual(es_zero_prior["se_tax_cents"], 0)
            self.assertEqual(es_zero_prior["qbi_deduction_cents"], 0)
            self.assertEqual(es_zero_prior["binding_safe_harbor"], "current_year_100pct")
            self.assertEqual(es_zero_prior["required_annual_payment_cents"], 2_356_200)

            # With positive prior-year corporate tax of $18,000.00, 100% prior-year safe harbor ($18,000.00) binds!
            update_res = upsert_tax_profile(slug, tax_year=2026, prior_year_tax_cents=1_800_000, data_dir=data_dir)
            self.assertEqual(update_res["prior_year_tax_cents"], 1_800_000)
            es_pos_prior = estimate_1040_es_safe_harbor(slug, tax_year=2026, data_dir=data_dir)
            self.assertEqual(es_pos_prior["binding_safe_harbor"], "prior_year_safe_harbor")
            self.assertEqual(es_pos_prior["required_annual_payment_cents"], 1_800_000)
            self.assertEqual(es_pos_prior["quarterly_installment_cents"], 450_000)

            # Year-End CPA Packet (.zip + live-formula .xlsx)
            pkt = build_year_end_packet(slug, tax_year=2026, require_ready=True, data_dir=data_dir)
            self.assertEqual(pkt["readiness_verdict"], "READY")
            with zipfile.ZipFile(pkt["output_path"], "r") as zf:
                names = set(zf.namelist())
                self.assertIn("01_FORM_1120_LEAD_SHEET.md", names)
                self.assertIn("01_FORM_1120_LEAD_SHEET.csv", names)
                self.assertIn("10_WORKPAPERS.xlsx", names)
                pos_md = zf.read("POSITIONS.md").decode("utf-8")
                self.assertIn("Form 1120 (U.S. Corporation Income Tax Return)", pos_md)
                self.assertIn("Form 1099-DIV", pos_md)
                xlsx_path = data_dir / "extracted_1120.xlsx"
                xlsx_path.write_bytes(zf.read("10_WORKPAPERS.xlsx"))
            wb_info = inspect_workbook(xlsx_path)
            self.assertGreaterEqual(len(wb_info["sheets"]), 7)

            # Roll-forward to TY2027:
            # Opening 3000 Common Stock = $50,000 (from opening bank) + $25,000 (3300 APIC closed to 3000) = $75,000.00
            # Opening 3100 Retained Earnings = $99,700 (Book Net Income) - $15,000 (3200 Dividends closed to 3100) = $84,700.00
            # Total Opening Equity = $159,700.00 == Cash $159,700.00!
            set_period_lock(
                resolve_workspace_paths(slug, data_dir=data_dir).books_db,
                "hard_lock",
                "2026-12-31",
                "TY2026 C-Corp close finalized",
            )
            rf = roll_forward_workspace(slug, target_tax_year=2027, require_closed=True, data_dir=data_dir)
            self.assertTrue(rf["balance_sheet_balanced"])
            self.assertEqual(rf["closing_equity_account"], "3100")
            bs_2027 = balance_sheet(rf["target_slug"], as_of="2027-01-01", data_dir=data_dir)
            eq_by_code = {a["account_code"]: a["balance_cents"] for a in bs_2027["posted_equity"]}
            self.assertEqual(eq_by_code.get("3000"), 7_500_000)
            self.assertEqual(eq_by_code.get("3100"), 8_470_000)

    def test_prior_bookkeeper_audit_clean_vs_flawed_cli_mcp_and_http(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            inbox_dir = data_dir / "inbox"
            inbox_dir.mkdir()
            slug = "duca-corp-2026"
            self._build_reconciled_ccorp_workspace(data_dir, slug=slug)

            # 1. Exact $0.00 Tie-Out Prior Bookkeeper Trial Balance -> CLEAN_TIE_OUT
            clean_tb_csv = (
                "Account,Debit,Credit\n"
                "1010 · Operating Checking,159700.00,0.00\n"
                "3000 · Common Stock & Paid-In Capital,0.00,50000.00\n"
                "3200 · Dividends & Shareholder Distributions,15000.00,0.00\n"
                "3300 · Additional Paid-In Capital Contributions,0.00,25000.00\n"
                "4010 · Gross Receipts or Sales,0.00,200000.00\n"
                "6070 · Compensation of Officers,60000.00,0.00\n"
                "6135 · Charitable Contributions,20000.00,0.00\n"
                "6197 · Business Meals - 50% Limit,4000.00,0.00\n"
                "6199 · Merchant & Bank Processing Fees,5800.00,0.00\n"
                "6980 · Federal Income Tax Expense (M-1 Line 2),10000.00,0.00\n"
                "6990 · Nondeductible Penalties & Fines,500.00,0.00\n"
                "Total,275000.00,275000.00\n"
            )
            clean_res = audit_prior_bookkeeper(slug, prior_tb_csv=clean_tb_csv, data_dir=data_dir)
            self.assertEqual(clean_res["amendment_assessment"]["verdict"], "CLEAN_TIE_OUT")
            self.assertEqual(clean_res["summary"]["book_net_income_variance_cents"], 0)
            self.assertEqual(clean_res["summary"]["tax_income_variance_cents"], 0)
            self.assertEqual(clean_res["summary"]["cash_and_card_abs_variance_cents"], 0)
            self.assertEqual(clean_res["discrepant_accounts"], [])

            # 2. Flawed Prior Bookkeeper TB + GL:
            #    - Booked net Stripe payout ($194,200) instead of $200,000 gross revenue
            #    - Expensed $15,000 shareholder dividend into Office Supplies (6194) instead of 3200 Dividends
            #    - Left Checking off by $2,000 ($157,700 vs $159,700) and Trial Balance unbalanced by $2,000
            #    - Filed prior return using unadjusted Book Net Income ($84,700) omitting M-1 add-backs!
            flawed_tb_csv = (
                "Account,Debit,Credit\n"
                "Checking,157700.00,0.00\n"
                "Common Stock,0.00,50000.00\n"
                "Additional Paid In Capital,0.00,25000.00\n"
                "Sales,0.00,194200.00\n"
                "Officer Compensation,60000.00,0.00\n"
                "Charitable Contributions,20000.00,0.00\n"
                "Meals and Entertainment,4000.00,0.00\n"
                "Office Supplies,15000.00,0.00\n"
                "Federal Income Tax,10000.00,0.00\n"
                "Penalties and Fines,500.00,0.00\n"
            )
            flawed_gl_csv = (
                "Date,Entry ID,Account,Description,Debit,Credit\n"
                "2026-06-14,JE-1,6194,Weekend unbalanced plug,15000.00,0.00\n"
                "2026-06-14,JE-1,1010,Weekend unbalanced plug,0.00,13000.00\n"
            )
            flawed_tb_path = inbox_dir / "prior_tb.csv"
            flawed_tb_path.write_text(flawed_tb_csv, encoding="utf-8")

            mcp_res = handle_smb_agent_tool_call(
                "smb_audit_prior_books",
                {
                    "slug": slug,
                    "tb_file_path": "prior_tb.csv",
                    "prior_gl_csv": flawed_gl_csv,
                    "prior_reported_tax_income_cents": 8_470_000,
                },
                data_dir=data_dir,
                inbox_dir=inbox_dir,
            )
            self.assertEqual(mcp_res["amendment_assessment"]["verdict"], "AMENDMENT_REVIEW_RECOMMENDED")
            self.assertEqual(mcp_res["amendment_assessment"]["amended_form"], "Form 1120-X")
            # Rebuilt tax income = $112,200 (21% = $23,562) vs Prior reported = $84,700 (21% = $17,787) -> +$5,775.00 tax delta
            self.assertEqual(mcp_res["amendment_assessment"]["estimated_c_corp_21pct_tax_delta_cents"], 577_500)
            finding_codes = {f["code"] for f in mcp_res["findings"]}
            self.assertIn("PRIOR_TB_UNBALANCED", finding_codes)
            self.assertIn("CASH_AND_CARD_RECON_MISMATCH", finding_codes)
            self.assertIn("REVENUE_MISSTATEMENT", finding_codes)
            self.assertIn("PERSONAL_DRAW_OR_DIVIDEND_EXPENSED", finding_codes)
            self.assertIn("M1_BOOK_TO_TAX_ADDBACKS_OMITTED", finding_codes)
            self.assertIn("PRIOR_GL_FORENSIC_EXCEPTIONS", finding_codes)

            # Security checks: float cents rejected, path traversal outside inbox_dir blocked
            with self.assertRaises(ValueError):
                handle_smb_agent_tool_call(
                    "smb_audit_prior_books",
                    {"slug": slug, "prior_tb_csv": clean_tb_csv, "materiality_threshold_cents": 500.5},
                    data_dir=data_dir,
                )
            with self.assertRaises(PermissionError):
                handle_smb_agent_tool_call(
                    "smb_audit_prior_books",
                    {"slug": slug, "tb_file_path": "../outside.csv"},
                    data_dir=data_dir,
                    inbox_dir=inbox_dir,
                )

            # 3. CLI markdown output
            buf = io.StringIO()
            with redirect_stdout(buf):
                cli.main(
                    [
                        "--data-dir",
                        str(data_dir),
                        "smb",
                        "audit-prior-books",
                        "--slug",
                        slug,
                        "--tb-csv",
                        str(flawed_tb_path),
                        "--prior-tax-income",
                        "84700.00",
                        "--format",
                        "markdown",
                    ]
                )
            md_out = buf.getvalue()
            self.assertIn("AMENDMENT_REVIEW_RECOMMENDED", md_out)
            self.assertIn("Form 1120-X", md_out)
            self.assertIn("$5,775.00", md_out)

            # 4. Web HTTP POST /api/smb/audit-prior-books
            srv = create_server(
                host="127.0.0.1",
                port=0,
                ledger_path=data_dir / "core.sqlite",
                rag_path=data_dir / "rag.sqlite",
                data_dir=data_dir,
            )
            port = srv.server_address[1]
            tok = srv.session_token
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            base = f"http://127.0.0.1:{port}"
            try:
                req = urllib.request.Request(
                    f"{base}/api/smb/audit-prior-books",
                    data=json.dumps(
                        {
                            "slug": slug,
                            "prior_tb_csv": flawed_tb_csv,
                            "prior_reported_tax_income": "84700.00",
                        }
                    ).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "X-LocalCPA-Token": tok,
                        "Origin": base,
                    },
                    method="POST",
                )
                with opener.open(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    http_payload = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(http_payload["amendment_assessment"]["verdict"], "AMENDMENT_REVIEW_RECOMMENDED")
                self.assertIn("Prior-Bookkeeper Forensic Audit", http_payload["markdown"])
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
