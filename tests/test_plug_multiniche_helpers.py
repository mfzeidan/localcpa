"""
Comprehensive unit tests for multi-niche CPA benchmark helpers (Schedule C, Form 1120-S,
Schedule E STR, and Form 8949 / Form 1099-DA):

  1. Foreign contractor (`W-8BEN` / `foreign_nra`) 1099 exemption (`IRC § 862(a)(3)`,
     `Treas. Reg. § 1.6041-4(a)(1)`), legacy SQLite `vendors` CHECK migration, and
     workspace `tax_year` inference in `compute_1099_nec_worksheet(slug, tax_year=None)`.
  2. Suspense-posting mode on `review.flag_ask_client(..., post_to_suspense=True,
     suspense_account_code="1990")` reconciling bank/card statements to `$0.00` variance
     while preserving open client questions in `export_ask_client_sheet()` until resolved/reclassed.
  3. Physical electronics retail guardrails (`BEST BUY #`, `BEST BUY `, `APPLE STORE`)
     without false-flagging `APPLE.COM/BILL`, plus payout-rollup processor summary CSV
     rejection in `smb_intake.import_bank_csv()`.
  4. Real-property Mid-Month (`MM`) MACRS Tables A-6 (`27.5`-yr) & A-7a (`39`-yr) in
     `calc_macrs()`, pure-Decimal `calc_280a_rental_proration()` & `calc_469_str_and_rental_loss()`,
     and `calc_scorp_basis` re-export from `local_cpa.calc`.
  5. Chronological per-wallet `FifoLotLedger` / `reconcile_fifo_lots()` (`Rev. Proc. 2024-28`,
     `Rev. Rul. 2023-14` staking, RSU W-2 vest-FMV overrides, `Form 1099-DA` self-custody
     transfer basis + capitalized withdrawal fees), `scan_wash_sales_1091()` (cross-account,
     `Dec -> Jan`, partial shares, `IRC § 1223(3)` tacking, `Rev. Rul. 2008-5` IRA permanent
     disallowance, spot digital asset exclusion), `calc_section_1256_summary()`, and
     `calc_capital_loss_carryover_1212b()`.
"""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from local_cpa.calc import (
    MACRS_MM_27_5,
    MACRS_MM_39,
    TOOL_DEFINITIONS,
    calc_280a_rental_proration,
    calc_469_str_and_rental_loss,
    calc_macrs,
    calc_scorp_basis,
    dispatch_calc,
)
from local_cpa.guardrails import detect_guardrails, is_auto_approve_blocked
from local_cpa.ledger import init_ledger, open_ledger, verify_chain
from local_cpa.reconcile import finalize_reconciliation
from local_cpa.reports import balance_sheet, schedule_c_lead_sheet
from local_cpa.review import (
    approve_transactions,
    flag_ask_client,
    get_review_queue,
    post_ready_transactions,
    reclass_posted_entry,
    resolve_client_answer,
    upsert_rule,
    upsert_vendor,
)
from local_cpa.schema_smb import ensure_smb_schema
from local_cpa.smb_intake import import_bank_csv
from local_cpa.tax_1099 import compute_1099_nec_worksheet, export_ask_client_sheet
from local_cpa.tax_1099b import (
    FifoLotLedger,
    calc_capital_loss_carryover_1212b,
    calc_section_1256_summary,
    reconcile_fifo_lots,
    scan_wash_sales_1091,
    split_1099b_input,
)
from local_cpa.tax_planning import calc_scorp_basis as tax_planning_calc_scorp_basis
from local_cpa.workspaces import (
    add_bank_account,
    create_workspace,
    open_workspace_ledger_ro,
    resolve_workspace_paths,
)


