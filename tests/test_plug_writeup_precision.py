"""
Regression tests for PLUG multi-year shoebox benchmark write-up & 1099 precision fixes:
  1. Corporate-sponsored stadium/arena/ballpark/suite hospitality (`T-MOBILE PARK SUITE BOX SEATTLE`)
     excluded from telecom utility auto-categorization (`6250`) and routed to `meals_entertainment`
     exception review (`guardrail_block`).
  2. Bank-funded TPSO merchant-checkout payments (`ACH DEBIT PAYPAL *...`, `SQ *`, `STRIPE *`,
     `VENMO *PURCHASE` / `GOODS & SERVICES`) allocated to `IRC § 6050W` excluded TPSO bucket in
     `compute_1099_nec_worksheet()` even when debited from checking alongside direct Zelle/Check
     payments to the same non-corporate vendor (while keeping PayPal Friends & Family reportable).
  3. `pair_transfers()` default `window_days=7` for 5-to-6-day holiday autopay clearing lags,
     `import_bank_csv()` optional inclusive `start_date` / `end_date` cutoff filtering for
     `Rev. Rul. 78-38` Dec 31 straddling credit-card statements, state `DEPT OF REVENUE EXCISE TAX` /
     `SALES TAX` / `RETAIL TAX` routed to `6230` (never `3300` personal `1040-ES` equity), and
     `upsert_vendor()` masked 3-to-4 char TIN suffix extraction (`34-XXXX812`, `812`, `4812`).
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from local_cpa.guardrails import (
    detect_guardrails,
    is_auto_approve_blocked,
    lookup_merchant_pack,
)
from local_cpa.ledger import post_entry, verify_chain
from local_cpa.review import (
    approve_transactions,
    get_review_queue,
    list_vendors,
    mark_transfer,
    post_ready_transactions,
    reclass_posted_entry,
    split_transaction,
    upsert_rule,
    upsert_vendor,
)
from local_cpa.smb_intake import import_bank_csv, pair_transfers
from local_cpa.tax_1099 import compute_1099_nec_worksheet
from local_cpa.workspaces import (
    add_bank_account,
    create_workspace,
    open_workspace_ledger_ro,
    resolve_workspace_paths,
)


class TestPlugWriteupPrecision(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # -------------------------------------------------------------------------
    # 1. Stadium / Ballpark / Suite Hospitality vs. Telecom Utility Rules
    # -------------------------------------------------------------------------

    def test_tmobile_park_and_stadium_hospitality_excluded_from_utilities_and_routed_to_exception(self) -> None:
        # Venue/stadium/arena/suite/ticket descriptors must NEVER match telecom/airline/insurance merchant pack
        venue_payees = [
            "T-MOBILE PARK SUITE BOX SEATTLE",
            "TMOBILE PARK CONCESSIONS SEATTLE WA",
            "T-MOBILE ARENA LAS VEGAS NV",
            "AT&T STADIUM SUITE BOX ARLINGTON",
            "VERIZON ARENA TICKETS",
            "STATE FARM STADIUM GLENDALE",
            "PROGRESSIVE FIELD BOX OFFICE",
            "ALASKA AIRLINES ARENA SEATTLE",
            "AMERICAN AIRLINES CENTER DALLAS",
            "FENWAY PARK LUXURY SUITE",
            "MARINERS STADIUM TICKETS",
        ]
        for payee in venue_payees:
            with self.subTest(venue=payee):
                self.assertIsNone(
                    lookup_merchant_pack(payee),
                    f"Venue {payee!r} must not auto-match merchant_pack utility/travel/insurance rules",
                )
                g = detect_guardrails(payee, payee, -520_00, "credit_card")
                self.assertIn("meals_entertainment", g["flags"])
                self.assertTrue(g["auto_approve_blocked"])
                self.assertIsNone(g["suggested_account_code"])
                blocked, reason = is_auto_approve_blocked(payee, payee)
                self.assertTrue(blocked)
                self.assertIn("274", reason)

        # Legitimate telecom payees (including city names with 'PARK' like Overland Park) MUST still match 6250
        for telecom_payee in (
            "T-MOBILE",
            "T-MOBILE BUSINESS WIRELESS",
            "TMOBILE AUTOPAY WIRELESS",
            "T-MOBILE OVERLAND PARK KS",
            "VERIZON WIRELESS",
            "AT&T FIBER",
        ):
            with self.subTest(telecom=telecom_payee):
                mp = lookup_merchant_pack(telecom_payee)
                self.assertIsNotNone(mp, f"Expected telecom match for {telecom_payee!r}")
                assert mp is not None
                self.assertEqual(mp["account_code"], "6250")

        # End-to-end intake & review queue verification (even with an active T-MOBILE auto-approve client rule!)
        slug = "plug-stadium"
        create_workspace(slug, "Plug Consulting LLC", tax_year=2026, data_dir=self.data_dir)
        cc = add_bank_account(
            slug,
            account_code="2110",
            institution="Chase Ink",
            last4="8844",
            kind="credit_card",
            sign_convention="positive_outflow",
            opening_balance_cents=0,
            opening_date="2026-01-01",
            data_dir=self.data_dir,
        )

        # Client previously saved an auto-approve rule for wireless carrier T-MOBILE -> 6250 Utilities
        upsert_rule(
            slug,
            pattern="T-MOBILE",
            match_type="contains",
            target_account_code="6250",
            auto_approve=True,
            data_dir=self.data_dir,
        )
        # Attempting to create an auto-approve rule directly on T-MOBILE PARK must be rejected
        with self.assertRaises(ValueError):
            upsert_rule(
                slug,
                pattern="T-MOBILE PARK",
                match_type="contains",
                target_account_code="6250",
                auto_approve=True,
                data_dir=self.data_dir,
            )

        csv_bytes = (
            b"Date,Description,Amount\n"
            b"2026-07-10,T-MOBILE WIRELESS BILL,145.00\n"
            b"2026-07-18,T-MOBILE PARK SUITE BOX SEATTLE,520.00\n"
        )
        res = import_bank_csv(
            slug,
            cc["id"],
            csv_bytes,
            filename="july_card.csv",
            opening_balance_cents=0,
            closing_balance_cents=665_00,
            data_dir=self.data_dir,
        )
        self.assertTrue(res["reconciled_tie_out"])

        q = get_review_queue(slug, data_dir=self.data_dir)
        txns_by_desc = {
            t["raw_description"]: t
            for g in q["groups"]
            for t in g["transactions"]
        }
        # Legitimate wireless bill auto-approved to 6250
        wireless_txn = txns_by_desc["T-MOBILE WIRELESS BILL"]
        self.assertEqual(wireless_txn["status"], "ready")
        self.assertEqual(wireless_txn["target_account_code"], "6250")

        # Ballpark suite box MUST remain needs_review, MUST NOT be coded to 6250, and MUST be a guardrail_block exception
        stadium_txn = txns_by_desc["T-MOBILE PARK SUITE BOX SEATTLE"]
        self.assertEqual(stadium_txn["status"], "needs_review")
        self.assertNotEqual(stadium_txn["target_account_code"], "6250")
        self.assertIsNone(stadium_txn["target_account_code"])
        self.assertIn("meals_entertainment", stadium_txn["guardrail_flags"])
        self.assertEqual(stadium_txn["exception_bucket"], "guardrail_block")

    # -------------------------------------------------------------------------
    # 2. Mixed-Rail Bank-Debited TPSO (IRC § 6050W) vs. Zelle/Check (1099-NEC)
    # -------------------------------------------------------------------------

    def test_mixed_rail_bank_funded_tpso_excluded_from_1099_nec_while_zelle_reportable(self) -> None:
        slug = "plug-1099-rails"
        create_workspace(slug, "Plug Design Studio LLC", tax_year=2026, data_dir=self.data_dir)
        chk = add_bank_account(
            slug,
            account_code="1010",
            institution="Chase Checking",
            last4="4411",
            kind="checking",
            sign_convention="positive_inflow",
            opening_balance_cents=25000_00,
            opening_date="2026-01-01",
            data_dir=self.data_dir,
        )

        v_marcus = upsert_vendor(
            slug,
            name="Marcus Vance Studio",
            tax_classification="individual_sole_prop",
            w9_status="missing",
            aliases=["MARCUS VANCE", "MARCUS VANCE STUDIO"],
            data_dir=self.data_dir,
        )
        v_sq = upsert_vendor(
            slug,
            name="Elena Audio Lab",
            tax_classification="single_member_llc",
            w9_status="missing",
            aliases=["ELENA AUDIO LAB"],
            data_dir=self.data_dir,
        )
        v_fnf = upsert_vendor(
            slug,
            name="Devon Copywriting",
            tax_classification="individual_sole_prop",
            w9_status="received",
            tin_last4="34-XXXX812",
            aliases=["DEVON COPYWRITING"],
            data_dir=self.data_dir,
        )

        # Checking CSV mixing bank-debited TPSO checkouts and direct Zelle/Check/Friends-and-Family
        csv_bytes = (
            b"Date,Description,Amount\n"
            b"2026-03-10,ACH DEBIT PAYPAL *MARCUS VANCE,-1400.00\n"
            b"2026-04-15,ZELLE PAYMENT TO MARCUS VANCE,-1200.00\n"
            b"2026-05-02,ACH DEBIT SQ *ELENA AUDIO LAB,-1500.00\n"
            b"2026-05-12,ACH DEBIT STRIPE *ELENA AUDIO LAB,-900.00\n"
            b"2026-05-20,ACH DEBIT VENMO *PURCHASE ELENA AUDIO LAB,-700.00\n"
            b"2026-06-01,ACH DEBIT PAYPAL *DEVON COPYWRITING FRIENDS & FAMILY,-2100.00\n"
            b"2026-06-15,ACH DEBIT PAYPAL *UNMAPPED PHOTOGRAPHER,-2400.00\n"
            b"2026-06-20,ZELLE TO UNMAPPED ILLUSTRATOR,-2300.00\n"
        )
        imp = import_bank_csv(
            slug,
            chk["id"],
            csv_bytes,
            filename="checking_2026.csv",
            opening_balance_cents=25000_00,
            closing_balance_cents=12500_00,
            data_dir=self.data_dir,
        )
        self.assertTrue(imp["reconciled_tie_out"])

        q = get_review_queue(slug, data_dir=self.data_dir)
        by_desc = {
            t["raw_description"]: t["bank_txn_id"]
            for g in q["groups"]
            for t in g["transactions"]
        }

        approve_transactions(
            slug,
            [
                by_desc["ACH DEBIT PAYPAL *MARCUS VANCE"],
                by_desc["ZELLE PAYMENT TO MARCUS VANCE"],
            ],
            target_account_code="6110",
            vendor_id=v_marcus["id"],
            data_dir=self.data_dir,
        )
        approve_transactions(
            slug,
            [
                by_desc["ACH DEBIT SQ *ELENA AUDIO LAB"],
                by_desc["ACH DEBIT STRIPE *ELENA AUDIO LAB"],
                by_desc["ACH DEBIT VENMO *PURCHASE ELENA AUDIO LAB"],
            ],
            target_account_code="6110",
            vendor_id=v_sq["id"],
            data_dir=self.data_dir,
        )
        approve_transactions(
            slug,
            [by_desc["ACH DEBIT PAYPAL *DEVON COPYWRITING FRIENDS & FAMILY"]],
            target_account_code="6110",
            vendor_id=v_fnf["id"],
            data_dir=self.data_dir,
        )
        approve_transactions(
            slug,
            [
                by_desc["ACH DEBIT PAYPAL *UNMAPPED PHOTOGRAPHER"],
                by_desc["ZELLE TO UNMAPPED ILLUSTRATOR"],
            ],
            target_account_code="6110",
            data_dir=self.data_dir,
        )
        post_ready_transactions(slug, data_dir=self.data_dir)

        ws = compute_1099_nec_worksheet(slug, tax_year=2026, data_dir=self.data_dir)
        by_vendor = {v["vendor_name"]: v for v in ws["vendors"]}

        # Marcus Vance Studio: $1,400 PayPal G&S excluded (IRC § 6050W), $1,200 Zelle reportable (< $2,000 TY26 threshold)
        marcus_row = by_vendor["Marcus Vance Studio"]
        self.assertEqual(marcus_row["reportable_rail_cents"], 1200_00)
        self.assertEqual(marcus_row["excluded_card_or_tpso_cents"], 1400_00)
        self.assertEqual(marcus_row["total_paid_cents"], 2600_00)
        self.assertFalse(marcus_row["requires_1099_nec"])
        self.assertTrue(marcus_row["approaching_threshold"])

        # Elena Audio Lab: 100% paid via SQ *, STRIPE *, and VENMO *PURCHASE ($3,100 excluded, $0 reportable)
        elena_row = by_vendor["Elena Audio Lab"]
        self.assertEqual(elena_row["reportable_rail_cents"], 0)
        self.assertEqual(elena_row["excluded_card_or_tpso_cents"], 3100_00)
        self.assertFalse(elena_row["requires_1099_nec"])
        self.assertFalse(elena_row["w9_action_needed"])

        # Devon Copywriting: PayPal explicitly flagged Friends & Family -> $2,100 reportable (>= $2,000)
        devon_row = by_vendor["Devon Copywriting"]
        self.assertEqual(devon_row["reportable_rail_cents"], 2100_00)
        self.assertEqual(devon_row["excluded_card_or_tpso_cents"], 0)
        self.assertTrue(devon_row["requires_1099_nec"])
        self.assertEqual(devon_row["tin_last4"], "812")

        # Unmapped payees also separate TPSO vs reportable rails accurately
        unmapped_by_payee = {u["payee"]: u for u in ws["unmapped_payees"]}
        self.assertEqual(unmapped_by_payee["UNMAPPED PHOTOGRAPHER"]["reportable_rail_cents"], 0)
        self.assertEqual(unmapped_by_payee["UNMAPPED PHOTOGRAPHER"]["excluded_card_or_tpso_cents"], 2400_00)
        self.assertFalse(unmapped_by_payee["UNMAPPED PHOTOGRAPHER"]["exceeds_threshold"])
        self.assertEqual(unmapped_by_payee["ZELLE TO UNMAPPED ILLUSTRATOR"]["reportable_rail_cents"], 2300_00)
        self.assertTrue(unmapped_by_payee["ZELLE TO UNMAPPED ILLUSTRATOR"]["exceeds_threshold"])

        paths = resolve_workspace_paths(slug, data_dir=self.data_dir)
        self.assertTrue(verify_chain(paths.books_db)["valid"])

    def test_split_payment_rail_metadata_and_reclass_preserve_tpso_allocation(self) -> None:
        slug = "plug-1099-split-reclass"
        create_workspace(slug, "Plug Split & Reclass LLC", tax_year=2025, data_dir=self.data_dir)
        chk = add_bank_account(
            slug,
            account_code="1010",
            kind="checking",
            sign_convention="positive_inflow",
            opening_balance_cents=10000_00,
            opening_date="2025-01-01",
            data_dir=self.data_dir,
        )
        v_sub = upsert_vendor(
            slug,
            name="Studio Subcontractor",
            tax_classification="individual_sole_prop",
            w9_status="received",
            tin_last4="4812",
            data_dir=self.data_dir,
        )

        csv_bytes = (
            b"Date,Description,Amount\n"
            b"2025-04-01,BATCH DISBURSEMENT,-1500.00\n"
            b"2025-04-10,ACH DEBIT PAYPAL *STUDIO SUBCONTRACTOR,-900.00\n"
        )
        import_bank_csv(slug, chk["id"], csv_bytes, filename="apr25.csv", data_dir=self.data_dir)
        q = get_review_queue(slug, data_dir=self.data_dir)
        by_desc = {
            t["raw_description"]: t["bank_txn_id"]
            for g in q["groups"]
            for t in g["transactions"]
        }

        # Split transaction with explicit payment_rail metadata per split line
        split_transaction(
            slug,
            by_desc["BATCH DISBURSEMENT"],
            [
                {
                    "account_code": "6110",
                    "signed_cents": -800_00,
                    "vendor_id": v_sub["id"],
                    "memo": "PayPal Goods & Services milestone",
                    "payment_rail": "tpso",
                },
                {
                    "account_code": "6110",
                    "signed_cents": -700_00,
                    "vendor_id": v_sub["id"],
                    "memo": "Direct ACH milestone",
                    "payment_rail": "ach",
                },
            ],
            data_dir=self.data_dir,
        )
        # Post PayPal * line initially to 6180 (untracked), then reclass to 6110 (tracked)
        approve_transactions(
            slug,
            [by_desc["ACH DEBIT PAYPAL *STUDIO SUBCONTRACTOR"]],
            target_account_code="6180",
            data_dir=self.data_dir,
        )
        posted = post_ready_transactions(slug, data_dir=self.data_dir)
        paypal_eid = next(
            e["entry_id"]
            for e in posted["entries"]
            if by_desc["ACH DEBIT PAYPAL *STUDIO SUBCONTRACTOR"] in e["bank_txn_ids"]
        )
        reclass_posted_entry(
            slug,
            paypal_eid,
            from_account_code="6180",
            to_account_code="6110",
            amount_cents=900_00,
            reclass_date="2025-04-30",
            reason="Reclass contractor charge to 6110",
            vendor_id=v_sub["id"],
            data_dir=self.data_dir,
        )

        ws = compute_1099_nec_worksheet(slug, tax_year=2025, data_dir=self.data_dir)
        row = ws["vendors"][0]
        # Only the $700 direct ACH line is reportable; $800 split TPSO + $900 reclassed PayPal * = $1,700 excluded!
        self.assertEqual(row["reportable_rail_cents"], 700_00)
        self.assertEqual(row["excluded_card_or_tpso_cents"], 1700_00)
        self.assertTrue(row["requires_1099_nec"])

    # -------------------------------------------------------------------------
    # 3A. pair_transfers() Default window_days=7 Holiday Lag + Explicit Override
    # -------------------------------------------------------------------------

    def test_pair_transfers_default_7_day_holiday_lag_and_explicit_window_override(self) -> None:
        slug = "plug-holiday-xfer"
        create_workspace(slug, "Plug Holiday Transfers LLC", tax_year=2025, data_dir=self.data_dir)
        chk = add_bank_account(
            slug,
            account_code="1010",
            kind="checking",
            sign_convention="positive_inflow",
            opening_balance_cents=10000_00,
            opening_date="2025-11-01",
            data_dir=self.data_dir,
        )
        cc = add_bank_account(
            slug,
            account_code="2110",
            kind="credit_card",
            sign_convention="positive_outflow",
            opening_balance_cents=2500_00,
            opening_date="2025-11-01",
            data_dir=self.data_dir,
        )

        # Thanksgiving lag: Nov 25 checking debit -> Dec 1 card credit (6 calendar days apart),
        # plus an 8-day apart line that must NOT pair under default window_days=7.
        chk_csv = (
            b"Date,Description,Amount\n"
            b"2025-11-25,CHASE CREDIT CRD AUTOPAY,-1850.00\n"
            b"2025-11-01,CHASE CREDIT CRD AUTOPAY,-400.00\n"
        )
        cc_csv = (
            b"Date,Description,Amount\n"
            b"2025-12-01,AUTOMATIC PAYMENT - THANK YOU,-1850.00\n"
            b"2025-11-09,AUTOMATIC PAYMENT - THANK YOU,-400.00\n"
        )
        import_bank_csv(slug, chk["id"], chk_csv, filename="nov_chk.csv", run_transfer_pairing=False, data_dir=self.data_dir)
        import_bank_csv(slug, cc["id"], cc_csv, filename="dec_cc.csv", run_transfer_pairing=False, data_dir=self.data_dir)

        # Explicit window_days=4 backward-compatibility: 6-day gap is NOT paired when caller specifies 4
        res_4d = pair_transfers(slug, window_days=4, data_dir=self.data_dir)
        self.assertEqual(res_4d["window_days"], 4)
        self.assertEqual(res_4d["paired_count"], 0)

        # Default pair_transfers(slug) uses window_days=7 -> pairs the 6-day Thanksgiving lag, ignores 8-day gap
        res_default = pair_transfers(slug, data_dir=self.data_dir)
        self.assertEqual(res_default["window_days"], 7)
        self.assertEqual(res_default["paired_count"], 1)
        pair = res_default["pairs"][0]
        self.assertEqual(pair["amount_cents"], 1850_00)
        self.assertEqual(pair["days_apart"], 6)
        self.assertEqual(pair["outflow_date"], "2025-11-25")
        self.assertEqual(pair["inflow_date"], "2025-12-01")

        # Approve and post the cross-month paired transfer cleanly via 1099 Transfers Clearing
        mark_transfer(
            slug,
            pair["outflow_txn_id"],
            paired_bank_txn_id=pair["inflow_txn_id"],
            data_dir=self.data_dir,
        )
        post_res = post_ready_transactions(slug, data_dir=self.data_dir)
        self.assertEqual(post_res["paired_transfers_posted"], 1)
        self.assertEqual(post_res["posted_txns"], 2)

    # -------------------------------------------------------------------------
    # 3B. import_bank_csv() Inclusive start_date / end_date Cutoff Window
    # -------------------------------------------------------------------------

    def test_import_bank_csv_date_cutoff_for_straddling_year_end_card_statement(self) -> None:
        # Mid-month Rev. Rul. 78-38 credit-card statement straddling Dec 31 (Dec 20, 2025 - Jan 19, 2026)
        straddling_csv = (
            b"Date,Description,Amount\n"
            b"2025-12-20,ADOBE CREATIVE CLOUD,59.99\n"
            b"2025-12-31,THE HOME DEPOT #4102,240.01\n"
            b"2026-01-01,GOOGLE WORKSPACE,28.00\n"
            b"2026-01-14,PAYMENT THANK YOU,-300.00\n"
            b"2026-01-19,STAPLES #0118,72.00\n"
        )

        create_workspace("plug-2025", "Plug LLC (TY2025)", tax_year=2025, data_dir=self.data_dir)
        cc25 = add_bank_account(
            "plug-2025",
            account_code="2110",
            kind="credit_card",
            sign_convention="positive_outflow",
            opening_balance_cents=500_00,
            opening_date="2025-12-20",
            data_dir=self.data_dir,
        )

        create_workspace("plug-2026", "Plug LLC (TY2026)", tax_year=2026, data_dir=self.data_dir)
        cc26 = add_bank_account(
            "plug-2026",
            account_code="2110",
            kind="credit_card",
            sign_convention="positive_outflow",
            opening_balance_cents=800_00,
            opening_date="2026-01-01",
            data_dir=self.data_dir,
        )

        # Validation: start_date > end_date must raise ValueError before any DB mutation
        with self.assertRaises(ValueError):
            import_bank_csv(
                "plug-2025",
                cc25["id"],
                straddling_csv,
                filename="amex_dec20_jan19.csv",
                start_date="2025-12-31",
                end_date="2025-12-01",
                data_dir=self.data_dir,
            )

        # Slice 1: TY2025 workspace imports inclusive <= 2025-12-31 without manual CSV pre-slicing
        res25 = import_bank_csv(
            "plug-2025",
            cc25["id"],
            straddling_csv,
            filename="amex_dec20_jan19.csv",
            start_date="2025-12-20",
            end_date="2025-12-31",
            opening_balance_cents=500_00,
            closing_balance_cents=800_00,  # $500 + $59.99 + $240.01 = $800.00 owed on Dec 31
            data_dir=self.data_dir,
        )
        self.assertEqual(res25["rows_before_date_filter"], 5)
        self.assertEqual(res25["skipped_out_of_window_rows"], 3)
        self.assertEqual(res25["rows_inserted"], 2)
        self.assertTrue(res25["reconciled_tie_out"])
        self.assertEqual(res25["period_start"], "2025-12-20")
        self.assertEqual(res25["period_end"], "2025-12-31")

        con25 = open_workspace_ledger_ro("plug-2025", data_dir=self.data_dir)
        try:
            dates25 = [
                r["txn_date"]
                for r in con25.execute("SELECT txn_date FROM bank_txns ORDER BY txn_date ASC").fetchall()
            ]
        finally:
            con25.close()
        self.assertEqual(dates25, ["2025-12-20", "2025-12-31"])

        # Slice 2: TY2026 workspace imports inclusive >= 2026-01-01 from the exact same CSV bytes
        res26 = import_bank_csv(
            "plug-2026",
            cc26["id"],
            straddling_csv,
            filename="amex_dec20_jan19.csv",
            start_date="2026-01-01",
            end_date="2026-12-31",
            opening_balance_cents=800_00,
            closing_balance_cents=600_00,  # $800 + $28 - $300 + $72 = $600.00 owed on Jan 19
            data_dir=self.data_dir,
        )
        self.assertEqual(res26["rows_before_date_filter"], 5)
        self.assertEqual(res26["skipped_out_of_window_rows"], 2)
        self.assertEqual(res26["rows_inserted"], 3)
        self.assertTrue(res26["reconciled_tie_out"])
        self.assertEqual(res26["period_start"], "2026-01-01")
        self.assertEqual(res26["period_end"], "2026-01-19")

        con26 = open_workspace_ledger_ro("plug-2026", data_dir=self.data_dir)
        try:
            dates26 = [
                r["txn_date"]
                for r in con26.execute("SELECT txn_date FROM bank_txns ORDER BY txn_date ASC").fetchall()
            ]
        finally:
            con26.close()
        self.assertEqual(dates26, ["2026-01-01", "2026-01-14", "2026-01-19"])

        # Re-importing the exact same CSV with start_date="2026-01-01" skips 100% as cross-batch duplicates
        res26_dup = import_bank_csv(
            "plug-2026",
            cc26["id"],
            straddling_csv,
            filename="amex_dec20_jan19_reimport.csv",
            start_date="2026-01-01",
            end_date="2026-12-31",
            data_dir=self.data_dir,
        )
        self.assertEqual(res26_dup["rows_inserted"], 0)
        self.assertEqual(res26_dup["cross_batch_duplicates_skipped"], 3)

        # Out-of-window cutoff matching 0 rows returns cleanly with 0 rows inserted and no bogus batch
        res_empty = import_bank_csv(
            "plug-2026",
            cc26["id"],
            straddling_csv,
            filename="amex_dec20_jan19.csv",
            start_date="2027-01-01",
            end_date="2027-12-31",
            data_dir=self.data_dir,
        )
        self.assertIsNone(res_empty["batch_id"])
        self.assertEqual(res_empty["rows_inserted"], 0)
        self.assertEqual(res_empty["skipped_out_of_window_rows"], 5)

    # -------------------------------------------------------------------------
    # 3C. Sales / Excise / Retail Tax Remittances vs. 1040-ES Income Tax Equity
    # -------------------------------------------------------------------------

    def test_sales_and_excise_tax_remittances_not_misclassified_as_3300_owner_equity(self) -> None:
        business_tax_cases = [
            "WA DEPT OF REVENUE EXCISE TAX",
            "ACH DEBIT DEPT OF REVENUE SALES TAX",
            "STATE DEPT OF REVENUE RETAIL TAX",
            "CA CDTFA SALES & USE TAX",
            "CITY OF SEATTLE B&O TAX",
            "COUNTY TREASURER PROPERTY TAX",
        ]
        for desc in business_tax_cases:
            with self.subTest(business_tax=desc):
                g = detect_guardrails(desc, desc, -3400_00, "checking")
                self.assertEqual(g["suggested_account_code"], "6230")
                self.assertNotEqual(g["suggested_account_code"], "3300")
                self.assertIn("business_tax_remittance", g["flags"])
                self.assertNotIn("tax_payment_equity", g["flags"])
                self.assertTrue(g["auto_approve_blocked"])
                self.assertFalse(g["de_minimis_flag"])

        # Personal / federal / state income tax authorities still suggest 3300 Owner Estimated Taxes Paid
        for income_tax_desc in (
            "IRS USATAXPYMT 1040ES",
            "EFTPS FEDERAL TAX",
            "CA FRANCHISE TAX BOARD 540ES",
            "OR DEPT OF REVENUE 1040ES",
        ):
            with self.subTest(income_tax=income_tax_desc):
                g_inc = detect_guardrails(income_tax_desc, income_tax_desc, -3500_00, "checking")
                self.assertEqual(g_inc["suggested_account_code"], "3300")
                self.assertIn("tax_payment_equity", g_inc["flags"])
                self.assertTrue(g_inc["auto_approve_blocked"])

        # Verify waterfall translation in Schedule C and S-Corp workspaces
        create_workspace("plug-tax-sc", "Plug Retail Sole Prop", tax_year=2026, data_dir=self.data_dir)
        chk_sc = add_bank_account("plug-tax-sc", account_code="1010", kind="checking", data_dir=self.data_dir)
        import_bank_csv(
            "plug-tax-sc",
            chk_sc["id"],
            (
                b"Date,Description,Amount\n"
                b"2026-04-15,IRS USATAXPYMT 1040ES,-2500.00\n"
                b"2026-04-25,WA DEPT OF REVENUE EXCISE TAX,-1840.00\n"
            ),
            filename="apr_taxes.csv",
            data_dir=self.data_dir,
        )
        q_sc = get_review_queue("plug-tax-sc", data_dir=self.data_dir)
        by_desc_sc = {
            t["raw_description"]: t
            for g in q_sc["groups"]
            for t in g["transactions"]
        }
        self.assertEqual(by_desc_sc["IRS USATAXPYMT 1040ES"]["target_account_code"], "3300")
        self.assertEqual(by_desc_sc["WA DEPT OF REVENUE EXCISE TAX"]["target_account_code"], "6230")

    # -------------------------------------------------------------------------
    # 3D. upsert_vendor() Masked 3-to-4 Char TIN Suffix Flexibility & PII Guard
    # -------------------------------------------------------------------------

    def test_upsert_vendor_masked_tin_suffix_flexibility_and_full_tin_rejection(self) -> None:
        slug = "plug-vendors"
        create_workspace(slug, "Plug Vendor Roster LLC", tax_year=2026, data_dir=self.data_dir)

        valid_cases = [
            ("Vendor Masked 3", "34-XXXX812", "812"),
            ("Vendor Plain 3", "812", "812"),
            ("Vendor Plain 4", "4812", "4812"),
            ("Vendor Masked EIN 4", "XX-XXX4812", "4812"),
            ("Vendor Masked SSN 3", "***-**-812", "812"),
            ("Vendor Masked SSN 3-2-4", "537-XX-4190", "4190"),
            ("Vendor Alpha Suffix", "X812", "X812"),
            ("Vendor Empty TIN", "", ""),
        ]
        for vname, raw_tin, expected_suffix in valid_cases:
            with self.subTest(vendor=vname, raw_tin=raw_tin):
                v = upsert_vendor(
                    slug,
                    name=vname,
                    tax_classification="individual_sole_prop",
                    w9_status="received" if raw_tin else "missing",
                    tin_last4=raw_tin,
                    data_dir=self.data_dir,
                )
                self.assertEqual(v["tin_last4"], expected_suffix)

        stored = {v["name"]: v["tin_last4"] for v in list_vendors(slug, data_dir=self.data_dir)}
        self.assertEqual(stored["Vendor Masked 3"], "812")
        self.assertEqual(stored["Vendor Plain 3"], "812")
        self.assertEqual(stored["Vendor Plain 4"], "4812")

        # Full unmasked SSNs/EINs and invalid strings must STILL be rejected
        for bad_tin in (
            "12-3456789",
            "123-45-6789",
            "123456789",
            "12-X456789",
            "12345",
            "12",
            "XXXX",
            "NONE",
        ):
            with self.subTest(bad_tin=bad_tin):
                with self.assertRaises(ValueError):
                    upsert_vendor(
                        slug,
                        name=f"Bad TIN {bad_tin}",
                        tin_last4=bad_tin,
                        data_dir=self.data_dir,
                    )


if __name__ == "__main__":
    unittest.main()
