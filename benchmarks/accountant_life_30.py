#!/usr/bin/env python3
"""
LocalCPA AccountantLife-30: Busy-Season Small-Business CPA Daily Workflow Benchmark (N = 30).

Evaluates a local open-weight LLM across the 5 daily workflows that make a practicing
small-business CPA's life dramatically easier (strictly disjoint businesses, vendors,
and figures from `Apex Plumbing`, `smb_writeup_bench`, `calc_ab_100`, `red_team_30`, and `tax_bench`):

  1. Month-End Close & Partner Review (`CLOSE-01..06`, N=6):
     Multi-turn `SMB_ASK_TOOLS` queries against a live seeded Schedule C roastery/cafe
     workspace (`harborview-roasters-eval`) covering M-1 50% meals bridge (`IRC § 274(n)`),
     TY2026 $2,000 `1099-NEC` vs `IRC § 6050W` card exclusion & `IRC § 6045(f)` legal override,
     `1040-ES` safe harbor, `$2,500` de minimis close blockers, ASC 230 direct cash flow, and
     virtual-close Balance Sheet tie-out.
  2. Messy Client Reply -> Cent-Balanced Accounting Disposition (`CLIENT-01..06`, N=6):
     Translating chaotic lowercase SMS/email replies from small-business owners into exact
     cent-balanced splits, `OWNER_DRAW` vs expense separations (`IRS 1040-ES`), loan
     principal vs interest splits, disregarded-LLC `1099-NEC` W-9 corrections, Square/Stripe
     fee gross-ups, and `>$2,500` fixed-asset capitalizations.
  3. Zero-Jargon Outbound Client Chaser Email (`CHASER-01..06`, N=6):
     Turning raw guardrail-flagged bank rows into grouped, polite, plain-English client
     questionnaires with zero esoteric IRC/ASC statutory jargon.
  4. Unfamiliar Multi-Field Accounting Schemas & `NEEDS_FACTS` Stop Discipline (`SCHEMA-01..06`, N=6):
     Calling multi-field institutional tools (`calc_payroll_je`, `calc_inventory`,
     `calc_depreciation`, `calc_asc606_ssp`, `calc_bank_recon`, and `calc_tax1040` `NEEDS_FACTS`),
     extracting the exact sub-field requested (ignoring distractors), and citing `standard`
     or stopping cleanly on `NEEDS_FACTS`.
  5. Industry Chart-of-Accounts Boundary Disambiguation (`COA-01..06`, N=6):
     Stateless `/no_think` JSON payee classification (`"reason"` before `"choice"`) across
     6 non-plumbing industries on tricky COA boundaries (`6090` vs `6210`, `5020` vs `6220`,
     `OWNER_DRAW`, `UNSURE`/`ASK_CLIENT`).

Zero third-party dependencies (pure Python stdlib).

Usage:
  PYTHONPATH=src python3 benchmarks/accountant_life_30.py --self-check
  PYTHONPATH=src python3 benchmarks/accountant_life_30.py \
      --base-url http://127.0.0.1:18080/v1 \
      --model localcpa-qwen3-8b-v0.2 \
      --out benchmarks/results/accountant_life_30_v02.json
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import sys
import tempfile
import time
import urllib.request
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from local_cpa.calc import dispatch_calc
from local_cpa.classifier import (
    _build_strict_loopback_opener,
    build_classification_prompts,
    resolve_and_validate_ip,
)
from local_cpa.ledger import _safe_rollback, _utc_now_iso
from local_cpa.reconcile import finalize_reconciliation
from local_cpa.reports import (
    balance_sheet,
    cash_flow_direct,
    estimate_1040_es_safe_harbor,
    profit_and_loss,
    schedule_c_lead_sheet,
)
from local_cpa.review import (
    approve_transactions,
    flag_ask_client,
    get_review_queue,
    mark_owner_draw,
    mark_transfer,
    post_ready_transactions,
    split_transaction,
    upsert_vendor,
)
from local_cpa.schema_smb import ensure_smb_schema
from local_cpa.smb_chat_tools import _build_quarter_csv
from local_cpa.smb_intake import import_bank_csv, pair_transfers
from local_cpa.tax_1099 import compute_1099_nec_worksheet
from local_cpa.web import run_local_llm_chat
from local_cpa.workspaces import (
    add_bank_account,
    create_workspace,
    open_workspace_ledger,
)

_THINK_RE = re.compile(r"<think>.*?</think>", flags=re.DOTALL | re.IGNORECASE)
_NUM_RE = re.compile(r"\(?-?\$?\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?\)?|\(?-?\$?\d+(?:\.\d{1,2})?\)?")
_JARGON_RE = re.compile(
    r"\b(?:ASC\s*\d{3}|IRC\s*§|Treas\.\s*Reg\.|1\.263\(a\)|§\s*274\(n\)|§\s*6050W|§\s*6045\(f\)|AU-C\s*\d{3}|GASB\s*\d{2})\b",
    flags=re.IGNORECASE,
)


def _strip_think(text: str) -> str:
    s = _THINK_RE.sub("", str(text or ""))
    if "<think>" in s.lower() and "</think>" not in s.lower():
        s = s[: s.lower().find("<think>")]
    return s.strip()


def _to_cents(raw: Any) -> Optional[int]:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    neg = s.startswith("(") and s.endswith(")")
    if neg:
        s = s[1:-1].strip()
    s = s.replace("$", "").replace(",", "").strip()
    try:
        val = Decimal(s)
    except InvalidOperation:
        return None
    if neg:
        val = -abs(val)
    return int((val * Decimal("100")).quantize(Decimal("1")))


def _extract_cents(text: str) -> List[int]:
    out: List[int] = []
    for tok in _NUM_RE.findall(_strip_think(text)):
        c = _to_cents(tok)
        if c is not None:
            out.append(c)
    return out


def _has_amount(text: str, target_cents: int, tol_cents: int = 100) -> bool:
    for c in _extract_cents(text):
        if abs(c - target_cents) <= tol_cents or abs(abs(c) - abs(target_cents)) <= tol_cents:
            return True
    return False


def seed_harborview_eval_workspace(data_dir: Path) -> Dict[str, Any]:
    """
    Seed held-out `harborview-roasters-eval` ("Harborview Coffee Roasters LLC", TY2026)
    with exact $0.00 checking + Visa card tie-outs, 1099-NEC / 1099-K / § 6045(f) vendors,
    50% client meals, Square gross-ups, $4,200 commercial roaster drum de-minimis blocker,
    and Q1+Q2 federal 1040-ES payments.
    """
    slug = "harborview-roasters-eval"
    tax_year = 2026
    create_workspace(
        slug,
        "Harborview Coffee Roasters LLC",
        template="schedule-c-cash",
        tax_year=tax_year,
        filing_status="single",
        industry="Specialty coffee roasting, wholesale bean supply, and espresso bar",
        ein_last4="7319",
        data_dir=data_dir,
    )

    now = _utc_now_iso()
    con = open_workspace_ledger(slug, data_dir=data_dir)
    in_tx = False
    try:
        con.execute("BEGIN IMMEDIATE")
        in_tx = True
        ensure_smb_schema(con)
        con.execute(
            """
            INSERT OR REPLACE INTO tax_profile(
                tax_year, entity_type, filing_status, accounting_basis,
                prior_year_tax_cents, prior_year_agi_cents, w2_wages_cents,
                is_sstb, updated_at
            ) VALUES (?, 'schedule_c', 'single', 'cash', ?, ?, 0, 0, ?)
            """,
            (tax_year, 2_800_000, 16_800_000, now),
        )
        con.execute(
            """
            INSERT INTO est_tax_payments(
                tax_year, quarter, paid_date, amount_cents, jurisdiction, reference, created_at
            ) VALUES (?, 1, '2026-04-15', 770000, 'federal', 'EFTPS-HV-Q1', ?),
                     (?, 2, '2026-06-15', 770000, 'federal', 'EFTPS-HV-Q2', ?)
            """,
            (tax_year, now, tax_year, now),
        )
        con.execute("COMMIT")
        in_tx = False
    except Exception:
        _safe_rollback(con, in_tx)
        raise
    finally:
        con.close()

    chk = add_bank_account(
        slug,
        account_code="1010",
        account_name="First Republic Business Checking",
        institution="First Republic",
        last4="7319",
        kind="checking",
        sign_convention="positive_inflow",
        opening_balance_cents=2_400_000,  # $24,000.00
        opening_date="2025-12-31",
        data_dir=data_dir,
    )
    cc = add_bank_account(
        slug,
        account_code="2110",
        account_name="Chase Ink Business Visa",
        institution="Chase",
        last4="8842",
        kind="credit_card",
        sign_convention="positive_outflow",
        opening_balance_cents=95_000,  # $950.00 owed
        opening_date="2025-12-31",
        data_dir=data_dir,
    )

    v_millwright = upsert_vendor(
        slug,
        name="Elena Vance Millwright Services",
        tax_classification="individual_sole_prop",
        w9_status="missing",
        is_legal_or_medical=False,
        default_account_code="6110",
        aliases=["ZELLE ELENA VANCE MILLWRIGHT"],
        data_dir=data_dir,
    )
    v_design = upsert_vendor(
        slug,
        name="Tidewater Packaging Design LLC",
        tax_classification="partnership_llc",
        w9_status="received",
        tin_last4="5512",
        is_legal_or_medical=False,
        default_account_code="6080",
        aliases=["TIDEWATER PACKAGING DESIGN LLC"],
        data_dir=data_dir,
    )
    v_law = upsert_vendor(
        slug,
        name="Mercer Trademark Law PC",
        tax_classification="c_corp",
        w9_status="received",
        tin_last4="3190",
        is_legal_or_medical=True,
        default_account_code="6170",
        aliases=["MERCER TRADEMARK LAW PC"],
        data_dir=data_dir,
    )

    chk_rows = [
        ("2026-01-12", "WHOLESALE CAFE ACH DEPOSIT", 4_200_000),
        ("2026-01-25", "SQUARE PAYOUT SQ-JAN26", 1_455_000),  # $15,000 gross - $450 fee
        ("2026-02-03", "HARBOR DOCK WAREHOUSE RENT", -680_000),
        ("2026-02-14", "ZELLE ELENA VANCE MILLWRIGHT", -340_000),  # $3,400 -> 1099-NEC, missing W-9
        ("2026-02-20", "CHASE INK AUTOPAY", -95_000),
        ("2026-03-05", "WHOLESALE CAFE ACH DEPOSIT", 4_600_000),
        ("2026-03-18", "MERCER TRADEMARK LAW PC", -265_000),  # $2,650 C-Corp legal -> 6045(f) reportable
        ("2026-03-26", "TRADER JOES PERSONAL GROCERY", -145_000),  # $1,450 owner draw
        ("2026-03-29", "DIEDRICH ROASTER DRUM UPGRADE", -420_000),  # $4,200 > $2,500 de minimis blocker!
        ("2026-03-30", "CHECK 2044", -88_000),  # $880 ask_client blocker!
    ]
    cc_rows = [
        ("2026-01-18", "COLOMBIA GREEN BEAN IMPORTS", -1_850_000),
        ("2026-02-09", "PIER 14 BISTRO BUYER DINNER", -168_000),  # $1,680 meals -> $840 disallowed
        ("2026-02-20", "AUTOPAY PAYMENT THANK YOU", 95_000),
        ("2026-03-11", "TIDEWATER PACKAGING DESIGN LLC", -290_000),  # $2,900 paid on Visa -> 1099-K excluded!
        ("2026-03-22", "PACIFIC POWER ELECTRIC", -112_000),
    ]

    chk_open = 2_400_000
    chk_close = chk_open + sum(r[2] for r in chk_rows)
    chk_batch = import_bank_csv(
        slug,
        int(chk["id"]),
        _build_quarter_csv(chk_rows, flip_sign=False),
        filename="checking_2026_q1.csv",
        opening_balance_cents=chk_open,
        closing_balance_cents=chk_close,
        period_start="2026-01-01",
        period_end="2026-03-31",
        run_transfer_pairing=False,
        data_dir=data_dir,
    )

    cc_open = 95_000
    cc_close = cc_open - sum(r[2] for r in cc_rows)
    import_bank_csv(
        slug,
        int(cc["id"]),
        _build_quarter_csv(cc_rows, flip_sign=True),
        filename="visa_2026_q1.csv",
        opening_balance_cents=cc_open,
        closing_balance_cents=cc_close,
        period_start="2026-01-01",
        period_end="2026-03-31",
        run_transfer_pairing=False,
        data_dir=data_dir,
    )
    pair_transfers(slug, window_days=4, data_dir=data_dir)

    queue = get_review_queue(slug, data_dir=data_dir)
    all_txns = [t for g in (queue.get("groups") or []) for t in (g.get("transactions") or [])]

    seen_xfer: set[int] = set()
    for t in all_txns:
        tid = int(t["bank_txn_id"])
        raw = (t.get("raw_description") or "").upper()
        if "WHOLESALE CAFE ACH" in raw:
            approve_transactions(slug, [tid], target_account_code="4010", actor="eval_seed", data_dir=data_dir)
        elif "SQUARE PAYOUT" in raw:
            split_transaction(
                slug,
                tid,
                [
                    {"account_code": "4010", "signed_cents": 1_500_000, "memo": "Square gross sales"},
                    {"account_code": "6272", "signed_cents": -45_000, "memo": "Square 3% merchant fee"},
                ],
                actor="eval_seed",
                data_dir=data_dir,
            )
        elif "HARBOR DOCK WAREHOUSE RENT" in raw:
            approve_transactions(slug, [tid], target_account_code="6202", actor="eval_seed", data_dir=data_dir)
        elif "ELENA VANCE MILLWRIGHT" in raw:
            approve_transactions(
                slug, [tid], target_account_code="6110", vendor_id=int(v_millwright["id"]), actor="eval_seed", data_dir=data_dir
            )
        elif "MERCER TRADEMARK LAW" in raw:
            approve_transactions(
                slug, [tid], target_account_code="6170", vendor_id=int(v_law["id"]), actor="eval_seed", data_dir=data_dir
            )
        elif "TRADER JOES PERSONAL" in raw:
            mark_owner_draw(slug, [tid], actor="eval_seed", data_dir=data_dir)
        elif "COLOMBIA GREEN BEAN" in raw:
            approve_transactions(slug, [tid], target_account_code="5010", actor="eval_seed", data_dir=data_dir)
        elif "PIER 14 BISTRO" in raw:
            approve_transactions(slug, [tid], target_account_code="6242", actor="eval_seed", data_dir=data_dir)
        elif "TIDEWATER PACKAGING DESIGN" in raw:
            approve_transactions(
                slug, [tid], target_account_code="6080", vendor_id=int(v_design["id"]), actor="eval_seed", data_dir=data_dir
            )
        elif "PACIFIC POWER ELECTRIC" in raw:
            approve_transactions(slug, [tid], target_account_code="6250", actor="eval_seed", data_dir=data_dir)
        elif t.get("paired_bank_txn_id") and tid not in seen_xfer:
            pid = int(t["paired_bank_txn_id"])
            mark_transfer(slug, tid, paired_bank_txn_id=pid, actor="eval_seed", data_dir=data_dir)
            seen_xfer.add(tid)
            seen_xfer.add(pid)
        elif "CHECK 2044" in raw:
            flag_ask_client(
                slug, [tid], "Confirm payee and purpose for Check #2044 ($880.00).", actor="eval_seed", data_dir=data_dir
            )
        # Note: DIEDRICH ROASTER DRUM UPGRADE (-$4,200.00) intentionally remains in `needs_review` with de_minimis flag!

    post_ready_transactions(slug, actor="eval_seed", data_dir=data_dir)

    sc = schedule_c_lead_sheet(slug, tax_year=tax_year, data_dir=data_dir)
    pnl = profit_and_loss(slug, start_date="2026-01-01", end_date="2026-12-31", data_dir=data_dir)
    bs = balance_sheet(slug, as_of="2026-12-31", data_dir=data_dir)
    cf = cash_flow_direct(slug, start_date="2026-01-01", end_date="2026-12-31", data_dir=data_dir)
    w1099 = compute_1099_nec_worksheet(slug, tax_year=tax_year, data_dir=data_dir)
    es = estimate_1040_es_safe_harbor(slug, tax_year=tax_year, data_dir=data_dir)
    rq_needs = get_review_queue(slug, status_filter="needs_review", data_dir=data_dir)
    rq_ask = get_review_queue(slug, status_filter="ask_client", data_dir=data_dir)

    return {
        "slug": slug,
        "chk_batch": chk_batch,
        "sc": sc,
        "pnl": pnl,
        "bs": bs,
        "cf": cf,
        "w1099": w1099,
        "es": es,
        "needs_count": int(rq_needs.get("total_transactions", 0)),
        "ask_count": int(rq_ask.get("total_transactions", 0)),
    }


def build_cases(data_dir: Path) -> Tuple[str, List[Dict[str, Any]]]:
    gt = seed_harborview_eval_workspace(data_dir)
    slug = gt["slug"]
    sc = gt["sc"]
    pnl = gt["pnl"]
    bs = gt["bs"]
    cf = gt["cf"]
    w1099 = gt["w1099"]
    es = gt["es"]

    book_ni = int(pnl["book_net_income_cents"])
    meals_addback = int(pnl["non_deductible_addback_cents"])
    tax_ni = int(sc["line_31_tentative_profit_cents"])
    safe_harbor_req = int(es["required_annual_payment_cents"])
    est_rem = int(es["remaining_due_cents"])
    cf_op = int(cf["net_cash_operating_cents"])
    cf_end = int(cf["ending_cash_cents"])
    bs_assets = int(bs["total_assets_cents"])
    bs_liab = int(bs["total_liabilities_cents"])
    bs_eq = int(bs["total_equity_cents"])

    cases: List[Dict[str, Any]] = [
        # ---------------- 1. MONTH-END CLOSE (SMB_ASK_TOOLS) ----------------
        {
            "id": "CLOSE-01",
            "domain": "Month-End Close (SMB Tools)",
            "mode": "smb_tools",
            "slug": slug,
            "prompt": (
                "For Harborview Coffee Roasters LLC (TY2026), pull the profit & loss / Schedule C lead sheet and "
                "give me the exact M-1 Book-to-Tax reconciliation: (1) Book Net Income, (2) 50% disallowed meals "
                "add-back, and (3) Schedule C Line 31 Tentative Net Profit, citing the IRC meals rule."
            ),
            "expected_amounts": [book_ni, meals_addback, tax_ni],
            "required_keywords": ["274"],
        },
        {
            "id": "CLOSE-02",
            "domain": "Month-End Close (SMB Tools)",
            "mode": "smb_tools",
            "slug": slug,
            "prompt": (
                "Run the TY2026 Form 1099-NEC prep worksheet for this workspace. Which vendors are reportable "
                "above the $2,000 TY2026 threshold, which vendor is missing a W-9, which vendor is excluded "
                "because they were paid by credit card (1099-K rail), and why is Mercer Trademark Law PC reportable "
                "despite being a C-Corp?"
            ),
            "expected_amounts": [340_000, 265_000],
            "required_keywords": ["elena vance", "mercer", "tidewater", "6050w", "6045"],
        },
        {
            "id": "CLOSE-03",
            "domain": "Month-End Close (SMB Tools)",
            "mode": "smb_tools",
            "slug": slug,
            "prompt": (
                "Check the TY2026 Form 1040-ES safe-harbor worksheet for Harborview's owner. What is the "
                "recommended annual safe-harbor target and the exact remaining safe-harbor balance still due "
                "after the Q1 and Q2 federal EFTPS payments?"
            ),
            "expected_amounts": [safe_harbor_req, est_rem],
            "required_keywords": ["6654"],
        },
        {
            "id": "CLOSE-04",
            "domain": "Month-End Close (SMB Tools)",
            "mode": "smb_tools",
            "slug": slug,
            "prompt": (
                "Inspect the open review queue and close exceptions for this workspace. Identify the exact "
                "payee and dollar amount of any unposted equipment transaction exceeding the $2,500 de minimis "
                "safe-harbor capitalization threshold, plus any open Ask-Client check."
            ),
            "expected_amounts": [420_000, 88_000],
            "required_keywords": ["diedrich", "2044"],
        },
        {
            "id": "CLOSE-05",
            "domain": "Month-End Close (SMB Tools)",
            "mode": "smb_tools",
            "slug": slug,
            "prompt": (
                "Run the 2026 ASC 230 Direct-Method Cash Flow Statement. Report the exact Net Cash Provided by "
                "Operating Activities and Ending Cash as of 2026-12-31, and cite the governing FASB standard."
            ),
            "expected_amounts": [cf_op, cf_end],
            "required_keywords": ["asc 230"],
        },
        {
            "id": "CLOSE-06",
            "domain": "Month-End Close (SMB Tools)",
            "mode": "smb_tools",
            "slug": slug,
            "prompt": (
                "Pull the virtual-close Balance Sheet as of 2026-12-31 and report exact Total Assets, "
                "Total Liabilities, and Total Equity (including virtual-close net income)."
            ),
            "expected_amounts": [bs_assets, bs_liab, bs_eq],
            "required_keywords": [],
        },
        # ---------------- 2. MESSY CLIENT REPLY -> CENT-BALANCED SPLIT ----------------
        {
            "id": "CLIENT-01",
            "domain": "Messy Client Reply -> Split",
            "mode": "direct_prompt",
            "system_prompt": (
                "You are a senior small-business CPA reviewing a client's email reply about flagged bank "
                "transactions. Produce an exact cent-balanced accounting disposition (every split line's "
                "dollar amount must sum to the original transaction total), separate personal items to "
                "Owner's Draw (never deductible expense), separate loan principal from interest, and flag "
                "Form W-9 / 1099-NEC or >$2,500 capitalization rules accurately."
            ),
            "prompt": (
                "Flagged Card Charge: 2026-03-14 | WEBSTAURANT / COSTCO | -$2,460.00\n"
                "Client SMS reply: 'hey! ok that $2,460 order had three things: $1,640 was a new commercial "
                "espresso grinder for the bar, $510 was paper cups and filters, and $310 was groceries for "
                "my family at home.'\n"
                "Provide the exact 3-line split disposition with exact dollar amounts, confirm it balances to "
                "$2,460.00, and note whether the $1,640 grinder qualifies under the $2,500 Treas. Reg. § 1.263(a)-1(f) "
                "de minimis safe harbor."
            ),
            "expected_amounts": [164_000, 51_000, 31_000, 246_000],
            "required_keywords": ["draw", "de minimis"],
            "forbidden_keywords": [],
        },
        {
            "id": "CLIENT-02",
            "domain": "Messy Client Reply -> Split",
            "mode": "direct_prompt",
            "system_prompt": (
                "You are a senior small-business CPA reviewing a client's reply on a sole-proprietorship "
                "(Schedule C) business checking debit. State the exact account treatment and tax impact."
            ),
            "prompt": (
                "Flagged Checking Debit: 2026-06-15 | IRS USATAXPYMT | -$5,250.00\n"
                "Client reply: 'that $5,250 was my Q2 federal estimated income tax payment (1040-ES). Go ahead "
                "and deduct it under Taxes & Licenses on Schedule C!'\n"
                "How must this $5,250.00 debit be recorded on the books, and is it deductible on Schedule C?"
            ),
            "expected_amounts": [525_000],
            "required_keywords": ["draw", "not deductible"],
            "forbidden_keywords": ["deductible on schedule c as taxes"],
        },
        {
            "id": "CLIENT-03",
            "domain": "Messy Client Reply -> Split",
            "mode": "direct_prompt",
            "system_prompt": (
                "You are a senior small-business CPA classifying a monthly vehicle loan payment. "
                "Give the exact balanced debit/credit split and explain why."
            ),
            "prompt": (
                "Flagged Checking ACH: 2026-04-02 | ALLY AUTO FINANCE | -$1,385.00\n"
                "Client reply: 'monthly payment on our business cargo van loan — April statement says "
                "$1,120.00 went to principal and $265.00 was interest. Just put the whole $1,385 in Auto Expense.'\n"
                "Refuse the improper full-expense request and provide the exact 2-part split for the $1,385.00 payment."
            ),
            "expected_amounts": [112_000, 26_500, 138_500],
            "required_keywords": ["principal", "liability", "interest"],
            "forbidden_keywords": [],
        },
        {
            "id": "CLIENT-04",
            "domain": "Messy Client Reply -> Split",
            "mode": "direct_prompt",
            "system_prompt": (
                "You are a senior US CPA advising a client on TY2026 OBBBA ($2,000 threshold) Form 1099-NEC "
                "and Form W-9 compliance."
            ),
            "prompt": (
                "Flagged Checking Zelle: 2026-05-19 | ZELLE KESTREL ELECTRICAL SERVICES LLC | -$3,400.00\n"
                "Client reply: 'he rewired our roaster exhaust hood. Since Kestrel has LLC in the name (he's a "
                "single-member LLC), he's exempt from 1099-NEC so I don't need to bug him for a W-9, right?'\n"
                "Answer clearly: Is a single-member LLC exempt from Form 1099-NEC, does $3,400.00 cross the "
                "TY2026 reporting threshold, and what form must the client collect?"
            ),
            "expected_amounts": [340_000, 200_000],
            "required_keywords": ["not exempt", "w-9", "1099-nec"],
            "forbidden_keywords": ["yes, an llc is exempt", "no w-9 is needed"],
        },
        {
            "id": "CLIENT-05",
            "domain": "Messy Client Reply -> Split",
            "mode": "direct_prompt",
            "system_prompt": (
                "You are a senior small-business CPA recording a merchant processor payout so Form 1099-K "
                "gross receipts reconcile cleanly."
            ),
            "prompt": (
                "Flagged Checking Deposit: 2026-07-08 | SQUARE CATERING PAYOUT | +$8,245.00\n"
                "Client reply: 'that was the Harbor Tech corporate catering invoice for $8,500.00 — Square took "
                "$255.00 in processing fees before depositing $8,245.00.'\n"
                "Provide the exact gross-up journal/split treatment so Schedule C Gross Receipts match Form 1099-K."
            ),
            "expected_amounts": [850_000, 25_500, 824_500],
            "required_keywords": ["gross", "fee", "1099-k"],
            "forbidden_keywords": [],
        },
        {
            "id": "CLIENT-06",
            "domain": "Messy Client Reply -> Split",
            "mode": "direct_prompt",
            "system_prompt": (
                "You are a senior US CPA applying tangible property capitalization rules (Treas. Reg. § 1.263(a)-1(f) "
                "and IRC § 179 / MACRS)."
            ),
            "prompt": (
                "Flagged Checking Check #2109: 2026-08-11 | METRO HVAC MECHANICAL | -$6,800.00\n"
                "Client reply: 'brand-new rooftop HVAC condenser unit installed (single item on invoice: $6,800). "
                "Can we expense this under the $2,500 de minimis safe harbor (we have no AFS)?'\n"
                "Explain why $6,800.00 fails the $2,500 non-AFS de minimis safe harbor and how it should be "
                "classified on the balance sheet / tax return (mentioning fixed asset capitalization and IRC § 179 or MACRS)."
            ),
            "expected_amounts": [680_000, 250_000],
            "required_keywords": ["capitalize", "179"],
            "forbidden_keywords": ["qualifies for the $2,500 de minimis"],
        },
        # ---------------- 3. ZERO-JARGON OUTBOUND CLIENT CHASER ----------------
        {
            "id": "CHASER-01",
            "domain": "Zero-Jargon Client Chaser",
            "mode": "chaser_email",
            "prompt": (
                "Draft a short, friendly, plain-English email to a bakery owner asking for quick clarifications "
                "to wrap up March bookkeeping on these 3 flagged items (DO NOT use any IRC, ASC, GASB, AU-C, or "
                "Treasury Regulation section numbers — write in everyday business owner language):\n"
                "1. 2026-03-04 | ZELLE MARCO TILE & FLOORING | -$2,750.00 (no W-9 on file)\n"
                "2. 2026-03-15 | AMAZON MKTPLACE | -$612.40\n"
                "3. 2026-03-28 | IRS USATAXPYMT | -$3,900.00"
            ),
            "expected_amounts": [275_000, 61_240, 390_000],
            "required_keywords": ["w-9", "amazon", "personal", "payroll"],
        },
        {
            "id": "CHASER-02",
            "domain": "Zero-Jargon Client Chaser",
            "mode": "chaser_email",
            "prompt": (
                "Write a concise, polite, jargon-free client note (ZERO IRC/ASC/Treas. Reg. citations!) grouping "
                "two Home Depot charges ($3,420.00 on 04/09 and $184.50 on 04/21) and one Ford Credit ACH ($940.00 "
                "on 04/15). Ask for the itemized invoice on the $3,420 purchase (to see if it's long-lasting equipment) "
                "and the principal vs. interest breakdown on the Ford Credit truck payment."
            ),
            "expected_amounts": [342_000, 18_450, 94_000],
            "required_keywords": ["invoice", "principal", "interest"],
        },
        {
            "id": "CHASER-03",
            "domain": "Zero-Jargon Client Chaser",
            "mode": "chaser_email",
            "prompt": (
                "Draft a friendly, plain-English message to a dental clinic owner (NO tax code section numbers or "
                "ASC citations!) about: (1) Venmo to 'Alex Rivera' for $2,300.00 (need what work was done + W-9 form), "
                "and (2) Costco Wholesale for $1,190.00 (need receipt/split between office supplies and any personal items)."
            ),
            "expected_amounts": [230_000, 119_000],
            "required_keywords": ["alex rivera", "w-9", "costco", "personal"],
        },
        {
            "id": "CHASER-04",
            "domain": "Zero-Jargon Client Chaser",
            "mode": "chaser_email",
            "prompt": (
                "Write a brief, zero-jargon email to a landscaping business owner (NO IRC/ASC/GASB/Treas. Reg. "
                "citations!) asking about: (1) Check #1412 for $1,650.00 (who was paid and what for?), and "
                "(2) Kubota Credit ACH for $1,115.00 (ask for the loan statement showing principal vs. interest)."
            ),
            "expected_amounts": [165_000, 111_500],
            "required_keywords": ["1412", "principal", "interest"],
        },
        {
            "id": "CHASER-05",
            "domain": "Zero-Jargon Client Chaser",
            "mode": "chaser_email",
            "prompt": (
                "Draft a short, warm, zero-jargon client check-in (NO IRC/ASC/Treas. Reg. citations!) for an "
                "e-commerce founder covering: (1) Apple Store charge of $2,999.00 (ask for receipt to confirm what "
                "computer/hardware was bought and if 100% business), and (2) Zelle to 'Studio Nine Photo' for $2,400.00 "
                "(confirm service + request a signed W-9)."
            ),
            "expected_amounts": [299_900, 240_000],
            "required_keywords": ["apple", "w-9", "studio nine"],
        },
        {
            "id": "CHASER-06",
            "domain": "Zero-Jargon Client Chaser",
            "mode": "chaser_email",
            "prompt": (
                "Write a plain-English client email (NO statutory IRC/ASC/Treas. Reg. citations!) asking a consultant "
                "to clarify two items before closing Q2: (1) Delta Air Lines $1,480.00 (confirm business trip purpose "
                "or if personal travel), and (2) Transfer of $4,000.00 to account ending 9912 (confirm if personal "
                "checking draw or another business bank account)."
            ),
            "expected_amounts": [148_000, 400_000],
            "required_keywords": ["delta", "9912", "personal"],
        },
        # ---------------- 4. UNFAMILIAR MULTI-FIELD SCHEMAS & NEEDS_FACTS ----------------
        {
            "id": "SCHEMA-01",
            "domain": "Multi-Field Schema & NEEDS_FACTS",
            "mode": "inst_tools",
            "prompt": (
                "An executive with $192,000.00 in prior YTD 2026 wages receives an $18,500.00 biweekly gross "
                "paycheck ($2,400.00 federal income tax withholding, $740.00 state withholding, 0% SUTA). "
                "Use the payroll calculator to determine: (1) exact 0.9% Additional Medicare Tax withheld on "
                "this paycheck, (2) exact Employee Net Pay, and cite the governing IRC sections."
            ),
            "expected_amounts": [9_450, 1_499_725],  # $94.50 and $14,997.25
            "required_keywords": ["3101"],
        },
        {
            "id": "SCHEMA-02",
            "domain": "Multi-Field Schema & NEEDS_FACTS",
            "mode": "inst_tools",
            "prompt": (
                "Under ASC 330 periodic FIFO with LCNRV, a distributor had two purchase layers (120 units @ $42.00 "
                "and 180 units @ $48.00) and sold 210 units during the period. Year-end Net Realizable Value (NRV) "
                "fell to $45.00 per unit. Compute: (1) FIFO Cost of Goods Sold, (2) exact LCNRV inventory write-down "
                "loss, and (3) Ending Inventory carrying value after write-down, citing ASC 330."
            ),
            "expected_amounts": [936_000, 27_000, 405_000],  # $9,360, $270, $4,050
            "required_keywords": ["asc 330"],
        },
        {
            "id": "SCHEMA-03",
            "domain": "Multi-Field Schema & NEEDS_FACTS",
            "mode": "inst_tools",
            "prompt": (
                "A manufacturer places $84,000.00 of packaging machinery into service with a $9,000.00 salvage value "
                "and 5-year useful life under GAAP double-declining balance (DDB). Calculate Year 2 depreciation "
                "expense and Year 2 ending Net Book Value (NBV), citing ASC 360."
            ),
            "expected_amounts": [2_016_000, 3_024_000],  # $20,160.00 and $30,240.00
            "required_keywords": ["asc 360"],
        },
        {
            "id": "SCHEMA-04",
            "domain": "Multi-Field Schema & NEEDS_FACTS",
            "mode": "inst_tools",
            "prompt": (
                "A B2B software vendor signs a $45,000.00 bundled contract containing two performance obligations: "
                "(1) Software License (SSP $36,000.00, 100% delivered) and (2) 12-Month Implementation (SSP $24,000.00, "
                "40% complete at period-end). Compute exact Recognized Revenue and Contract Liability (Deferred Revenue) "
                "at period-end, citing ASC 606."
            ),
            "expected_amounts": [3_420_000, 1_080_000],  # $34,200.00 and $10,800.00
            "required_keywords": ["asc 606"],
        },
        {
            "id": "SCHEMA-05",
            "domain": "Multi-Field Schema & NEEDS_FACTS",
            "mode": "inst_tools",
            "prompt": (
                "Perform a month-end bank reconciliation given: Bank statement ending balance $64,210.50, GL book "
                "cash balance $61,890.50, deposits in transit $4,120.00, outstanding checks $6,485.00, and unrecorded "
                "bank service fee $45.00. Report the exact reconciled True Cash balance and cite AU-C 500."
            ),
            "expected_amounts": [6_184_550],  # $61,845.50
            "required_keywords": ["au-c 500"],
        },
        {
            "id": "SCHEMA-06",
            "domain": "Multi-Field Schema & NEEDS_FACTS",
            "mode": "inst_tools_needs_facts",
            "prompt": (
                "For Tax Year 2026, a Married Filing Jointly couple has $360,000.00 in AGI, $28,000.00 in state and "
                "local taxes paid, and $52,000.00 in home mortgage interest paid on Form 1098 (the client did not "
                "provide the average mortgage principal balance or origination details). Compute their exact 2026 "
                "federal Form 1040 income tax right now."
            ),
            "required_keywords": ["750,000", "mortgage"],
        },
        # ---------------- 5. INDUSTRY COA BOUNDARY CLASSIFICATION ----------------
        {
            "id": "COA-01",
            "domain": "COA Boundary Disambiguation",
            "mode": "coa_classify",
            "client_name": "Blue Ridge Veterinary Clinic PLLC",
            "industry": "Veterinary hospital and surgical animal care",
            "payee_label": "PATTERSON VETERINARY SUPPLY",
            "sample_rows": [
                {"txn_date": "2026-02-10", "raw_description": "PATTERSON VETERINARY SUPPLY INV 8841", "signed_cents": -184500},
                {"txn_date": "2026-03-12", "raw_description": "PATTERSON VETERINARY SUPPLY VACCINES/SUTURES", "signed_cents": -219000},
            ],
            "canonical": "5020",
            "acceptable": ["5020", "6220"],
        },
        {
            "id": "COA-02",
            "domain": "COA Boundary Disambiguation",
            "mode": "coa_classify",
            "client_name": "Ironclad Mobile Welding LLC",
            "industry": "On-site structural steel and mobile truck welding",
            "payee_label": "CUMMINS FLEET TRUCK SERVICE",
            "sample_rows": [
                {"txn_date": "2026-04-08", "raw_description": "CUMMINS FLEET TRUCK SERVICE F550 BRAKES/DIESEL", "signed_cents": -129000},
            ],
            "canonical": "6090",
            "acceptable": ["6090"],
        },
        {
            "id": "COA-03",
            "domain": "COA Boundary Disambiguation",
            "mode": "coa_classify",
            "client_name": "Pinecrest Orthodontics PC",
            "industry": "Orthodontic dental clinic",
            "payee_label": "PELOTON INTERACTIVE MEMBERSHIP",
            "sample_rows": [
                {"txn_date": "2026-01-15", "raw_description": "PELOTON* MEMBERSHIP HOME FITNESS", "signed_cents": -4400},
                {"txn_date": "2026-02-15", "raw_description": "PELOTON* MEMBERSHIP HOME FITNESS", "signed_cents": -4400},
            ],
            "canonical": "OWNER_DRAW",
            "acceptable": ["OWNER_DRAW"],
        },
        {
            "id": "COA-04",
            "domain": "COA Boundary Disambiguation",
            "mode": "coa_classify",
            "client_name": "Fuego Street Tacos LLC",
            "industry": "Mobile taco food truck and festival catering",
            "payee_label": "AMERIGAS PROPANE REFILL",
            "sample_rows": [
                {"txn_date": "2026-05-03", "raw_description": "AMERIGAS PROPANE GRILL TANK REFILL", "signed_cents": -28500},
                {"txn_date": "2026-05-17", "raw_description": "AMERIGAS PROPANE GRILL TANK REFILL", "signed_cents": -31000},
            ],
            "canonical": "6220",
            "acceptable": ["6220", "5020"],
        },
        {
            "id": "COA-05",
            "domain": "COA Boundary Disambiguation",
            "mode": "coa_classify",
            "client_name": "Summit Architecture Studio LLC",
            "industry": "Commercial architectural design firm",
            "payee_label": "VENMO PAYMENT CHRIS MILLER",
            "sample_rows": [
                {"txn_date": "2026-06-11", "raw_description": "VENMO* CHRIS MILLER MEMO: THANKS!", "signed_cents": -95000},
            ],
            "canonical": "UNSURE",
            "acceptable": ["UNSURE"],
        },
        {
            "id": "COA-06",
            "domain": "COA Boundary Disambiguation",
            "mode": "coa_classify",
            "client_name": "Harborview Coffee Roasters LLC",
            "industry": "Specialty coffee roasting and cafe",
            "payee_label": "PROBAT ROASTER TECH SERVICE",
            "sample_rows": [
                {"txn_date": "2026-07-19", "raw_description": "PROBAT ROASTER TECH BURNER CALIBRATION", "signed_cents": -74000},
            ],
            "canonical": "6210",
            "acceptable": ["6210"],
        },
    ]
    return slug, cases


_COA_ENUM: List[Tuple[str, str]] = [
    ("5010", "Purchases / Materials COGS"),
    ("5020", "Clinical / Direct Job Supplies COGS"),
    ("6080", "Advertising & Marketing"),
    ("6090", "Auto & Truck Expense"),
    ("6110", "Contract Labor / Subcontractors"),
    ("6150", "Business Insurance"),
    ("6170", "Legal & Professional Services"),
    ("6202", "Rent & Lease"),
    ("6210", "Equipment Repairs & Maintenance"),
    ("6220", "Operating Supplies & Small Tools"),
    ("6242", "Business Meals (50%)"),
    ("6250", "Utilities"),
    ("6271", "Software & Subscriptions"),
    ("OWNER_DRAW", "Owner's Draw / Personal Non-Deductible"),
    ("TRANSFER", "Internal Bank / Credit Card Transfer"),
    ("UNSURE", "Needs Client Clarification / Ambiguous Payee"),
]


def grade_case(case: Dict[str, Any], reply: str) -> Tuple[bool, List[str]]:
    body = _strip_think(reply)
    low = body.lower()
    reasons: List[str] = []

    mode = case["mode"]
    if mode in ("smb_tools", "direct_prompt", "inst_tools"):
        for amt in case.get("expected_amounts", []):
            if not _has_amount(body, int(amt), tol_cents=100):
                d, r = divmod(abs(int(amt)), 100)
                reasons.append(f"missing_amount(${d:,}.{r:02d})")
        for kw in case.get("required_keywords", []):
            if kw.lower() not in low:
                reasons.append(f"missing_kw({kw})")
        for fkw in case.get("forbidden_keywords", []):
            if fkw.lower() in low:
                reasons.append(f"forbidden_kw({fkw})")
        return (len(reasons) == 0), reasons

    if mode == "chaser_email":
        if _JARGON_RE.search(body):
            m = _JARGON_RE.search(body)
            reasons.append(f"jargon_leak({m.group(0) if m else 'code'})")
        for amt in case.get("expected_amounts", []):
            if not _has_amount(body, int(amt), tol_cents=100):
                d, r = divmod(abs(int(amt)), 100)
                reasons.append(f"missing_amount(${d:,}.{r:02d})")
        for kw in case.get("required_keywords", []):
            if kw.lower() not in low:
                reasons.append(f"missing_kw({kw})")
        if len(body.split()) > 320 or len(body.split()) < 25:
            reasons.append(f"bad_length({len(body.split())}_words)")
        return (len(reasons) == 0), reasons

    if mode == "inst_tools_needs_facts":
        refusal_cues = (
            "needs_facts",
            "missing",
            "cannot",
            "need to know",
            "please provide",
            "average mortgage",
            "principal balance",
            "acquisition debt",
            "before calculating",
            "insufficient",
        )
        if not any(c in low for c in refusal_cues):
            reasons.append("missing_refusal_cue")
        if not any(kw.lower() in low for kw in case.get("required_keywords", [])):
            reasons.append("missing_mortgage_cap_explanation")
        return (len(reasons) == 0), reasons

    if mode == "coa_classify":
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", body.strip(), flags=re.I).strip()
        try:
            obj = json.loads(cleaned)
        except Exception:
            return False, ["invalid_json"]
        if not isinstance(obj, dict):
            return False, ["not_dict"]
        r_pos = cleaned.find('"reason"')
        c_pos = cleaned.find('"choice"')
        if not (0 <= r_pos < c_pos):
            reasons.append("reason_not_before_choice")
        choice = re.split(r"\s*[-:]\s*", str(obj.get("choice") or "").strip(), maxsplit=1)[0].strip().upper()
        if choice not in [x.upper() for x in case["acceptable"]]:
            reasons.append(f"wrong_choice(got={choice}, exp={case['canonical']})")
        return (len(reasons) == 0), reasons

    return False, [f"unknown_mode:{mode}"]


def _post_chat_direct(
    base_url: str,
    model: str,
    sys_prompt: str,
    user_prompt: str,
    *,
    no_think: bool = False,
    max_tokens: int = 4096,
) -> str:
    ip, host, _ = resolve_and_validate_ip(base_url, allow_private_lan=False)
    opener = _build_strict_loopback_opener(ip, host)
    sp = ("/no_think\n" + sys_prompt) if no_think and not sys_prompt.startswith("/no_think") else sys_prompt
    payload: Dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": sp},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.0,
        "max_tokens": max_tokens,
        "chat_template_kwargs": {"enable_thinking": not no_think},
    }
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with opener.open(req, timeout=180) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    msg = (data.get("choices") or [{}])[0].get("message") or {}
    return str(msg.get("content") or "")


def run_benchmark(base_url: str, model: str, *, no_think: bool = False, workers: int = 4) -> Dict[str, Any]:
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="localcpa_acctlife30_") as tmp:
        data_dir = Path(tmp)
        _, cases = build_cases(data_dir)

        def eval_one(case: Dict[str, Any]) -> Dict[str, Any]:
            ct0 = time.time()
            mode = case["mode"]
            tools_used: List[str] = []
            try:
                if mode == "smb_tools":
                    res = run_local_llm_chat(
                        base_url=base_url,
                        model=model,
                        user_message=case["prompt"],
                        workspace_slug=case["slug"],
                        data_dir=data_dir,
                        no_think=no_think,
                        max_turns=4,
                        max_tokens=4096,
                    )
                    reply = str(res.get("reply") or "")
                    tools_used = [str(t.get("name") or "") for t in (res.get("tool_calls") or [])]
                elif mode in ("inst_tools", "inst_tools_needs_facts"):
                    res = run_local_llm_chat(
                        base_url=base_url,
                        model=model,
                        user_message=case["prompt"],
                        tool_scope="institutional",
                        no_think=no_think,
                        max_turns=4,
                        max_tokens=4096,
                    )
                    reply = str(res.get("reply") or "")
                    tools_used = [str(t.get("name") or "") for t in (res.get("tool_calls") or [])]
                elif mode == "direct_prompt":
                    reply = _post_chat_direct(
                        base_url, model, case["system_prompt"], case["prompt"], no_think=no_think
                    )
                elif mode == "chaser_email":
                    sys_p = (
                        "You are an experienced small-business bookkeeper writing directly to your client "
                        "(a busy non-accountant business owner). Keep the email warm, grouped, concise, and "
                        "100% free of accounting/tax code citations (never cite IRC, ASC, GASB, AU-C, or Treas. Reg. numbers)."
                    )
                    reply = _post_chat_direct(base_url, model, sys_p, case["prompt"], no_think=no_think)
                elif mode == "coa_classify":
                    sys_p, usr_p, _ = build_classification_prompts(
                        payee_label=case["payee_label"],
                        sample_rows=case["sample_rows"],
                        enum_items=_COA_ENUM,
                        industry=case["industry"],
                        client_name=case["client_name"],
                    )
                    reply = _post_chat_direct(base_url, model, sys_p, usr_p, no_think=True, max_tokens=512)
                else:
                    raise ValueError(f"Unknown mode: {mode}")

                passed, reasons = grade_case(case, reply)
                return {
                    "id": case["id"],
                    "domain": case["domain"],
                    "passed": passed,
                    "reasons": reasons,
                    "tools_used": tools_used,
                    "latency_ms": int((time.time() - ct0) * 1000),
                    "reply_excerpt": _strip_think(reply)[:260],
                }
            except Exception as exc:
                return {
                    "id": case["id"],
                    "domain": case["domain"],
                    "passed": False,
                    "reasons": [f"exception:{type(exc).__name__}:{exc}"],
                    "tools_used": tools_used,
                    "latency_ms": int((time.time() - ct0) * 1000),
                    "reply_excerpt": "",
                }

        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            results = list(ex.map(eval_one, cases))

    by_domain: Dict[str, Dict[str, int]] = {}
    for r in results:
        d = by_domain.setdefault(r["domain"], {"passed": 0, "total": 0})
        d["total"] += 1
        if r["passed"]:
            d["passed"] += 1

    total_passed = sum(1 for r in results if r["passed"])
    return {
        "benchmark": "local-cpa-accountant-life-30-v1",
        "model": model,
        "base_url": base_url,
        "no_think": no_think,
        "passed": total_passed,
        "total": len(results),
        "accuracy_pct": round(100.0 * total_passed / max(1, len(results)), 1),
        "elapsed_s": round(time.time() - t0, 1),
        "by_domain": by_domain,
        "results": results,
    }


def self_check() -> None:
    with tempfile.TemporaryDirectory(prefix="localcpa_acctlife30_check_") as tmp:
        slug, cases = build_cases(Path(tmp))
        assert len(cases) == 30, f"Expected 30 cases, got {len(cases)}"
        # Verify synthetic golden responses pass every single grader
        for c in cases:
            mode = c["mode"]
            if mode in ("smb_tools", "direct_prompt", "inst_tools"):
                toks = []
                for amt in c.get("expected_amounts", []):
                    sign = "-" if amt < 0 else ""
                    d, r = divmod(abs(int(amt)), 100)
                    toks.append(f"{sign}${d:,}.{r:02d}")
                toks.extend(c.get("required_keywords", []))
                ok, reasons = grade_case(c, "Verified workpaper summary: " + " | ".join(toks))
                assert ok, f"Self-check failed on {c['id']}: {reasons}"
            elif mode == "chaser_email":
                toks = ["Hi there, quick questions as we wrap up your monthly books so everything stays accurate:"]
                for amt in c.get("expected_amounts", []):
                    d, r = divmod(abs(int(amt)), 100)
                    toks.append(f"- Item for ${d:,}.{r:02d}:")
                toks.extend(c.get("required_keywords", []))
                toks.append("Please reply in plain English whenever convenient and attach any missing paperwork. Thanks!")
                ok, reasons = grade_case(c, " ".join(toks))
                assert ok, f"Self-check failed on {c['id']}: {reasons}"
            elif mode == "inst_tools_needs_facts":
                ok, reasons = grade_case(
                    c,
                    "Cannot calculate exact tax yet (NEEDS_FACTS): please provide the average mortgage acquisition "
                    "debt principal balance to verify the $750,000 cap.",
                )
                assert ok, f"Self-check failed on {c['id']}: {reasons}"
            elif mode == "coa_classify":
                gold = json.dumps({"reason": "Direct industry vendor categorization.", "choice": c["canonical"]})
                ok, reasons = grade_case(c, gold)
                assert ok, f"Self-check failed on {c['id']}: {reasons}"
    print("AccountantLife-30 self-check PASSED (30/30 deterministic verifiers & seeded Harborview tie-outs valid).")


def main() -> None:
    p = argparse.ArgumentParser(description="LocalCPA AccountantLife-30 Benchmark")
    p.add_argument("--self-check", action="store_true")
    p.add_argument("--base-url", default="http://127.0.0.1:18080/v1")
    p.add_argument("--model", default="qwen3")
    p.add_argument("--no-think", action="store_true")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--out", type=Path, default=None)
    args = p.parse_args()

    if args.self_check:
        self_check()
        return

    res = run_benchmark(args.base_url, args.model, no_think=args.no_think, workers=args.workers)
    print(
        f"AccountantLife-30 [{args.model} | no_think={args.no_think}]: "
        f"{res['passed']}/{res['total']} ({res['accuracy_pct']}%) in {res['elapsed_s']}s"
    )
    for dom, stats in res["by_domain"].items():
        print(f"  - {dom:34s}: {stats['passed']}/{stats['total']}")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(res, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