class TestPlugMultinicheHelpers(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # -------------------------------------------------------------------------
    # 1. Foreign Contractor (W-8BEN / foreign_nra) & Workspace Tax-Year Inference
    # -------------------------------------------------------------------------

    def test_foreign_nra_vendor_aliases_exemption_and_workspace_tax_year_inference(self) -> None:
        slug = "ty2025-studio"
        create_workspace(slug, "TY2025 Creative Studio LLC", tax_year=2025, data_dir=self.data_dir)
        chk = add_bank_account(
            slug,
            account_code="1010",
            institution="Mercury Checking",
            last4="9912",
            kind="checking",
            sign_convention="positive_inflow",
            opening_balance_cents=20_000_00,
            opening_date="2025-01-01",
            data_dir=self.data_dir,
        )

        # All 3 foreign classification aliases normalize cleanly to 'foreign_nra'
        v_berlin = upsert_vendor(
            slug,
            name="Berlin UI Collective UG",
            tax_classification="foreign_w8ben",
            w9_status="exempt",
            aliases=["BERLIN UI COLLECTIVE"],
            notes="Form W-8BEN on file; 100% services performed in Germany",
            data_dir=self.data_dir,
        )
        v_tokyo = upsert_vendor(
            slug,
            name="Kenji Takahashi Sound",
            tax_classification="nonresident_alien",
            w9_status="missing",  # Even if W-9 status was left 'missing', foreign_nra is exempt
            aliases=["KENJI TAKAHASHI SOUND"],
            data_dir=self.data_dir,
        )
        v_toronto = upsert_vendor(
            slug,
            name="Northstar Dev Inc",
            tax_classification="foreign_nra",
            w9_status="exempt",
            is_legal_or_medical=True,
            aliases=["NORTHSTAR DEV"],
            data_dir=self.data_dir,
        )
        self.assertEqual(v_berlin["tax_classification"], "foreign_nra")
        self.assertEqual(v_tokyo["tax_classification"], "foreign_nra")
        self.assertEqual(v_toronto["tax_classification"], "foreign_nra")

        # Domestic contractor paid $850.00 in TY 2025 (>= $600 TY2025 threshold, < $2,000 TY2026 threshold)
        v_domestic = upsert_vendor(
            slug,
            name="Austin Copywriter",
            tax_classification="individual_sole_prop",
            w9_status="missing",
            aliases=["AUSTIN COPYWRITER"],
            data_dir=self.data_dir,
        )

        csv_bytes = (
            b"Date,Description,Amount\n"
            b"2025-03-15,OUTGOING WIRE BERLIN UI COLLECTIVE,-4500.00\n"
            b"2025-05-20,OUTGOING WIRE KENJI TAKAHASHI SOUND,-3200.00\n"
            b"2025-07-11,OUTGOING WIRE NORTHSTAR DEV,-2100.00\n"
            b"2025-09-04,ACH DEBIT AUSTIN COPYWRITER,-850.00\n"
        )
        imp = import_bank_csv(
            slug,
            chk["id"],
            csv_bytes,
            filename="checking_2025.csv",
            opening_balance_cents=20_000_00,
            closing_balance_cents=9_350_00,
            data_dir=self.data_dir,
        )
        self.assertTrue(imp["reconciled_tie_out"])

        q = get_review_queue(slug, data_dir=self.data_dir)
        by_desc = {
            t["raw_description"]: t["bank_txn_id"]
            for g in q["groups"]
            for t in g["transactions"]
        }
        approve_transactions(slug, [by_desc["OUTGOING WIRE BERLIN UI COLLECTIVE"]], target_account_code="6110", vendor_id=v_berlin["id"], data_dir=self.data_dir)
        approve_transactions(slug, [by_desc["OUTGOING WIRE KENJI TAKAHASHI SOUND"]], target_account_code="6110", vendor_id=v_tokyo["id"], data_dir=self.data_dir)
        approve_transactions(slug, [by_desc["OUTGOING WIRE NORTHSTAR DEV"]], target_account_code="6170", vendor_id=v_toronto["id"], data_dir=self.data_dir)
        approve_transactions(slug, [by_desc["ACH DEBIT AUSTIN COPYWRITER"]], target_account_code="6110", vendor_id=v_domestic["id"], data_dir=self.data_dir)
        post_ready_transactions(slug, data_dir=self.data_dir)

        # Omit tax_year -> must infer TY 2025 ($600 threshold, NOT TY 2026 $2,000 threshold!)
        ws = compute_1099_nec_worksheet(slug, data_dir=self.data_dir)
        self.assertEqual(ws["tax_year"], 2025)
        self.assertEqual(ws["threshold_cents"], 600_00)

        by_name = {v["vendor_name"]: v for v in ws["vendors"]}
        for fname in ("Berlin UI Collective UG", "Kenji Takahashi Sound", "Northstar Dev Inc"):
            frow = by_name[fname]
            self.assertTrue(frow["is_exempt"])
            self.assertIn("862(a)(3)", frow["exempt_reason"])
            self.assertIn("1.6041-4", frow["exempt_reason"])
            self.assertFalse(frow["requires_1099_nec"])
            self.assertFalse(frow["w9_action_needed"])

        dom_row = by_name["Austin Copywriter"]
        self.assertFalse(dom_row["is_exempt"])
        self.assertEqual(dom_row["reportable_rail_cents"], 850_00)
        self.assertTrue(dom_row["requires_1099_nec"])
        self.assertEqual([v["vendor_name"] for v in ws["reportable_vendors"]], ["Austin Copywriter"])
        self.assertEqual([v["vendor_name"] for v in ws["w9_chase_list"]], ["Austin Copywriter"])

        # Also test a workspace created ONLY with fiscal_year_start="2025-01-01" (where tax_year param defaulted to 2026)
        slug_fy = "fy2025-implicit"
        create_workspace(
            slug_fy,
            "FY2025 Implicit Workspace",
            fiscal_year_start="2025-01-01",
            fiscal_year_end="2025-12-31",
            data_dir=self.data_dir,
        )
        ws_fy = compute_1099_nec_worksheet(slug_fy, data_dir=self.data_dir)
        self.assertEqual(ws_fy["tax_year"], 2025)
        self.assertEqual(ws_fy["threshold_cents"], 600_00)

    def test_legacy_sqlite_vendors_check_constraint_migrates_cleanly(self) -> None:
        # Simulate a legacy v0.3 workspace whose `vendors` table lacked 'foreign_nra' in CHECK
        slug = "legacy-vendors-ws"
        create_workspace(slug, "Legacy Vendors LLC", tax_year=2025, data_dir=self.data_dir)
        paths = resolve_workspace_paths(slug, data_dir=self.data_dir)

        con = open_ledger(paths.books_db)
        try:
            con.execute("PRAGMA foreign_keys = OFF")
            con.execute("PRAGMA legacy_alter_table = ON")
            con.execute("BEGIN IMMEDIATE")
            con.execute("DROP TABLE vendors")
            con.execute(
                """
                CREATE TABLE vendors (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    tax_classification TEXT NOT NULL DEFAULT 'unknown'
                        CHECK (tax_classification IN (
                            'unknown', 'individual_sole_prop', 'single_member_llc',
                            'partnership_llc', 'c_corp', 's_corp', 'nonprofit_gov', 'tpso_card'
                        )),
                    w9_status TEXT NOT NULL DEFAULT 'missing'
                        CHECK (w9_status IN ('missing', 'requested', 'received', 'exempt')),
                    w9_document_id INTEGER REFERENCES source_documents(id),
                    tin_last4 TEXT NOT NULL DEFAULT '',
                    is_legal_or_medical INTEGER NOT NULL DEFAULT 0 CHECK (is_legal_or_medical IN (0, 1)),
                    default_account_code TEXT REFERENCES accounts(code),
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            con.execute(
                "INSERT INTO vendors(name, tax_classification, w9_status, created_at) "
                "VALUES ('Existing Domestic Sub', 'individual_sole_prop', 'received', '2025-01-01T00:00:00Z')"
            )
            con.execute("INSERT INTO payee_aliases(norm_payee, vendor_id) VALUES ('EXISTING DOMESTIC SUB', 1)")
            con.execute("COMMIT")
            con.execute("PRAGMA legacy_alter_table = OFF")
            con.execute("PRAGMA foreign_keys = ON")

            # Also verify in-transaction ensure_smb_schema migration path works cleanly
            con.execute("BEGIN IMMEDIATE")
            ensure_smb_schema(con)
            con.execute("COMMIT")
        finally:
            con.close()

        migrated = upsert_vendor(
            slug,
            name="Zurich Design GmbH",
            tax_classification="foreign_w8ben",
            w9_status="exempt",
            aliases=["ZURICH DESIGN GMBH"],
            data_dir=self.data_dir,
        )
        self.assertEqual(migrated["tax_classification"], "foreign_nra")

        ro = open_workspace_ledger_ro(slug, data_dir=self.data_dir)
        try:
            self.assertEqual(ro.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(ro.execute("PRAGMA foreign_key_check").fetchall(), [])
        finally:
            ro.close()

    # -------------------------------------------------------------------------
    # 2. Suspense-Posting Mode on review.flag_ask_client()
    # -------------------------------------------------------------------------

    def test_flag_ask_client_suspense_mode_reconciles_to_zero_and_exports_chaser(self) -> None:
        slug = "suspense-close"
        create_workspace(slug, "Suspense Close Sole Prop", tax_year=2025, data_dir=self.data_dir)
        chk = add_bank_account(
            slug,
            account_code="1010",
            institution="Chase Checking",
            last4="1201",
            kind="checking",
            sign_convention="positive_inflow",
            opening_balance_cents=10_000_00,
            opening_date="2025-01-01",
            data_dir=self.data_dir,
        )
        cc = add_bank_account(
            slug,
            account_code="2110",
            institution="Amex Business",
            last4="3009",
            kind="credit_card",
            sign_convention="positive_outflow",
            opening_balance_cents=500_00,
            opening_date="2025-01-01",
            data_dir=self.data_dir,
        )

        imp_chk = import_bank_csv(
            slug,
            chk["id"],
            (
                b"Date,Description,Amount\n"
                b"2025-01-10,CLIENT INVOICE ACH,5000.00\n"
                b"2025-01-18,CHECK #1042,-1425.50\n"
            ),
            filename="jan_chk.csv",
            opening_balance_cents=10_000_00,
            closing_balance_cents=13_574_50,
            data_dir=self.data_dir,
        )
        imp_cc = import_bank_csv(
            slug,
            cc["id"],
            (
                b"Date,Description,Amount\n"
                b"2025-01-12,STAPLES #0114,124.25\n"
                b"2025-01-22,VENMO *UNKNOWN RECIPIENT,899.99\n"
            ),
            filename="jan_cc.csv",
            opening_balance_cents=500_00,
            closing_balance_cents=1_524_24,
            data_dir=self.data_dir,
        )
        self.assertTrue(imp_chk["reconciled_tie_out"])
        self.assertTrue(imp_cc["reconciled_tie_out"])

        q = get_review_queue(slug, data_dir=self.data_dir)
        by_desc = {
            t["raw_description"]: t["bank_txn_id"]
            for g in q["groups"]
            for t in g["transactions"]
        }

        # Default post_to_suspense=False remains unposted status='ask_client'
        def_res = flag_ask_client(
            slug,
            [by_desc["CHECK #1042"]],
            "Who was Check #1042 payable to and what was the business purpose?",
            data_dir=self.data_dir,
        )
        self.assertEqual(def_res["status"], "ask_client")

        # Approve known lines and post them
        approve_transactions(slug, [by_desc["CLIENT INVOICE ACH"]], target_account_code="4010", data_dir=self.data_dir)
        approve_transactions(slug, [by_desc["STAPLES #0114"]], target_account_code="6180", data_dir=self.data_dir)
        post_ready_transactions(slug, data_dir=self.data_dir)

        # Now post BOTH mystery items to 1990 Unclassified Client Suspense so statements reconcile to $0.00
        susp_chk = flag_ask_client(
            slug,
            [by_desc["CHECK #1042"]],
            "Who was Check #1042 ($1,425.50) payable to and what was the business purpose?",
            post_to_suspense=True,
            suspense_account_code="1990",
            data_dir=self.data_dir,
        )
        susp_cc = flag_ask_client(
            slug,
            [by_desc["VENMO *UNKNOWN RECIPIENT"]],
            "Was this $899.99 Venmo charge business equipment, contractor labor, or personal?",
            post_to_suspense=True,
            suspense_account_code="1990",
            data_dir=self.data_dir,
        )
        self.assertEqual(susp_chk["status"], "posted")
        self.assertEqual(susp_chk["suspense_account_code"], "1990")
        self.assertEqual(susp_cc["status"], "posted")

        # Both checking and credit-card statements now finalize reconciliation to $0.00 variance!
        rec_chk = finalize_reconciliation(
            slug,
            chk["id"],
            period_start="2025-01-01",
            period_end="2025-01-31",
            opening_cents=10_000_00,
            closing_cents=13_574_50,
            batch_id=imp_chk["batch_id"],
            data_dir=self.data_dir,
        )
        rec_cc = finalize_reconciliation(
            slug,
            cc["id"],
            period_start="2025-01-01",
            period_end="2025-01-31",
            opening_cents=500_00,
            closing_cents=1_524_24,
            batch_id=imp_cc["batch_id"],
            data_dir=self.data_dir,
        )
        self.assertEqual(rec_chk["variance_cents"], 0)
        self.assertEqual(rec_cc["variance_cents"], 0)

        # Suspense sits on Balance Sheet under 1990 ($1,425.50 + $899.99 = $2,325.49) and does NOT distort Schedule C P&L
        bs = balance_sheet(slug, as_of="2025-01-31", data_dir=self.data_dir)
        self.assertTrue(bs["balanced"])
        assets_by_code = {a["account_code"]: a["balance_cents"] for a in bs["assets"]}
        self.assertEqual(assets_by_code["1990"], 2_325_49)

        lead_before = schedule_c_lead_sheet(slug, tax_year=2025, data_dir=self.data_dir)
        # Net Schedule C profit is $5,000.00 revenue - $124.25 office expense = $4,875.75 (zero suspense leak!)
        self.assertEqual(lead_before["line_31_net_profit_cents"], 4_875_75)

        # Both open suspense questions appear in export_ask_client_sheet (Markdown and CSV)
        md_chaser = export_ask_client_sheet(slug, fmt="markdown", data_dir=self.data_dir)
        csv_chaser = export_ask_client_sheet(slug, fmt="csv", data_dir=self.data_dir)
        self.assertIn("CHECK #1042", md_chaser)
        self.assertIn("VENMO *UNKNOWN RECIPIENT", md_chaser)
        self.assertIn("1425.50", csv_chaser)
        self.assertIn("899.99", csv_chaser)

        # Resolve Check #1042 via resolve_client_answer -> reclasses 1990 -> 6210 Repairs & Maintenance
        res_ans = resolve_client_answer(
            slug,
            by_desc["CHECK #1042"],
            "Emergency plumbing repair at studio",
            target_account_code="6210",
            data_dir=self.data_dir,
        )
        self.assertIsNotNone(res_ans["reclass"])
        # Reclass Venmo #2 via reclass_posted_entry -> 1990 -> 3200 Owner Draw
        reclass_posted_entry(
            slug,
            susp_cc["entry_ids"][0],
            from_account_code="1990",
            to_account_code="3200",
            amount_cents=899_99,
            reclass_date="2025-01-31",
            reason="Client confirmed personal Venmo payment",
            data_dir=self.data_dir,
        )

        # Suspense account 1990 is now $0.00 and open client chaser sheet has 0 open items!
        bs_after = balance_sheet(slug, as_of="2025-01-31", data_dir=self.data_dir)
        assets_after = {a["account_code"]: a["balance_cents"] for a in bs_after["assets"]}
        self.assertEqual(assets_after.get("1990", 0), 0)
        md_after = export_ask_client_sheet(slug, fmt="markdown", data_dir=self.data_dir)
        self.assertIn("No open client questions", md_after)

        paths = resolve_workspace_paths(slug, data_dir=self.data_dir)
        self.assertTrue(verify_chain(paths.books_db)["valid"])

    # -------------------------------------------------------------------------
    # 3. Electronics Retail Guardrail & Processor Summary CSV Guard
    # -------------------------------------------------------------------------

    def test_electronics_retail_guardrail_vs_apple_cloud_and_processor_rollup_guard(self) -> None:
        for retail_desc in (
            "BEST BUY #0412 BELLEVUE WA",
            "POS DEBIT BEST BUY 00412 SEATTLE",
            "BEST BUY",
            "APPLE STORE #R102 SAN FRANCISCO",
            "APPLE STORE FIFTH AVE",
        ):
            with self.subTest(retail=retail_desc):
                g = detect_guardrails(retail_desc, "", -1299_00, "credit_card")
                self.assertIn("ambiguous_payee_review_required", g["flags"])
                self.assertTrue(g["auto_approve_blocked"])
                blocked, _reason = is_auto_approve_blocked("", retail_desc)
                self.assertTrue(blocked)

        # Recurring Apple cloud/app subscriptions (APPLE.COM/BILL) MUST NOT be flagged as physical retail
        for cloud_desc in (
            "APPLE.COM/BILL 866-712-7753 CA",
            "RECURRING PAYMENT APPLE.COM/BILL CUPERTINO CA",
            "APPLE.COM/BILL",
        ):
            with self.subTest(cloud=cloud_desc):
                g_cloud = detect_guardrails(cloud_desc, "", -9_99, "credit_card")
                self.assertNotIn("ambiguous_payee_review_required", g_cloud["flags"])
                self.assertFalse(g_cloud["auto_approve_blocked"])
                blocked_c, _ = is_auto_approve_blocked("", cloud_desc)
                self.assertFalse(blocked_c)

        slug = "guard-intake-test"
        create_workspace(slug, "Guard Intake LLC", tax_year=2025, data_dir=self.data_dir)
        chk = add_bank_account(slug, account_code="1010", kind="checking", data_dir=self.data_dir)

        # Auto-approve rule allowed on APPLE.COM/BILL, rejected on BEST BUY and APPLE STORE
        r_ok = upsert_rule(
            slug,
            pattern="APPLE.COM/BILL",
            target_account_code="6271",
            auto_approve=True,
            data_dir=self.data_dir,
        )
        self.assertTrue(r_ok["auto_approve"])
        with self.assertRaises(ValueError):
            upsert_rule(slug, pattern="BEST BUY #", target_account_code="6180", auto_approve=True, data_dir=self.data_dir)
        with self.assertRaises(ValueError):
            upsert_rule(slug, pattern="APPLE STORE", target_account_code="6180", auto_approve=True, data_dir=self.data_dir)

        # Processor payout-rollup summary CSVs must raise a descriptive ValueError before any DB mutation
        rollup_csvs = [
            b"date,gross_sales,processing_fees,refunds,net_payout\n2025-01-31,18500.00,536.50,200.00,17763.50\n",
            b"month,gross_sales,net_payout\n2025-01,12000.00,11650.00\n",
            b"payout_date,gross_bookings,host_fee,net_payout\n2025-07-15,8400.00,252.00,8148.00\n",
        ]
        for idx, bad_csv in enumerate(rollup_csvs):
            with self.subTest(rollup_idx=idx):
                with self.assertRaisesRegex(ValueError, "payout-rollup summary"):
                    import_bank_csv(slug, chk["id"], bad_csv, filename=f"rollup_{idx}.csv", data_dir=self.data_dir)

        ro = open_workspace_ledger_ro(slug, data_dir=self.data_dir)
        try:
            self.assertEqual(ro.execute("SELECT COUNT(*) FROM bank_txns").fetchone()[0], 0)
            self.assertEqual(ro.execute("SELECT COUNT(*) FROM import_batches").fetchone()[0], 0)
        finally:
            ro.close()

    # -------------------------------------------------------------------------
    # 4. Real-Property Mid-Month (MM) MACRS, § 280A(e), § 469, & calc_scorp_basis
    # -------------------------------------------------------------------------

    def test_macrs_mid_month_tables_a6_and_a7a_and_scorp_basis_reexport(self) -> None:
        # Preserve exact 27-tool core calculator count invariant
        self.assertEqual(len(TOOL_DEFINITIONS), 27)
        self.assertIs(calc_scorp_basis, tax_planning_calc_scorp_basis)

        basis_res = calc_scorp_basis(
            beginning_stock_basis=40_000,
            income_items=10_000,
            distributions=55_000,
            beginning_debt_basis=20_000,
        )
        self.assertEqual(Decimal(str(basis_res["taxable_capital_gain_distributions"])), Decimal("5000.0"))

        # Every single month (1..12) of IRS Pub. 946 Table A-6 (27.5-yr) and Table A-7a (39-yr) must sum to 1.00000
        for m in range(1, 13):
            col_sum_a6 = sum((Decimal(r) for r in MACRS_MM_27_5[m]), Decimal("0"))
            self.assertEqual(col_sum_a6, Decimal("1.00000"), f"Table A-6 month {m} sum != 1.00000")
            col_sum_a7a = sum((Decimal(r) for r in MACRS_MM_39[m]), Decimal("0"))
            self.assertEqual(col_sum_a7a, Decimal("1.00000"), f"Table A-7a month {m} sum != 1.00000")

        # Spot-check Table A-6 (27.5-yr residential rental): $440,000 depreciable building basis
        a6_m1_y1 = calc_macrs(440_000, 27.5, year=1, convention="MM", placed_in_service_month=1)
        self.assertEqual(a6_m1_y1["table"], "Table A-6")
        self.assertEqual(a6_m1_y1["rate_decimal"], "0.03485")
        self.assertEqual(a6_m1_y1["depreciation_decimal"], Decimal("15334.00"))

        a6_m6_y1 = calc_macrs("440000", "27.5", year=1, placed_in_service_month=6)
        self.assertEqual(a6_m6_y1["convention"], "MM")
        self.assertEqual(a6_m6_y1["rate_decimal"], "0.01970")
        self.assertEqual(a6_m6_y1["depreciation_decimal"], Decimal("8668.00"))

        a6_m6_y2 = calc_macrs(440_000, 27.5, year=2, convention="MM", placed_in_service_month=6)
        self.assertEqual(a6_m6_y2["rate_decimal"], "0.03636")
        self.assertEqual(a6_m6_y2["depreciation_decimal"], Decimal("15998.40"))

        # Spot-check Table A-7a (39-yr nonresidential / transient STR): $600,000 depreciable building basis
        a7_m1_y1 = calc_macrs(600_000, 39, year=1, convention="MM", placed_in_service_month=1)
        self.assertEqual(a7_m1_y1["table"], "Table A-7a")
        self.assertEqual(a7_m1_y1["rate_decimal"], "0.02461")
        self.assertEqual(a7_m1_y1["depreciation_decimal"], Decimal("14766.00"))

        a7_m7_y1 = calc_macrs(600_000, 39, year=1, placed_in_service_month=7)
        self.assertEqual(a7_m7_y1["rate_decimal"], "0.01177")
        self.assertEqual(a7_m7_y1["depreciation_decimal"], Decimal("7062.00"))

        a7_m7_y2 = calc_macrs(600_000, 39, year=2, convention="MM", placed_in_service_month=7)
        self.assertEqual(a7_m7_y2["rate_decimal"], "0.02564")
        self.assertEqual(a7_m7_y2["depreciation_decimal"], Decimal("15384.00"))

        a7_m12_y40 = calc_macrs(600_000, 39, year=40, convention="MM", placed_in_service_month=12)
        self.assertEqual(a7_m12_y40["rate_decimal"], "0.02461")
        self.assertEqual(a7_m12_y40["depreciation_decimal"], Decimal("14766.00"))

        # Missing placed_in_service_month or HY/MQ on real property must raise ValueError
        with self.assertRaises(ValueError):
            calc_macrs(500_000, 27.5, year=1, convention="MM")
        with self.assertRaises(ValueError):
            calc_macrs(500_000, 39, year=1, convention="HY", placed_in_service_month=3)

    def test_280a_proration_and_469_str_and_rental_loss_calculators(self) -> None:
        # 1. Mixed-use STR: 136 rental days, 24 personal days, 10 full-time § 280A(d)(2) repair days
        #    Total use days = 136 + 24 = 160 (repair days excluded!) -> ratio = 136/160 = 0.85 exact.
        #    Since personal_days (24) > max(14, 13.6) -> § 280A(d)(1) residence gross-income cap applies!
        pr_res = calc_280a_rental_proration(
            rental_days=136,
            personal_days=24,
            repair_maintenance_days=10,
            shared_expenses={
                "utilities": "4000.00",
                "insurance": "2400.00",
                "hoa_and_repairs": "5600.00",
            },
            direct_rental_expenses="5400.00",  # Airbnb host fees + turnover cleaning 100% rental!
            mortgage_interest_and_taxes="18000.00",
            depreciation_full_year="15384.00",
            gross_rents="32000.00",
        )
        self.assertEqual(pr_res["total_use_days"], 160)
        self.assertEqual(pr_res["rental_use_ratio"], Decimal("0.85"))
        self.assertTrue(pr_res["is_dwelling_residence_280ad"])
        self.assertEqual(pr_res["direct_rental_expenses"], Decimal("5400.00"))
        self.assertEqual(pr_res["prorated_shared_expenses"], Decimal("10200.00"))
        self.assertEqual(pr_res["prorated_interest_and_taxes"], Decimal("15300.00"))
        self.assertEqual(pr_res["prorated_depreciation"], Decimal("13076.40"))
        self.assertEqual(pr_res["total_allocable_rental_expenses"], Decimal("43976.40"))
        # § 280A(c)(5) caps deductions at $32,000.00 gross rents (Tier 1 = $20,700; Tier 2 = $10,200; Tier 3 depr = $1,100)
        self.assertEqual(pr_res["tier1_direct_and_interest_taxes"], Decimal("20700.00"))
        self.assertEqual(pr_res["tier2_operating_allowed"], Decimal("10200.00"))
        self.assertEqual(pr_res["tier3_depreciation_allowed"], Decimal("1100.00"))
        self.assertEqual(pr_res["net_schedule_e_income_or_loss"], Decimal("0.00"))
        self.assertEqual(pr_res["disallowed_carryover_280ac5"], Decimal("11976.40"))

        # 2. Non-residence STR (180 rental days, 15 personal days <= 10% of 180 = 18 days; 5 repair days excluded)
        #    Ratio = 180 / 195 = 12/13; net loss flows into § 469!
        pr_nonres = calc_280a_rental_proration(
            rental_days=180,
            personal_days=15,
            repair_maintenance_days=5,
            shared_expenses="13000.00",
            direct_rental_expenses="4200.00",
            mortgage_interest_and_taxes="19500.00",
            depreciation_full_year="16250.00",
            gross_rents="28000.00",
        )
        self.assertFalse(pr_nonres["is_dwelling_residence_280ad"])
        # 12/13 * 13000 = 12000; 12/13 * 19500 = 18000; 12/13 * 16250 = 15000; + 4200 direct = 49200 -> -$21,200.00
        self.assertEqual(pr_nonres["total_allocable_rental_expenses"], Decimal("49200.00"))
        self.assertEqual(pr_nonres["net_schedule_e_income_or_loss"], Decimal("-21200.00"))

        # 3a. § 469 STR <= 7-day avg stay + Test 3 material participation (>100 hrs and >= every other person)
        str_nonpass = calc_469_str_and_rental_loss(
            "-21200.00",
            average_customer_stay_days="4.5",
            taxpayer_hours="124.5",
            max_other_individual_hours="98",
            prior_suspended_passive_loss="9000.00",
        )
        self.assertEqual(str_nonpass["activity_classification"], "nonpassive")
        self.assertTrue(str_nonpass["str_7day_exception_applies"])
        self.assertTrue(str_nonpass["material_participation_met"])
        self.assertEqual(str_nonpass["recommended_macrs_recovery_years"], 39)
        self.assertEqual(str_nonpass["deductible_nonpassive_loss_against_ordinary"], Decimal("21200.00"))
        # Prior-year suspended passive loss ($9,000) stays suspended under IRC § 469(f)(1)!
        self.assertEqual(str_nonpass["ending_suspended_passive_loss"], Decimal("9000.00"))

        # 3b. § 469 STR <= 7-day avg stay FAILING Test 3 (cleaner worked 130 hrs > taxpayer 115 hrs):
        #     Passive AND statutorily INELIGIBLE for § 469(i) $25k rental allowance!
        str_fail_mp = calc_469_str_and_rental_loss(
            "-18000.00",
            average_customer_stay_days="5.2",
            taxpayer_hours="115",
            other_individuals_hours=["130", "40"],
            active_participation=True,
            magi="85000.00",
            prior_suspended_passive_loss="4000.00",
        )
        self.assertEqual(str_fail_mp["activity_classification"], "passive")
        self.assertFalse(str_fail_mp["material_participation_met"])
        self.assertFalse(str_fail_mp["sec_469i_special_allowance_eligible"])
        self.assertEqual(str_fail_mp["sec_469i_allowance_used"], Decimal("0.00"))
        self.assertEqual(str_fail_mp["ending_suspended_passive_loss"], Decimal("22000.00"))

        # 3c. Long-term rental (avg stay 365 days) with active participation & $100k-$150k MAGI phase-out
        needs_magi = calc_469_str_and_rental_loss(
            "-20000.00",
            average_customer_stay_days=365,
            active_participation=True,
            magi=None,
        )
        self.assertEqual(needs_magi["status"], "NEEDS_FACTS")

        ltr_phased = dispatch_calc(
            "469_str_and_rental_loss",
            {
                "current_year_net_rental": "-20000.00",
                "average_customer_stay_days": 365,
                "active_participation": True,
                "magi": "124000.00",  # $24k over $100k -> 50% reduction = $12k -> $13,000.00 allowance
                "other_passive_income": "2500.00",
                "prior_suspended_passive_loss": "6000.00",
            },
        )
        # Total loss pool = $20,000 + $6,000 = $26,000; $2,500 absorbed by passive income -> $23,500 rem;
        # $13,000 allowed under § 469(i) -> $15,500 total allowable, $10,500 ending suspended!
        self.assertEqual(ltr_phased["sec_469i_allowance_available"], Decimal("13000.00"))
        self.assertEqual(ltr_phased["sec_469i_allowance_used"], Decimal("13000.00"))
        self.assertEqual(ltr_phased["total_allowable_loss_this_year"], Decimal("15500.00"))
        self.assertEqual(ltr_phased["ending_suspended_passive_loss"], Decimal("10500.00"))

    # -------------------------------------------------------------------------
    # 5. FIFO Per-Wallet Engine, Cross-Account/IRA Wash Sales, § 1256 & § 1212(b)
    # -------------------------------------------------------------------------

    def test_per_wallet_fifo_self_custody_transfer_staking_and_rsu_basis_override(self) -> None:
        events = [
            # 1. Coinbase purchase of 1.0 BTC in 2023 ($27,500.00)
            {
                "type": "buy",
                "account": "Coinbase",
                "symbol": "BTC",
                "date": "2023-05-10",
                "qty": "1.00000000",
                "cost_basis": "27500.00",
                "lot_id": "cb-btc-2023",
            },
            # 2. Ledger Cold Wallet already holds a newer 0.5 BTC lot bought in Nov 2024 ($46,000.00)
            {
                "type": "buy",
                "account": "Ledger Cold",
                "symbol": "BTC",
                "date": "2024-11-20",
                "qty": "0.50000000",
                "cost_basis": "46000.00",
                "lot_id": "ledger-btc-2024",
            },
            # 3. Non-taxable self-custody transfer on 2025-02-15: 1.0 BTC Coinbase -> Ledger Cold
            #    with $35.00 outbound withdrawal fee capitalized into basis ($27,535.00) & 2023-05-10 acq_date!
            {
                "type": "transfer",
                "from_account": "Coinbase",
                "to_account": "Ledger Cold",
                "symbol": "BTC",
                "date": "2025-02-15",
                "qty": "1.00000000",
                "fee": "35.00",
            },
            # 4. Sale of 1.2 BTC from Ledger Cold on 2025-08-20 for $114,000.00 (Form 1099-DA noncovered):
            #    Strict chronological FIFO MUST consume 1.0 BTC from 2023-05-10 ($27,535.00, LT) FIRST,
            #    then 0.2 BTC from 2024-11-20 (0.2/0.5 * $46,000 = $18,400.00, ST)!
            {
                "type": "sell",
                "account": "Ledger Cold",
                "symbol": "BTC",
                "date": "2025-08-20",
                "qty": "1.20000000",
                "proceeds": "114000.00",
                "basis_reported_to_irs": False,
                "reported_on_1099b": True,
                "sale_id": "da-btc-sale",
            },
            # 5. Rev. Rul. 2023-14 ETH staking reward on 2025-04-01 (2.5 ETH @ $1,920/ETH = $4,800.00 ordinary income)
            #    sold 1.0 ETH on 2025-10-15 for $2,650.00 (basis = 1.0/2.5 * $4,800 = $1,920.00 -> +$730.00 ST gain)
            {
                "type": "staking_reward",
                "account": "Kraken Staking",
                "symbol": "ETH",
                "date": "2025-04-01",
                "qty": "2.50000000",
                "fmv_per_unit": "1920.00",
            },
            {
                "type": "sell",
                "account": "Kraken Staking",
                "symbol": "ETH",
                "date": "2025-10-15",
                "qty": "1.00000000",
                "proceeds": "2650.00",
                "basis_reported_to_irs": False,
                "reported_on_1099b": False,
                "sale_id": "eth-stake-sale",
            },
            # 6. RSU vest of 100 sh ACME on 2025-03-01 at $145.50/sh W-2 FMV ($14,550.00), sold 2025-03-02
            #    for $15,200.00 where broker 1099-B Box A erroneously reported $0.00 covered basis!
            {
                "type": "rsu_vest",
                "account": "E*TRADE Equity",
                "symbol": "ACME",
                "date": "2025-03-01",
                "qty": "100",
                "vest_fmv_per_share": "145.50",
                "broker_reported_basis_cents": 0,
            },
            {
                "type": "sell",
                "account": "E*TRADE Equity",
                "symbol": "ACME",
                "date": "2025-03-02",
                "qty": "100",
                "proceeds": "15200.00",
                "basis_reported_to_irs": True,
                "reported_on_1099b": True,
                "sale_id": "rsu-acme-sale",
            },
        ]

        res = reconcile_fifo_lots(events, tax_year=2025)
        self.assertEqual(res["non_taxable_transfer_count"], 1)
        self.assertEqual(res["capitalized_transfer_fees_cents"], 35_00)
        self.assertEqual(res["staking_ordinary_income_cents"], 4_800_00)

        by_sale = {d["sale_id"]: d for d in res["dispositions"]}

        # BTC sale: $114,000 proceeds split 1.0/1.2 ($95,000) LT vs 0.2/1.2 ($19,000) ST
        btc_sale = by_sale["da-btc-sale"]
        self.assertEqual(len(btc_sale["slices"]), 2)
        sl_lt, sl_st = btc_sale["slices"]
        self.assertEqual(sl_lt["date_acquired"], "2023-05-10")
        self.assertEqual(sl_lt["term"], "long")
        self.assertEqual(sl_lt["proceeds_cents"], 95_000_00)
        self.assertEqual(sl_lt["recovered_cost_basis_cents"], 27_535_00)
        self.assertEqual(sl_lt["realized_gain_loss_cents"], 67_465_00)
        self.assertEqual(sl_lt["digital_asset_8949_box"], "K")

        self.assertEqual(sl_st["date_acquired"], "2024-11-20")
        self.assertEqual(sl_st["term"], "short")
        self.assertEqual(sl_st["proceeds_cents"], 19_000_00)
        self.assertEqual(sl_st["recovered_cost_basis_cents"], 18_400_00)
        self.assertEqual(sl_st["realized_gain_loss_cents"], 600_00)
        self.assertEqual(sl_st["digital_asset_8949_box"], "H")

        # ETH staking sale: $2,650.00 - $1,920.00 = +$730.00 ST gain (Box C / DA Box I)
        eth_sale = by_sale["eth-stake-sale"]
        self.assertEqual(eth_sale["recovered_cost_basis_cents"], 1_920_00)
        self.assertEqual(eth_sale["realized_gain_loss_cents"], 730_00)
        self.assertEqual(eth_sale["slices"][0]["digital_asset_8949_box"], "I")

        # RSU ACME sale: Col (e) = $0.00 broker basis, Code 'B', Col (g) = -$14,550.00, true gain = +$650.00!
        rsu_sale = by_sale["rsu-acme-sale"]
        rsu_sl = rsu_sale["slices"][0]
        self.assertEqual(rsu_sl["form_8949_col_e_basis_cents"], 0)
        self.assertEqual(rsu_sl["adjustment_codes"], "B")
        self.assertEqual(rsu_sl["form_8949_col_g_adjustment_cents"], -14_550_00)
        self.assertEqual(rsu_sl["realized_gain_loss_cents"], 650_00)

        # Feed RSU Lot1099B directly into split_1099b_input -> routes to f8949_A with Code B & +$650.00 gain!
        split_res = split_1099b_input(lots_data=[rsu_sale["lots_1099b"][0].__dict__], tax_year=2025)
        self.assertEqual(len(split_res["buckets"]["f8949_A"]), 1)
        self.assertEqual(split_res["buckets"]["f8949_A"][0]["form_8949_gain_loss_cents"], 650_00)

        # Ending open lots: 0.3 BTC in Ledger Cold ($27,600.00) and 1.5 ETH in Kraken Staking ($2,880.00)
        open_by_acct = {(l["account"], l["symbol"]): l for l in res["ending_open_lots"]}
        self.assertEqual(open_by_acct[("Ledger Cold", "BTC")]["remaining_qty"], Decimal("0.30000000"))
        self.assertEqual(open_by_acct[("Ledger Cold", "BTC")]["remaining_basis_cents"], 27_600_00)
        self.assertEqual(open_by_acct[("Kraken Staking", "ETH")]["remaining_qty"], Decimal("1.50000000"))
        self.assertEqual(open_by_acct[("Kraken Staking", "ETH")]["remaining_basis_cents"], 2_880_00)

    def test_cross_account_cross_year_and_ira_wash_sale_scanner_and_1256_1212b(self) -> None:
        # 1. Cross-account + Dec->Jan wash sale with partial Roth IRA (permanent) + partial Taxable (tacked)
        #    + spot BTC loss sale excluded from IRC § 1091!
        sales = [
            {
                "lot_id": "S-NVDA-1",
                "account": "Schwab Taxable",
                "symbol": "NVDA",
                "qty": "100",
                "date_acquired": "2025-02-10",
                "date_sold": "2025-12-18",
                "proceeds": "11000.00",
                "cost_basis": "14000.00",  # -$3,000.00 loss on 100 shares ($30/sh loss)
            },
            {
                "lot_id": "S-BTC-1",
                "account": "Coinbase",
                "symbol": "BTC",
                "qty": "0.50",
                "date_acquired": "2025-11-01",
                "date_sold": "2025-12-20",
                "proceeds": "44000.00",
                "cost_basis": "48000.00",  # -$4,000.00 spot crypto loss -> NOT subject to § 1091!
            },
        ]
        purchases = [
            {
                "lot_id": "B-NVDA-IRA",
                "account": "Fidelity Roth IRA",
                "account_type": "roth_ira",
                "symbol": "NVDA",
                "qty": "40",
                "date_acquired": "2026-01-06",  # +19 days (Dec -> Jan cross-year!)
                "cost_basis": "4560.00",
            },
            {
                "lot_id": "B-NVDA-TAX",
                "account": "Vanguard Taxable",
                "account_type": "taxable",
                "symbol": "NVDA",
                "qty": "25",
                "date_acquired": "2026-01-12",  # +25 days (Dec -> Jan cross-year!)
                "cost_basis": "2900.00",
            },
            {
                "lot_id": "B-BTC-REBUY",
                "account": "Coinbase",
                "symbol": "BTC",
                "qty": "0.50",
                "date_acquired": "2025-12-22",  # +2 days, spot digital asset excluded
                "cost_basis": "44200.00",
            },
        ]

        ws = scan_wash_sales_1091(sales=sales, purchases=purchases, tax_year=2025)
        self.assertEqual(ws["wash_sale_count"], 1)
        # 65 / 100 shares replaced -> 65% of $3,000.00 = $1,950.00 disallowed ($1,200 IRA permanent + $750 taxable deferred)
        self.assertEqual(ws["total_wash_sale_disallowed_cents"], 1_950_00)
        self.assertEqual(ws["permanently_disallowed_ira_cents"], 1_200_00)
        self.assertEqual(ws["deferred_into_taxable_basis_cents"], 750_00)
        self.assertEqual(len(ws["excluded_spot_digital_assets"]), 1)

        nvda_sale = next(s for s in ws["sales"] if s["lot_id"] == "S-NVDA-1")
        self.assertEqual(nvda_sale["adjustment_code"], "W")
        self.assertEqual(nvda_sale["wash_sale_disallowed_cents"], 1_950_00)
        self.assertEqual(nvda_sale["allowed_gain_loss_cents"], -1_050_00)  # 35 unreplaced shares deductible!

        rep_by_id = {r["lot_id"]: r for r in ws["replacement_lots"]}
        # Roth IRA replacement lot gets $0 basis increase and NO holding-period tacking (Rev. Rul. 2008-5)
        ira_rep = rep_by_id["B-NVDA-IRA"]
        self.assertTrue(ira_rep["is_ira"])
        self.assertEqual(ira_rep["wash_sale_basis_added_cents"], 0)
        self.assertEqual(ira_rep["adjusted_cost_basis_cents"], 4_560_00)
        self.assertFalse(ira_rep["holding_period_tacked"])

        # Vanguard Taxable replacement lot gets +$750.00 basis ($2,900 -> $3,650) and 311 tacked days (2025-02-10..2025-12-18)
        tax_rep = rep_by_id["B-NVDA-TAX"]
        self.assertFalse(tax_rep["is_ira"])
        self.assertEqual(tax_rep["wash_sale_basis_added_cents"], 750_00)
        self.assertEqual(tax_rep["adjusted_cost_basis_cents"], 3_650_00)
        self.assertTrue(tax_rep["holding_period_tacked"])
        self.assertEqual(tax_rep["tacked_matches"][0]["tacked_holding_days"], 311)
        self.assertEqual(tax_rep["effective_tacked_acq_date"], "2025-03-07")

        # 2. IRC § 1256 (Form 6781): 40% ST / 60% LT split + § 1256(a)(2) prior-year Dec 31 MTM adjustment
        s1256 = calc_section_1256_summary(
            realized_gain_loss="18500.00",
            unrealized_year_end_mtm="6500.00",
            prior_year_mtm_gain_recognized="10000.00",  # Already taxed at prior Dec 31 MTM
        )
        self.assertEqual(s1256["sec_1256a2_prior_mtm_adjustment_cents"], -10_000_00)
        self.assertEqual(s1256["net_section_1256_cents"], 15_000_00)
        self.assertEqual(s1256["short_term_40pct_cents"], 6_000_00)
        self.assertEqual(s1256["long_term_60pct_cents"], 9_000_00)

        # Odd-penny conservation check ($100.03 -> $40.01 ST + $60.02 LT = $100.03)
        s1256_odd = calc_section_1256_summary(realized_gain_loss="100.03")
        self.assertEqual(s1256_odd["short_term_40pct_cents"], 40_01)
        self.assertEqual(s1256_odd["long_term_60pct_cents"], 60_02)
        self.assertEqual(
            s1256_odd["short_term_40pct_cents"] + s1256_odd["long_term_60pct_cents"],
            s1256_odd["net_section_1256_cents"],
        )

        # 3. IRC §§ 1211(b) & 1212(b) Capital Loss Limit & ST-first Carryover Worksheet
        #    Net ST = -$2,200.00, Net LT = -$6,800.00
        c_single = calc_capital_loss_carryover_1212b(
            net_short_term="-2200.00",
            net_long_term="-6800.00",
            filing_status="single",
        )
        self.assertEqual(c_single["capital_loss_deduction_allowed_cents"], 3_000_00)
        self.assertEqual(c_single["form_1040_line_7_signed_cents"], -3_000_00)
        self.assertEqual(c_single["short_term_loss_absorbed_cents"], 2_200_00)
        self.assertEqual(c_single["long_term_loss_absorbed_cents"], 800_00)
        self.assertEqual(c_single["short_term_carryover_cents"], 0)
        self.assertEqual(c_single["long_term_carryover_cents"], 6_000_00)

        c_mfs = calc_capital_loss_carryover_1212b(
            net_short_term="-2200.00",
            net_long_term="-6800.00",
            filing_status="mfs",
        )
        self.assertEqual(c_mfs["capital_loss_deduction_allowed_cents"], 1_500_00)
        self.assertEqual(c_mfs["short_term_loss_absorbed_cents"], 1_500_00)
        self.assertEqual(c_mfs["long_term_loss_absorbed_cents"], 0)
        self.assertEqual(c_mfs["short_term_carryover_cents"], 700_00)
        self.assertEqual(c_mfs["long_term_carryover_cents"], 6_800_00)

    def test_scorp_converted_ccorp_1368c_aep_and_7203_ordering_divergence(self) -> None:
        # Exact Boss Case 05 (Olympic Precision Mfg Inc. TY 2026) trap that broke Gemini Flash:
        # Beg Stock Basis = $207,747.61, Beg AAA = $175,747.61, Beg AE&P = $18,500.00
        # 2026 OBI = $234,300.88, Nonded 16c = $1,156.12, Gross Distributions = $473,600.00, Bank Guar Loan = $114,918.00
        # M-2 AAA increases by net (OBI - Nonded) = +$233,144.76 BEFORE distributions -> Avail AAA = $408,892.37
        # Tier 1 AAA = $408,892.37 (Ending AAA = $0.00), Tier 2 AE&P Dividend = $18,500.00 (1099-DIV, Ending AE&P = $0.00)
        # Nondividend Dist 16d = $473,600 - $18,500 = $455,100.00
        # Form 7203 Line 5 Basis before dist = $207,747.61 + $234,300.88 = $442,048.49 (Nonded 16c comes AFTER Line 6 dist!)
        # Capital Gain = $455,100.00 - $442,048.49 = $13,051.51 (NOT $14,207.63!)
        from local_cpa.calc import calc_scorp_basis

        r26 = calc_scorp_basis(
            beginning_stock_basis="207747.61",
            income_items="234300.88",
            distributions="473600.00",
            nondeductible_expenses="1156.12",
            bank_guaranteed_loans="114918.00",
            beginning_aaa="175747.61",
            beginning_aep="18500.00",
        )
        self.assertEqual(r26["tier1_aaa_distribution"], 408892.37)
        self.assertEqual(r26["ending_aaa"], 0.0)
        self.assertEqual(r26["aep_dividend_1368c2"], 18500.0)
        self.assertTrue(r26["requires_1099_div"])
        self.assertEqual(r26["ending_aep"], 0.0)
        self.assertEqual(r26["nondividend_distributions_16d"], 455100.0)
        self.assertEqual(r26["stock_basis_after_income"], 442048.49)
        self.assertEqual(r26["taxable_capital_gain_distributions"], 13051.51)
        self.assertEqual(r26["ending_stock_basis"], 0.0)


if __name__ == "__main__":
    unittest.main()
