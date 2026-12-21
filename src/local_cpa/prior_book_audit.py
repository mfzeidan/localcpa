"""
Deterministic Prior-Bookkeeper Forensic Audit & Amendment-Materiality Engine (`prior_book_audit.py`).

Compares a prior bookkeeper's exported Trial Balance / Account Summary CSV, structured account
balances, and/or General Ledger CSV against a `$0.00`-tied-out LocalCPA SMB workspace rebuild.

Non-negotiable invariants:
- Pure Python stdlib only (zero third-party dependencies).
- Exact integer-cent (`int`) and `Decimal` (`ROUND_HALF_UP`) math — zero floating-point money math.
- Strictly read-only workspace access (`open_workspace_ledger_ro`).
- Never silently coerces malformed currency strings to `$0.00` or drops unmatched prior accounts.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .intake import _find_col, _parse_money_cell, audit_gl_anomalies
from .ledger import _csv_safe_cell, from_cents, validate_iso_date, verify_chain
from .packet import get_close_readiness
from .primitives import fmt_money, strict_int
from .reports import (
    _apply_bps,
    _resolve_report_fiscal_period,
    balance_sheet,
    entity_lead_sheet,
    profit_and_loss,
)
from .schema_smb import has_smb_schema
from .tax_tables import (
    CORPORATE_TAX_RATE_BPS,
    canonical_template_name,
    get_default_tax_map_for_template,
)
from .workspaces import get_workspace, open_workspace_ledger_ro, validate_workspace_slug

MAX_PRIOR_CSV_BYTES = 25 * 1024 * 1024  # 25 MiB cap matching intake / web upload cap

_INCOME_ACCT_TYPES = frozenset({"REVENUE", "CONTRA_REVENUE", "OFS"})
_EXPENSE_ACCT_TYPES = frozenset({"EXPENSE", "EXPENDITURE", "OFU"})
_BS_ASSET_TYPES = frozenset({"ASSET", "CONTRA_ASSET", "DEFERRED_OUTFLOW"})
_BS_LIAB_TYPES = frozenset({"LIABILITY", "CONTRA_LIABILITY", "DEFERRED_INFLOW"})
_BS_EQUITY_TYPES = frozenset({"EQUITY", "FUND_BALANCE"})

_LEADING_CODE_RE = re.compile(r"^\s*(\d{3,6})(?:\s*[-·:|/]\s*|\s+)(.+?)\s*$")
_PURE_CODE_RE = re.compile(r"^\s*(\d{3,6})\s*$")
_NORM_TOKEN_RE = re.compile(r"[^a-z0-9]+")
_TOTAL_ROW_RE = re.compile(r"^\s*(?:grand\s+total|total|totals|net\s+total)\s*:?\s*$", re.IGNORECASE)


def _fmt_cents(cents: int) -> str:
    return fmt_money(Decimal(int(cents)) / Decimal("100"))


def _norm_label(raw: str) -> str:
    return _NORM_TOKEN_RE.sub(" ", (raw or "").strip().lower()).strip()


def _strict_cents(val: Any, name: str) -> int:
    if isinstance(val, bool) or isinstance(val, float):
        raise ValueError(f"{name} must be an exact integer cent value (not {type(val).__name__}).")
    return strict_int(val, name)


def _money_str_to_cents(raw: str, *, allow_blank: bool = True) -> Tuple[Optional[int], str]:
    d_val, status = _parse_money_cell(raw, allow_blank=allow_blank)
    if d_val is None:
        return None, status
    cents = int((d_val * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return cents, status


def _amended_form_for_template(template: str) -> Dict[str, str]:
    canon = canonical_template_name(template)
    if canon == "c-corp-1120":
        return {
            "amended_form": "Form 1120-X",
            "title": "Amended U.S. Corporation Income Tax Return",
            "authority": "IRC § 6511; Treas. Reg. § 301.6402-3(a)(3) (Form 1120-X)",
        }
    if canon == "s-corp-1120s":
        return {
            "amended_form": "Form 1120-S (Amended Return + Amended Schedules K-1)",
            "title": "Amended U.S. Income Tax Return for an S Corporation",
            "authority": "IRC §§ 1366 & 6511 (Form 1120-S Box H(4) Amended Return + Shareholder Form 1040-X)",
        }
    if canon == "partnership-1065":
        return {
            "amended_form": "Form 1065-X / Form 8082 (BBA AAR)",
            "title": "Amended Return or Administrative Adjustment Request (Partnership)",
            "authority": "IRC § 6227 (BBA Administrative Adjustment Request) / IRC § 6221(b) Electing-Out Form 1065",
        }
    return {
        "amended_form": "Form 1040-X",
        "title": "Amended U.S. Individual Income Tax Return",
        "authority": "IRC § 6511; Treas. Reg. § 301.6402-3(a)(2) (Form 1040-X)",
    }


def _classify_raw_type_hint(raw_type: str) -> Optional[str]:
    t = _norm_label(raw_type)
    if not t:
        return None
    if any(k in t for k in ("contra revenue", "returns and allowances", "sales returns", "refund")):
        return "CONTRA_REVENUE"
    if any(k in t for k in ("income", "revenue", "sales", "receipts", "other income")):
        if "tax" not in t and "deferred" not in t:
            return "REVENUE"
    if any(k in t for k in ("cogs", "cost of goods", "cost of sales")):
        return "EXPENSE"
    if any(k in t for k in ("expense", "deduction", "overhead")):
        if "prepaid" not in t and "accrued" not in t:
            return "EXPENSE"
    if any(k in t for k in ("bank", "cash", "checking", "savings", "asset", "receivable", "prepaid", "equipment", "fixed asset")):
        return "ASSET"
    if any(k in t for k in ("credit card", "liability", "payable", "loan", "debt", "deferred revenue")):
        return "LIABILITY"
    if any(k in t for k in ("equity", "capital", "retained earnings", "draw", "distribution", "dividend")):
        return "EQUITY"
    return None


def _is_draw_or_dividend_label(code: str, name: str) -> bool:
    if code == "3200":
        return True
    nl = _norm_label(name)
    return any(w in nl for w in ("owner draw", "owners draw", "draws", "distribution", "distributions", "dividend", "dividends", "personal"))


def _natural_cents_to_net_debit(
    natural_cents: int,
    *,
    acct_type: str,
    account_code: str = "",
    account_name: str = "",
) -> int:
    """
    Convert a single-column report amount into double-entry `net_debit_cents` (`debit - credit`).
    In single-column P&L / Balance Sheet exports:
      - Assets, Expenses/COGS, Contra-Revenue, and Owner Draws / Dividends (`3200`) are positive DR (`+natural_cents`).
      - Revenue, Liabilities, and Capital / Retained Earnings are positive CR (`-natural_cents`).
    """
    at = (acct_type or "").upper()
    if at == "CONTRA_ASSET":
        return -natural_cents
    if at in _BS_ASSET_TYPES or at in _EXPENSE_ACCT_TYPES or at == "CONTRA_REVENUE":
        return natural_cents
    if at in _BS_EQUITY_TYPES and _is_draw_or_dividend_label(account_code, account_name):
        return natural_cents
    return -natural_cents


def _display_signed_for_section(net_debit_cents: int, acct_type: str, code: str = "", name: str = "") -> int:
    """Human-intuitive positive display direction for each financial statement section."""
    at = (acct_type or "").upper()
    if at in _BS_ASSET_TYPES or at in _EXPENSE_ACCT_TYPES or at == "CONTRA_REVENUE":
        return net_debit_cents
    if at in _BS_EQUITY_TYPES and _is_draw_or_dividend_label(code, name):
        return net_debit_cents
    return -net_debit_cents


def _build_synonym_lookup(
    accounts_by_code: Dict[str, Dict[str, Any]],
    tax_map: Dict[str, Dict[str, Any]],
) -> Dict[str, str]:
    """Build deterministic normalized-synonym -> workspace `account_code` lookup."""
    syn: Dict[str, str] = {}

    def _bind(code: str, phrases: Sequence[str]) -> None:
        if code in accounts_by_code:
            for p in phrases:
                np = _norm_label(p)
                if np and np not in syn:
                    syn[np] = code

    # Universal asset / liability / equity / revenue codes across SMB templates
    _bind("1010", ("checking", "operating checking", "business checking", "cash", "cash in bank", "operating cash", "bank checking"))
    _bind("1020", ("savings", "business savings", "money market"))
    _bind("1099", ("transfers", "transfers clearing", "interaccount transfer"))
    _bind("1100", ("accounts receivable", "a r", "trade receivables"))
    _bind("1500", ("equipment", "machinery and equipment", "fixed assets", "property plant and equipment", "computers and equipment"))
    _bind("1510", ("accumulated depreciation", "accum depreciation"))
    _bind("2000", ("accounts payable", "a p", "trade payables"))
    _bind("2110", ("credit card", "business credit card", "corporate card", "amex", "chase card"))
    _bind("2200", ("payroll liabilities", "payroll taxes payable"))
    _bind("2250", ("federal income taxes payable", "income taxes payable", "corporate tax payable"))
    _bind("2500", ("loans payable", "bank loan", "notes payable", "term loan"))
    _bind("2600", ("shareholder loan", "loans from shareholders", "due to shareholder"))
    _bind("3000", ("opening balance equity", "common stock", "paid in capital", "common stock and paid in capital"))
    _bind("3100", ("retained earnings", "owner contributions", "owners contribution", "partner contributions", "aaa"))
    _bind("3200", ("owner draw", "owner draws", "owners draw", "shareholder distributions", "partner distributions", "distributions", "dividends", "dividends paid"))
    _bind("3300", ("owner estimated taxes", "additional paid in capital", "shareholder capital contributions"))
    _bind("4010", ("sales", "revenue", "gross receipts", "gross receipts or sales", "service revenue", "service income", "consulting income"))
    _bind("4020", ("returns and allowances", "refunds", "sales returns", "discounts and refunds"))
    _bind("4090", ("other income", "other business income", "interest income", "miscellaneous income"))
    _bind("5010", ("cogs", "cost of goods sold", "cost of goods purchased", "purchases"))
    _bind("5020", ("materials and supplies", "cogs materials", "job materials"))
    _bind("6980", ("federal income tax", "federal income tax expense", "corporate income tax", "federal tax expense", "provision for income taxes"))
    _bind("6990", ("penalties", "fines", "penalties and fines", "nondeductible penalties", "irs penalties"))

    # Find dynamic template codes by name / deductibility_bps
    for code, meta in sorted(accounts_by_code.items()):
        nl = _norm_label(meta["name"])
        if nl and nl not in syn:
            syn[nl] = code
        tmeta = tax_map.get(code) or {}
        bps = int(tmeta.get("deductibility_bps", 10000))
        if meta["acct_type"] in _EXPENSE_ACCT_TYPES and bps == 5000:
            _bind(code, ("meals", "business meals", "meals and entertainment", "client meals", "meals 50"))
        if "officer" in nl and "compensation" in nl:
            _bind(code, ("officer compensation", "compensation of officers", "officer salary", "officers salaries"))
        elif nl in ("wages", "salaries and wages", "salaries and wages non officer"):
            _bind(code, ("wages", "salaries", "salaries and wages", "payroll", "payroll expense"))
        elif "contract labor" in nl:
            _bind(code, ("contract labor", "contractors", "subcontractors", "outside services", "1099 contractors"))
        elif "legal" in nl and "professional" in nl:
            _bind(code, ("legal and professional", "legal and accounting", "accounting fees", "bookkeeping", "professional fees", "cpa fees"))
        elif "software" in nl:
            _bind(code, ("software", "software and cloud", "saas", "subscriptions", "cloud subscriptions"))
        elif "merchant" in nl and "processing" in nl:
            _bind(code, ("merchant fees", "stripe fees", "bank fees", "processing fees", "payment processing", "bank service charges"))
        elif nl in ("rents", "rent", "office and property rent"):
            _bind(code, ("rent", "rents", "office rent", "lease expense"))
        elif "advertising" in nl:
            _bind(code, ("advertising", "marketing", "ads", "advertising and marketing"))
        elif "repairs" in nl:
            _bind(code, ("repairs", "repairs and maintenance", "maintenance"))
        elif "insurance" in nl:
            _bind(code, ("insurance", "business insurance", "general liability insurance"))
        elif "office expense" in nl or nl == "supplies":
            _bind(code, ("office supplies", "office expense", "supplies", "office expenses"))
        elif "utilities" in nl:
            _bind(code, ("utilities", "telephone", "internet", "utilities and telephone"))
        elif nl == "travel" or "car and truck" in nl:
            _bind(code, ("travel", "business travel", "airfare and lodging"))
        elif "depreciation" in nl and meta["acct_type"] in _EXPENSE_ACCT_TYPES:
            _bind(code, ("depreciation", "depreciation expense"))
        elif "charitable" in nl:
            _bind(code, ("charitable contributions", "charity", "donations"))

    return syn


def _match_account_identifier(
    raw_code: str,
    raw_name: str,
    accounts_by_code: Dict[str, Dict[str, Any]],
    synonym_lookup: Dict[str, str],
) -> Tuple[Optional[str], str]:
    """
    Match a prior-bookkeeper account row to a canonical workspace `account_code`.
    Returns `(matched_code_or_None, match_method)`.
    """
    c_clean = (raw_code or "").strip()
    n_clean = (raw_name or "").strip()

    if c_clean and c_clean in accounts_by_code:
        return c_clean, "exact_code"

    for candidate in (c_clean, n_clean):
        if not candidate:
            continue
        m_pure = _PURE_CODE_RE.match(candidate)
        if m_pure and m_pure.group(1) in accounts_by_code:
            return m_pure.group(1), "exact_code"
        m_lead = _LEADING_CODE_RE.match(candidate)
        if m_lead:
            lead_code, tail_name = m_lead.group(1), m_lead.group(2)
            if lead_code in accounts_by_code:
                return lead_code, "code_prefix"
            norm_tail = _norm_label(tail_name)
            if norm_tail in synonym_lookup:
                return synonym_lookup[norm_tail], "name_synonym"

    for candidate in (n_clean, c_clean):
        norm = _norm_label(candidate)
        if norm and norm in synonym_lookup:
            ws_acct = accounts_by_code[synonym_lookup[norm]]
            method = "exact_name" if _norm_label(ws_acct["name"]) == norm else "name_synonym"
            return synonym_lookup[norm], method

    return None, "unmatched"


def _parse_prior_tb_csv(
    csv_text: str,
    accounts_by_code: Dict[str, Dict[str, Any]],
    synonym_lookup: Dict[str, str],
) -> Dict[str, Any]:
    raw_bytes = len(csv_text.encode("utf-8"))
    if raw_bytes > MAX_PRIOR_CSV_BYTES:
        raise ValueError(f"prior_tb_csv exceeds 25 MiB safety limit ({raw_bytes:,} bytes).")
    clean = csv_text.lstrip("\ufeff").strip()
    if not clean:
        raise ValueError("prior_tb_csv is empty.")

    reader = csv.DictReader(io.StringIO(clean))
    headers = [h for h in (reader.fieldnames or []) if h is not None]
    if len(headers) < 2:
        raise ValueError(f"Invalid prior_tb_csv: expected at least Account and Debit/Credit or Amount columns. Found: {headers}")

    code_col = _find_col(headers, ("account_code", "account code", "code", "acct_code", "number", "account_number", "acct #", "acct_no"))
    name_col = _find_col(
        headers,
        ("account_name", "account name", "account", "name", "category", "gl_account", "description", "line_item"),
        exclude=(code_col,) if code_col else (),
    )
    if not code_col and not name_col:
        raise ValueError(f"Could not detect an Account Code or Account Name column in prior_tb_csv headers: {headers}")

    type_col = _find_col(headers, ("acct_type", "account_type", "account type", "type", "section", "classification"))
    dr_col = _find_col(headers, ("debit", "debit_amount", "debit amount", "debits", "dr"))
    cr_col = _find_col(
        headers,
        ("credit", "credit_amount", "credit amount", "credits", "cr"),
        exclude=(dr_col,) if dr_col else (),
    )
    has_split_dr_cr = bool(dr_col and cr_col and dr_col != cr_col)
    amt_col = None
    if not has_split_dr_cr:
        amt_col = _find_col(headers, ("net_debit", "amount", "balance", "ending_balance", "ending balance", "total", "net", "value"))
        if not amt_col:
            raise ValueError(
                f"Invalid prior_tb_csv: expected either split Debit/Credit columns or an Amount/Balance column. Found: {headers}"
            )

    parsed_rows: List[Dict[str, Any]] = []
    parse_errors: List[Dict[str, Any]] = []
    total_dr_cents = 0
    total_cr_cents = 0
    skipped_total_rows = 0

    for idx, row in enumerate(reader, start=2):
        if not any((v or "").strip() for k, v in row.items() if k is not None):
            continue
        raw_code = (row.get(code_col) or "").strip() if code_col else ""
        raw_name = (row.get(name_col) or "").strip() if name_col else ""
        label_check = f"{raw_code} {raw_name}".strip()
        if _TOTAL_ROW_RE.match(raw_name) or _TOTAL_ROW_RE.match(raw_code) or _TOTAL_ROW_RE.match(label_check):
            skipped_total_rows += 1
            continue

        matched_code, match_method = _match_account_identifier(raw_code, raw_name, accounts_by_code, synonym_lookup)
        raw_type = (row.get(type_col) or "").strip() if type_col else ""
        inferred_type = (
            accounts_by_code[matched_code]["acct_type"]
            if matched_code
            else (_classify_raw_type_hint(raw_type) or _classify_raw_type_hint(raw_name) or "UNKNOWN")
        )

        if has_split_dr_cr:
            assert dr_col is not None and cr_col is not None
            dr_c, dr_st = _money_str_to_cents(row.get(dr_col) or "", allow_blank=True)
            cr_c, cr_st = _money_str_to_cents(row.get(cr_col) or "", allow_blank=True)
            if dr_st == "error" or cr_st == "error":
                parse_errors.append(
                    {
                        "row": idx,
                        "account": label_check,
                        "raw_debit": row.get(dr_col),
                        "raw_credit": row.get(cr_col),
                    }
                )
                continue
            assert dr_c is not None and cr_c is not None
            total_dr_cents += dr_c
            total_cr_cents += cr_c
            net_debit_cents = dr_c - cr_c
        else:
            assert amt_col is not None
            amt_c, amt_st = _money_str_to_cents(row.get(amt_col) or "", allow_blank=True)
            if amt_st == "error":
                parse_errors.append({"row": idx, "account": label_check, "raw_amount": row.get(amt_col)})
                continue
            assert amt_c is not None
            is_raw_net_dr = _norm_label(amt_col) == "net debit"
            net_debit_cents = (
                amt_c
                if is_raw_net_dr
                else _natural_cents_to_net_debit(
                    amt_c,
                    acct_type=inferred_type,
                    account_code=matched_code or raw_code,
                    account_name=raw_name or raw_code,
                )
            )
            if net_debit_cents >= 0:
                total_dr_cents += net_debit_cents
            else:
                total_cr_cents += -net_debit_cents

        parsed_rows.append(
            {
                "row": idx,
                "raw_code": raw_code,
                "raw_name": raw_name or raw_code,
                "raw_type": raw_type,
                "matched_code": matched_code,
                "match_method": match_method,
                "acct_type": inferred_type,
                "net_debit_cents": net_debit_cents,
            }
        )

    return {
        "source_mode": "prior_tb_csv_split_dr_cr" if has_split_dr_cr else "prior_tb_csv_single_col",
        "has_split_dr_cr": has_split_dr_cr,
        "rows": parsed_rows,
        "parse_errors": parse_errors,
        "total_debit_cents": total_dr_cents,
        "total_credit_cents": total_cr_cents,
        "tb_imbalance_cents": (total_dr_cents - total_cr_cents) if has_split_dr_cr else 0,
        "skipped_total_rows": skipped_total_rows,
    }


def _parse_prior_accounts_list(
    prior_accounts: Sequence[Dict[str, Any]],
    accounts_by_code: Dict[str, Dict[str, Any]],
    synonym_lookup: Dict[str, str],
) -> Dict[str, Any]:
    parsed_rows: List[Dict[str, Any]] = []
    total_dr_cents = 0
    total_cr_cents = 0
    any_split = False

    for idx, item in enumerate(prior_accounts, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"prior_accounts[{idx - 1}] must be an object/dict.")
        raw_code = str(item.get("account_code") or item.get("code") or "").strip()
        raw_name = str(item.get("account_name") or item.get("account") or item.get("name") or raw_code).strip()
        if not raw_code and not raw_name:
            raise ValueError(f"prior_accounts[{idx - 1}] requires 'account_code' or 'account'/'account_name'.")

        matched_code, match_method = _match_account_identifier(raw_code, raw_name, accounts_by_code, synonym_lookup)
        raw_type = str(item.get("acct_type") or item.get("type") or "").strip()
        inferred_type = (
            accounts_by_code[matched_code]["acct_type"]
            if matched_code
            else (_classify_raw_type_hint(raw_type) or _classify_raw_type_hint(raw_name) or "UNKNOWN")
        )

        if "debit_cents" in item or "credit_cents" in item:
            any_split = True
            dr_c = _strict_cents(item.get("debit_cents", 0), f"prior_accounts[{idx - 1}].debit_cents")
            cr_c = _strict_cents(item.get("credit_cents", 0), f"prior_accounts[{idx - 1}].credit_cents")
            total_dr_cents += dr_c
            total_cr_cents += cr_c
            net_debit_cents = dr_c - cr_c
        elif "net_debit_cents" in item:
            net_debit_cents = _strict_cents(item["net_debit_cents"], f"prior_accounts[{idx - 1}].net_debit_cents")
            if net_debit_cents >= 0:
                total_dr_cents += net_debit_cents
            else:
                total_cr_cents += -net_debit_cents
        elif "balance_cents" in item or "amount_cents" in item:
            key = "balance_cents" if "balance_cents" in item else "amount_cents"
            nat_c = _strict_cents(item[key], f"prior_accounts[{idx - 1}].{key}")
            net_debit_cents = _natural_cents_to_net_debit(
                nat_c,
                acct_type=inferred_type,
                account_code=matched_code or raw_code,
                account_name=raw_name,
            )
            if net_debit_cents >= 0:
                total_dr_cents += net_debit_cents
            else:
                total_cr_cents += -net_debit_cents
        else:
            raise ValueError(
                f"prior_accounts[{idx - 1}] must provide debit_cents/credit_cents, net_debit_cents, or balance_cents/amount_cents."
            )

        parsed_rows.append(
            {
                "row": idx,
                "raw_code": raw_code,
                "raw_name": raw_name,
                "raw_type": raw_type,
                "matched_code": matched_code,
                "match_method": match_method,
                "acct_type": inferred_type,
                "net_debit_cents": net_debit_cents,
            }
        )

    return {
        "source_mode": "prior_accounts_json",
        "has_split_dr_cr": any_split,
        "rows": parsed_rows,
        "parse_errors": [],
        "total_debit_cents": total_dr_cents,
        "total_credit_cents": total_cr_cents,
        "tb_imbalance_cents": (total_dr_cents - total_cr_cents) if any_split else 0,
        "skipped_total_rows": 0,
    }


def _derive_tb_from_gl_csv(
    gl_csv_text: str,
    accounts_by_code: Dict[str, Dict[str, Any]],
    synonym_lookup: Dict[str, str],
    *,
    start_date: str,
    end_date: str,
) -> Dict[str, Any]:
    """
    Aggregate a prior bookkeeper's General Ledger CSV into exact-cent account balances:
      - Balance sheet accounts (`<= end_date`)
      - P&L accounts (`start_date <= entry_date <= end_date`)
    """
    raw_bytes = len(gl_csv_text.encode("utf-8"))
    if raw_bytes > MAX_PRIOR_CSV_BYTES:
        raise ValueError(f"prior_gl_csv exceeds 25 MiB safety limit ({raw_bytes:,} bytes).")
    clean = gl_csv_text.lstrip("\ufeff").strip()
    reader = csv.DictReader(io.StringIO(clean))
    headers = [h for h in (reader.fieldnames or []) if h is not None]
    date_col = _find_col(headers, ("entry_date", "entry date", "date", "post_date", "posting_date", "transaction_date"))
    acct_col = _find_col(headers, ("account_code", "account code", "account_number", "account_no", "account", "acct"))
    name_col = _find_col(
        headers,
        ("account_name", "account name", "category"),
        exclude=(acct_col,) if acct_col else (),
    )
    dr_col = _find_col(headers, ("debit", "debit_amount", "debit amount", "dr"))
    cr_col = _find_col(headers, ("credit", "credit_amount", "credit amount", "cr"), exclude=(dr_col,) if dr_col else ())
    if not date_col or not dr_col or not cr_col:
        raise ValueError(f"prior_gl_csv missing required Date, Debit, Credit columns. Found: {headers}")

    agg_dr: Dict[str, int] = {}
    agg_cr: Dict[str, int] = {}
    meta_by_key: Dict[str, Dict[str, Any]] = {}
    parse_errors: List[Dict[str, Any]] = []
    total_dr_cents = 0
    total_cr_cents = 0

    for idx, row in enumerate(reader, start=2):
        if not any((v or "").strip() for k, v in row.items() if k is not None):
            continue
        raw_dt = (row.get(date_col) or "").strip()
        raw_acct = (row.get(acct_col) or "").strip() if acct_col else ""
        raw_name = (row.get(name_col) or "").strip() if name_col else ""
        dr_c, dr_st = _money_str_to_cents(row.get(dr_col) or "", allow_blank=True)
        cr_c, cr_st = _money_str_to_cents(row.get(cr_col) or "", allow_blank=True)
        if dr_st == "error" or cr_st == "error":
            parse_errors.append({"row": idx, "account": raw_acct or raw_name, "raw_debit": row.get(dr_col), "raw_credit": row.get(cr_col)})
            continue
        assert dr_c is not None and cr_c is not None
        total_dr_cents += dr_c
        total_cr_cents += cr_c

        matched_code, match_method = _match_account_identifier(raw_acct, raw_name or raw_acct, accounts_by_code, synonym_lookup)
        inferred_type = (
            accounts_by_code[matched_code]["acct_type"]
            if matched_code
            else (_classify_raw_type_hint(raw_name or raw_acct) or "UNKNOWN")
        )
        # Filter by fiscal period bounds when ISO date is parseable
        iso_dt = raw_dt[:10] if len(raw_dt) >= 10 and raw_dt[4:5] == "-" and raw_dt[7:8] == "-" else ""
        if iso_dt:
            if iso_dt > end_date:
                continue
            if inferred_type in (_INCOME_ACCT_TYPES | _EXPENSE_ACCT_TYPES) and iso_dt < start_date:
                continue

        key = matched_code or f"UNMATCHED::{raw_acct or raw_name or f'row-{idx}'}"
        agg_dr[key] = agg_dr.get(key, 0) + dr_c
        agg_cr[key] = agg_cr.get(key, 0) + cr_c
        if key not in meta_by_key:
            meta_by_key[key] = {
                "row": idx,
                "raw_code": raw_acct,
                "raw_name": raw_name or raw_acct,
                "raw_type": "",
                "matched_code": matched_code,
                "match_method": match_method,
                "acct_type": inferred_type,
            }

    rows = [
        {
            **meta_by_key[k],
            "net_debit_cents": agg_dr[k] - agg_cr[k],
        }
        for k in sorted(meta_by_key.keys())
    ]
    return {
        "source_mode": "prior_gl_csv_aggregated",
        "has_split_dr_cr": True,
        "rows": rows,
        "parse_errors": parse_errors,
        "total_debit_cents": total_dr_cents,
        "total_credit_cents": total_cr_cents,
        "tb_imbalance_cents": total_dr_cents - total_cr_cents,
        "skipped_total_rows": 0,
    }


def audit_prior_bookkeeper(
    slug: str,
    *,
    tax_year: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    prior_tb_csv: Optional[str] = None,
    prior_accounts: Optional[Sequence[Dict[str, Any]]] = None,
    prior_gl_csv: Optional[str] = None,
    prior_reported_tax_income_cents: Optional[int] = None,
    materiality_threshold_cents: int = 50_000,
    materiality_bps: int = 500,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Deterministically audit a prior bookkeeper's Trial Balance / Account Summary and/or
    General Ledger CSV against a LocalCPA `$0.00`-tied-out workspace rebuild.

    Requires at least one of `prior_tb_csv`, `prior_accounts`, or `prior_gl_csv`.
    All calculations run in exact integer cents (`int`).
    """
    clean_slug = validate_workspace_slug(slug)
    if prior_tb_csv is None and prior_accounts is None and prior_gl_csv is None:
        raise ValueError("Provide at least one of prior_tb_csv, prior_accounts, or prior_gl_csv.")

    mat_cents = _strict_cents(materiality_threshold_cents, "materiality_threshold_cents")
    mat_bps = _strict_cents(materiality_bps, "materiality_bps")
    if mat_cents < 0 or mat_bps < 0:
        raise ValueError("materiality_threshold_cents and materiality_bps must be >= 0.")

    reported_tax_cents: Optional[int] = None
    if prior_reported_tax_income_cents is not None:
        reported_tax_cents = _strict_cents(prior_reported_tax_income_cents, "prior_reported_tax_income_cents")

    ws = get_workspace(clean_slug, data_dir=data_dir)
    con = open_workspace_ledger_ro(clean_slug, data_dir=data_dir)
    try:
        yr, fy_start, fy_end = _resolve_report_fiscal_period(con, clean_slug, tax_year=tax_year, data_dir=data_dir)
        sdate = validate_iso_date(start_date, "start_date") if start_date is not None else fy_start
        edate = validate_iso_date(end_date, "end_date") if end_date is not None else fy_end
        if sdate > edate:
            raise ValueError(f"start_date ({sdate}) must be <= end_date ({edate}).")

        smb = has_smb_schema(con)
        ws_tpl = canonical_template_name(str(ws.get("template") or "schedule-c-cash"))
        default_tmap = get_default_tax_map_for_template(ws_tpl)
        tax_map: Dict[str, Dict[str, Any]] = {k: dict(v) for k, v in default_tmap.items()}
        if smb:
            for r in con.execute("SELECT * FROM account_tax_map").fetchall():
                rd = dict(r)
                tax_map[str(rd["account_code"])] = rd

        accounts_by_code: Dict[str, Dict[str, Any]] = {}
        for r in con.execute(
            "SELECT code, name, acct_type, normal_side FROM accounts WHERE acct_type NOT IN ('BUDGET_DR', 'BUDGET_CR') ORDER BY code ASC"
        ).fetchall():
            accounts_by_code[str(r["code"])] = {
                "code": str(r["code"]),
                "name": str(r["name"]),
                "acct_type": str(r["acct_type"]),
                "normal_side": str(r["normal_side"]),
            }

        bank_acct_codes: set[str] = set()
        if smb:
            for r in con.execute("SELECT account_code FROM bank_accounts").fetchall():
                bank_acct_codes.add(str(r["account_code"]))
        if not bank_acct_codes:
            for c in ("1010", "1020", "2110"):
                if c in accounts_by_code:
                    bank_acct_codes.add(c)

        # Rebuilt cumulative Balance Sheet balances (<= edate) and period P&L / equity period activity (sdate..edate)
        bs_rows = con.execute(
            """
            SELECT a.code, COALESCE(SUM(jl.debit_cents), 0) AS dr_cents, COALESCE(SUM(jl.credit_cents), 0) AS cr_cents
            FROM journal_lines jl
            JOIN journal_entries je ON je.id = jl.entry_id
            JOIN accounts a ON a.code = jl.account_code
            WHERE je.entry_date <= ?
              AND a.acct_type IN ('ASSET', 'CONTRA_ASSET', 'DEFERRED_OUTFLOW', 'LIABILITY', 'CONTRA_LIABILITY', 'DEFERRED_INFLOW', 'EQUITY', 'FUND_BALANCE')
            GROUP BY a.code
            """,
            (edate,),
        ).fetchall()
        pnl_rows = con.execute(
            """
            SELECT a.code, COALESCE(SUM(jl.debit_cents), 0) AS dr_cents, COALESCE(SUM(jl.credit_cents), 0) AS cr_cents
            FROM journal_lines jl
            JOIN journal_entries je ON je.id = jl.entry_id
            JOIN accounts a ON a.code = jl.account_code
            WHERE je.entry_date >= ? AND je.entry_date <= ?
              AND a.acct_type IN ('REVENUE', 'CONTRA_REVENUE', 'OFS', 'EXPENSE', 'EXPENDITURE', 'OFU')
            GROUP BY a.code
            """,
            (sdate, edate),
        ).fetchall()
        db_path = Path(ws["books_db"])
    finally:
        con.close()

    rebuilt_net_dr: Dict[str, int] = {}
    for r in bs_rows:
        rebuilt_net_dr[str(r["code"])] = int(r["dr_cents"]) - int(r["cr_cents"])
    for r in pnl_rows:
        rebuilt_net_dr[str(r["code"])] = int(r["dr_cents"]) - int(r["cr_cents"])

    chain = verify_chain(db_path)
    readiness = get_close_readiness(clean_slug, tax_year=yr, data_dir=data_dir)
    pnl = profit_and_loss(clean_slug, start_date=sdate, end_date=edate, data_dir=data_dir)
    bs = balance_sheet(clean_slug, as_of=edate, fiscal_year_start=sdate, data_dir=data_dir)
    lead = entity_lead_sheet(clean_slug, tax_year=yr, start_date=sdate, end_date=edate, template=ws_tpl, data_dir=data_dir)

    blockers = readiness.get("blockers") or {}
    unposted_open_count = (
        int(blockers.get("needs_review_count", 0))
        + int(blockers.get("ready_unposted_count", 0))
        + int(blockers.get("ask_client_count", 0))
    )
    unreconciled_batches = int(blockers.get("unreconciled_batches_count", 0))
    rebuild_reconciled = bool(chain.get("valid")) and unposted_open_count == 0 and unreconciled_batches == 0

    synonym_lookup = _build_synonym_lookup(accounts_by_code, tax_map)

    # Optional AU-C 240 forensic scan on prior GL CSV
    gl_forensics: Optional[Dict[str, Any]] = None
    if prior_gl_csv is not None and prior_gl_csv.strip():
        gl_forensics = audit_gl_anomalies(csv_text=prior_gl_csv)

    if prior_accounts is not None:
        parsed_prior = _parse_prior_accounts_list(prior_accounts, accounts_by_code, synonym_lookup)
    elif prior_tb_csv is not None and prior_tb_csv.strip():
        parsed_prior = _parse_prior_tb_csv(prior_tb_csv, accounts_by_code, synonym_lookup)
    elif prior_gl_csv is not None and prior_gl_csv.strip():
        parsed_prior = _derive_tb_from_gl_csv(
            prior_gl_csv,
            accounts_by_code,
            synonym_lookup,
            start_date=sdate,
            end_date=edate,
        )
    else:
        raise ValueError("Provided prior bookkeeper input was empty.")

    prior_net_dr_by_code: Dict[str, int] = {}
    match_methods_by_code: Dict[str, List[str]] = {}
    unmatched_prior_accounts: List[Dict[str, Any]] = []

    for prow in parsed_prior["rows"]:
        mcode = prow["matched_code"]
        nd = int(prow["net_debit_cents"])
        if mcode:
            prior_net_dr_by_code[mcode] = prior_net_dr_by_code.get(mcode, 0) + nd
            match_methods_by_code.setdefault(mcode, []).append(f"{prow['raw_name']} ({prow['match_method']})")
        else:
            disp = _display_signed_for_section(nd, prow["acct_type"], prow["raw_code"], prow["raw_name"])
            unmatched_prior_accounts.append(
                {
                    "row": prow["row"],
                    "raw_code": prow["raw_code"],
                    "raw_name": prow["raw_name"],
                    "inferred_acct_type": prow["acct_type"],
                    "net_debit_cents": nd,
                    "display_amount_cents": disp,
                    "display_amount_formatted": _fmt_cents(disp),
                }
            )

    # Build account-by-account comparison across all active matched/rebuilt accounts
    all_active_codes = sorted(
        c
        for c in accounts_by_code
        if prior_net_dr_by_code.get(c, 0) != 0 or rebuilt_net_dr.get(c, 0) != 0
    )
    account_variances: List[Dict[str, Any]] = []
    cash_card_variance_cents = 0
    prior_draws_cents = 0
    rebuilt_draws_cents = 0

    prior_rev_cents = 0
    prior_exp_book_cents = 0
    prior_exp_tax_cents = 0

    for code in all_active_codes:
        meta = accounts_by_code[code]
        atype = meta["acct_type"]
        p_nd = prior_net_dr_by_code.get(code, 0)
        r_nd = rebuilt_net_dr.get(code, 0)
        p_disp = _display_signed_for_section(p_nd, atype, code, meta["name"])
        r_disp = _display_signed_for_section(r_nd, atype, code, meta["name"])
        var_disp = p_disp - r_disp
        var_nd = p_nd - r_nd

        tmeta = tax_map.get(code) or {}
        bps = int(tmeta.get("deductibility_bps", 10000))
        if str(tmeta.get("tax_line", "")) == "NONE_nondeductible":
            bps = 0

        if code in bank_acct_codes:
            cash_card_variance_cents += abs(var_nd)
        if code == "3200":
            prior_draws_cents += p_disp
            rebuilt_draws_cents += r_disp

        if atype in _INCOME_ACCT_TYPES:
            # Net revenue contribution = credit - debit = -p_nd
            prior_rev_cents += -p_nd
        elif atype in _EXPENSE_ACCT_TYPES:
            prior_exp_book_cents += p_nd
            prior_exp_tax_cents += _apply_bps(p_nd, bps)

        account_variances.append(
            {
                "account_code": code,
                "account_name": meta["name"],
                "acct_type": atype,
                "is_bank_or_card": code in bank_acct_codes,
                "deductibility_bps": bps if atype in _EXPENSE_ACCT_TYPES else None,
                "prior_sources": match_methods_by_code.get(code, []),
                "prior_net_debit_cents": p_nd,
                "rebuilt_net_debit_cents": r_nd,
                "prior_cents": p_disp,
                "prior_formatted": _fmt_cents(p_disp),
                "rebuilt_cents": r_disp,
                "rebuilt_formatted": _fmt_cents(r_disp),
                "variance_cents": var_disp,
                "variance_formatted": _fmt_cents(var_disp),
                "abs_variance_cents": abs(var_nd),
                "matches_exact": var_nd == 0,
            }
        )

    # Fold unmatched prior P&L rows into prior revenue / expense totals so zero dollars vanish
    for u in unmatched_prior_accounts:
        ut = u["inferred_acct_type"]
        nd = int(u["net_debit_cents"])
        if ut in _INCOME_ACCT_TYPES:
            prior_rev_cents += -nd
        elif ut in _EXPENSE_ACCT_TYPES:
            prior_exp_book_cents += nd
            prior_exp_tax_cents += nd

    prior_book_net_income_cents = prior_rev_cents - prior_exp_book_cents
    prior_implied_tax_income_cents = prior_rev_cents - prior_exp_tax_cents

    rebuilt_rev_cents = int(pnl["total_income_cents"])
    rebuilt_exp_book_cents = int(pnl["total_cogs_cents"]) + int(pnl["total_expenses_cents"])
    rebuilt_book_net_income_cents = int(pnl["book_net_income_cents"])
    rebuilt_tax_net_income_cents = int(
        lead.get("tax_net_income_cents")
        if lead.get("tax_net_income_cents") is not None
        else lead.get("line_31_tentative_profit_cents", 0)
    )

    comparison_prior_tax_cents = (
        reported_tax_cents if reported_tax_cents is not None else prior_implied_tax_income_cents
    )
    comparison_basis = (
        "prior_filed_return_input" if reported_tax_cents is not None else "prior_books_with_statutory_m1"
    )

    revenue_variance_cents = prior_rev_cents - rebuilt_rev_cents
    expense_book_variance_cents = prior_exp_book_cents - rebuilt_exp_book_cents
    book_net_income_variance_cents = prior_book_net_income_cents - rebuilt_book_net_income_cents
    tax_income_variance_cents = comparison_prior_tax_cents - rebuilt_tax_net_income_cents
    prior_book_vs_rebuilt_tax_gap_cents = prior_book_net_income_cents - rebuilt_tax_net_income_cents

    # Diagnostic CPA Findings
    findings: List[Dict[str, Any]] = []
    tb_imbalance_cents = int(parsed_prior["tb_imbalance_cents"])
    if parsed_prior["parse_errors"]:
        findings.append(
            {
                "code": "PRIOR_PARSE_ERRORS",
                "severity": "critical",
                "amount_cents": 0,
                "amount_formatted": "$0.00",
                "summary": f"Prior bookkeeper file contained {len(parsed_prior['parse_errors'])} malformed currency cell(s).",
            }
        )
    if tb_imbalance_cents != 0:
        findings.append(
            {
                "code": "PRIOR_TB_UNBALANCED",
                "severity": "critical",
                "amount_cents": tb_imbalance_cents,
                "amount_formatted": _fmt_cents(tb_imbalance_cents),
                "summary": (
                    f"Prior bookkeeper's Trial Balance is out of balance by {_fmt_cents(abs(tb_imbalance_cents))} "
                    f"(Debits {_fmt_cents(parsed_prior['total_debit_cents'])} vs. Credits {_fmt_cents(parsed_prior['total_credit_cents'])})."
                ),
            }
        )
    if cash_card_variance_cents > 0:
        findings.append(
            {
                "code": "CASH_AND_CARD_RECON_MISMATCH",
                "severity": "critical",
                "amount_cents": cash_card_variance_cents,
                "amount_formatted": _fmt_cents(cash_card_variance_cents),
                "summary": (
                    f"Prior bookkeeper's bank/credit-card balances differ from statement-reconciled balances by "
                    f"{_fmt_cents(cash_card_variance_cents)} cumulative variance across cash/card accounts."
                ),
            }
        )
    if revenue_variance_cents != 0:
        direction = "understated" if revenue_variance_cents < 0 else "overstated"
        hint = (
            " (common cause: booking net Stripe/processor payouts instead of gross 1099-K sales + fees)"
            if revenue_variance_cents < 0
            else " (common cause: booking bank transfers, owner contributions, or loan proceeds as revenue)"
        )
        findings.append(
            {
                "code": "REVENUE_MISSTATEMENT",
                "severity": "high" if abs(revenue_variance_cents) >= mat_cents else "medium",
                "amount_cents": revenue_variance_cents,
                "amount_formatted": _fmt_cents(revenue_variance_cents),
                "summary": f"Prior bookkeeper {direction} gross revenue by {_fmt_cents(abs(revenue_variance_cents))}{hint}.",
            }
        )
    if rebuilt_draws_cents > prior_draws_cents and expense_book_variance_cents > 0:
        draw_gap = rebuilt_draws_cents - prior_draws_cents
        findings.append(
            {
                "code": "PERSONAL_DRAW_OR_DIVIDEND_EXPENSED",
                "severity": "high",
                "amount_cents": draw_gap,
                "amount_formatted": _fmt_cents(draw_gap),
                "summary": (
                    f"Prior bookkeeper understated Owner Draws / Shareholder Distributions (3200) by {_fmt_cents(draw_gap)} "
                    f"while overstating operating expenses by {_fmt_cents(expense_book_variance_cents)} — classic commingled personal/dividend expensing."
                ),
            }
        )

    bridge = lead.get("book_to_tax_bridge") or {}
    rebuilt_m1_addbacks = int(bridge.get("total_addbacks_cents", 0))
    prior_m1_addbacks = prior_implied_tax_income_cents - prior_book_net_income_cents
    if reported_tax_cents is not None and reported_tax_cents == prior_book_net_income_cents and rebuilt_m1_addbacks > 0:
        findings.append(
            {
                "code": "M1_BOOK_TO_TAX_ADDBACKS_OMITTED",
                "severity": "high",
                "amount_cents": rebuilt_m1_addbacks,
                "amount_formatted": _fmt_cents(rebuilt_m1_addbacks),
                "summary": (
                    f"Prior reported tax income matched unadjusted Book Net Income without Schedule M-1 add-backs "
                    f"({_fmt_cents(rebuilt_m1_addbacks)} required for IRC § 274(n) 50% meals, IRC § 162(f) penalties, "
                    "or IRC § 275(a)(1) C-Corp federal income tax)."
                ),
            }
        )
    elif rebuilt_m1_addbacks != prior_m1_addbacks:
        m1_diff = prior_m1_addbacks - rebuilt_m1_addbacks
        findings.append(
            {
                "code": "M1_CLASSIFICATION_VARIANCE",
                "severity": "medium",
                "amount_cents": m1_diff,
                "amount_formatted": _fmt_cents(m1_diff),
                "summary": (
                    f"Schedule M-1 nondeductible add-backs differ by {_fmt_cents(abs(m1_diff))} "
                    f"(Prior implied M-1 {_fmt_cents(prior_m1_addbacks)} vs. Rebuilt M-1 {_fmt_cents(rebuilt_m1_addbacks)})."
                ),
            }
        )

    if unmatched_prior_accounts:
        unmatched_abs = sum(abs(int(u["net_debit_cents"])) for u in unmatched_prior_accounts)
        findings.append(
            {
                "code": "UNMATCHED_PRIOR_ACCOUNTS",
                "severity": "medium",
                "amount_cents": unmatched_abs,
                "amount_formatted": _fmt_cents(unmatched_abs),
                "summary": (
                    f"{len(unmatched_prior_accounts)} prior-bookkeeper account(s) ({_fmt_cents(unmatched_abs)} gross) "
                    "did not map directly to a standard workspace GL code and are listed separately for CPA mapping."
                ),
            }
        )

    gl_critical_count = 0
    if gl_forensics is not None:
        unbal_gl = int(gl_forensics.get("unbalanced_count", 0))
        dups_gl = int(gl_forensics.get("duplicate_count", 0))
        perr_gl = int(gl_forensics.get("parse_error_count", 0)) + int(gl_forensics.get("invalid_date_count", 0))
        wknd_gl = len(gl_forensics.get("weekend_entry_dates") or [])
        gl_critical_count = unbal_gl + perr_gl
        if unbal_gl or dups_gl or perr_gl or wknd_gl:
            findings.append(
                {
                    "code": "PRIOR_GL_FORENSIC_EXCEPTIONS",
                    "severity": "critical" if gl_critical_count > 0 else "medium",
                    "amount_cents": 0,
                    "amount_formatted": "$0.00",
                    "summary": (
                        f"AU-C 240 GL testing flagged {unbal_gl} unbalanced JE(s), {dups_gl} duplicate posting(s), "
                        f"{wknd_gl} weekend posting date(s), and {perr_gl} parse/date error(s) in prior_gl_csv."
                    ),
                }
            )

    # Materiality & Amendment Verdict
    pct_anchor_cents = max(abs(rebuilt_rev_cents), abs(rebuilt_tax_net_income_cents))
    pct_threshold_cents = _apply_bps(pct_anchor_cents, mat_bps)
    effective_materiality_cents = (
        min(mat_cents, pct_threshold_cents) if pct_threshold_cents > 0 else mat_cents
    )
    # Use `mat_cents` as the explicit dollar trigger when `mat_cents` is configured (standard CPA dollar floor)
    effective_materiality_cents = mat_cents if mat_cents > 0 else pct_threshold_cents

    max_key_variance_cents = max(
        abs(tax_income_variance_cents),
        abs(book_net_income_variance_cents),
        abs(revenue_variance_cents),
        cash_card_variance_cents,
        abs(tb_imbalance_cents),
    )

    amended_meta = _amended_form_for_template(ws_tpl)
    if not rebuild_reconciled:
        verdict = "REBUILD_INCOMPLETE"
        verdict_reason = (
            f"LocalCPA workspace '{clean_slug}' still has {unposted_open_count} unposted transaction(s) or "
            f"{unreconciled_batches} unreconciled statement batch(es); finalize the $0.00 rebuild before relying on amendment variances."
        )
    elif (
        max_key_variance_cents == 0
        and not parsed_prior["parse_errors"]
        and gl_critical_count == 0
        and all(a["matches_exact"] for a in account_variances)
        and not unmatched_prior_accounts
    ):
        verdict = "CLEAN_TIE_OUT"
        verdict_reason = "Prior bookkeeper balances tie out to $0.00 across cash, Book Net Income, and Tax-Return Net Income."
    elif (
        abs(tax_income_variance_cents) >= effective_materiality_cents
        or abs(revenue_variance_cents) >= effective_materiality_cents
        or cash_card_variance_cents >= effective_materiality_cents
        or tb_imbalance_cents != 0
        or bool(parsed_prior["parse_errors"])
        or gl_critical_count > 0
    ):
        verdict = "AMENDMENT_REVIEW_RECOMMENDED"
        direction_note = (
            f"Prior books understated tax net income by {_fmt_cents(abs(tax_income_variance_cents))} (underpayment exposure)."
            if tax_income_variance_cents < 0
            else f"Prior books overstated tax net income by {_fmt_cents(tax_income_variance_cents)} (potential tax refund)."
            if tax_income_variance_cents > 0
            else f"Material gross/balance-sheet misstatement ({_fmt_cents(max_key_variance_cents)}) detected."
        )
        verdict_reason = (
            f"{direction_note} Exceeds {_fmt_cents(effective_materiality_cents)} materiality threshold; "
            f"review with filing CPA for {amended_meta['amended_form']}."
        )
    else:
        verdict = "IMMATERIAL_VARIANCE"
        verdict_reason = (
            f"Non-zero variance detected (max {_fmt_cents(max_key_variance_cents)}), below the "
            f"{_fmt_cents(effective_materiality_cents)} materiality threshold."
        )

    corp_tax_delta_cents: Optional[int] = None
    if ws_tpl == "c-corp-1120":
        rebuilt_corp_tax = _apply_bps(max(0, rebuilt_tax_net_income_cents), CORPORATE_TAX_RATE_BPS)
        prior_corp_tax = _apply_bps(max(0, comparison_prior_tax_cents), CORPORATE_TAX_RATE_BPS)
        corp_tax_delta_cents = rebuilt_corp_tax - prior_corp_tax

    non_zero_variances = sorted(
        (a for a in account_variances if not a["matches_exact"]),
        key=lambda x: (-int(x["abs_variance_cents"]), str(x["account_code"])),
    )

    payload_for_hash = {
        "slug": clean_slug,
        "tax_year": yr,
        "start_date": sdate,
        "end_date": edate,
        "ledger_head_hash": chain.get("head_hash"),
        "prior_book_net_income_cents": prior_book_net_income_cents,
        "rebuilt_book_net_income_cents": rebuilt_book_net_income_cents,
        "comparison_prior_tax_cents": comparison_prior_tax_cents,
        "rebuilt_tax_net_income_cents": rebuilt_tax_net_income_cents,
        "verdict": verdict,
    }
    derivation_hash = hashlib.sha256(
        json.dumps(payload_for_hash, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    return {
        "slug": clean_slug,
        "display_name": ws.get("display_name") or clean_slug,
        "template": ws_tpl,
        "tax_form": str(lead.get("form") or ws_tpl),
        "tax_year": yr,
        "start_date": sdate,
        "end_date": edate,
        "source_mode": parsed_prior["source_mode"],
        "derivation_sha256": derivation_hash,
        "rebuild_baseline": {
            "chain_valid": bool(chain.get("valid")),
            "head_hash": str(chain.get("head_hash") or "GENESIS"),
            "readiness_verdict": readiness.get("readiness_verdict"),
            "unposted_open_count": unposted_open_count,
            "unreconciled_batches_count": unreconciled_batches,
            "rebuild_fully_reconciled": rebuild_reconciled,
            "balance_sheet_balanced": bool(bs.get("balanced")),
        },
        "summary": {
            "prior_tb_debit_total_cents": parsed_prior["total_debit_cents"],
            "prior_tb_debit_total_formatted": _fmt_cents(parsed_prior["total_debit_cents"]),
            "prior_tb_credit_total_cents": parsed_prior["total_credit_cents"],
            "prior_tb_credit_total_formatted": _fmt_cents(parsed_prior["total_credit_cents"]),
            "prior_tb_imbalance_cents": tb_imbalance_cents,
            "prior_tb_imbalance_formatted": _fmt_cents(tb_imbalance_cents),
            "cash_and_card_abs_variance_cents": cash_card_variance_cents,
            "cash_and_card_abs_variance_formatted": _fmt_cents(cash_card_variance_cents),
            "prior_revenue_cents": prior_rev_cents,
            "prior_revenue_formatted": _fmt_cents(prior_rev_cents),
            "rebuilt_revenue_cents": rebuilt_rev_cents,
            "rebuilt_revenue_formatted": _fmt_cents(rebuilt_rev_cents),
            "revenue_variance_cents": revenue_variance_cents,
            "revenue_variance_formatted": _fmt_cents(revenue_variance_cents),
            "prior_expenses_book_cents": prior_exp_book_cents,
            "prior_expenses_book_formatted": _fmt_cents(prior_exp_book_cents),
            "rebuilt_expenses_book_cents": rebuilt_exp_book_cents,
            "rebuilt_expenses_book_formatted": _fmt_cents(rebuilt_exp_book_cents),
            "expenses_book_variance_cents": expense_book_variance_cents,
            "expenses_book_variance_formatted": _fmt_cents(expense_book_variance_cents),
            "prior_book_net_income_cents": prior_book_net_income_cents,
            "prior_book_net_income_formatted": _fmt_cents(prior_book_net_income_cents),
            "rebuilt_book_net_income_cents": rebuilt_book_net_income_cents,
            "rebuilt_book_net_income_formatted": _fmt_cents(rebuilt_book_net_income_cents),
            "book_net_income_variance_cents": book_net_income_variance_cents,
            "book_net_income_variance_formatted": _fmt_cents(book_net_income_variance_cents),
            "prior_tax_income_comparison_basis": comparison_basis,
            "prior_tax_income_cents": comparison_prior_tax_cents,
            "prior_tax_income_formatted": _fmt_cents(comparison_prior_tax_cents),
            "prior_implied_tax_income_cents": prior_implied_tax_income_cents,
            "prior_implied_tax_income_formatted": _fmt_cents(prior_implied_tax_income_cents),
            "rebuilt_tax_net_income_cents": rebuilt_tax_net_income_cents,
            "rebuilt_tax_net_income_formatted": _fmt_cents(rebuilt_tax_net_income_cents),
            "tax_income_variance_cents": tax_income_variance_cents,
            "tax_income_variance_formatted": _fmt_cents(tax_income_variance_cents),
            "prior_book_vs_rebuilt_tax_gap_cents": prior_book_vs_rebuilt_tax_gap_cents,
            "prior_book_vs_rebuilt_tax_gap_formatted": _fmt_cents(prior_book_vs_rebuilt_tax_gap_cents),
            "discrepant_accounts_count": len(non_zero_variances),
            "matched_accounts_count": len(account_variances),
            "unmatched_prior_accounts_count": len(unmatched_prior_accounts),
        },
        "amendment_assessment": {
            "verdict": verdict,
            "reason": verdict_reason,
            "amended_form": amended_meta["amended_form"],
            "amended_form_title": amended_meta["title"],
            "authority": amended_meta["authority"],
            "materiality_threshold_cents": effective_materiality_cents,
            "materiality_threshold_formatted": _fmt_cents(effective_materiality_cents),
            "tax_income_direction": (
                "prior_understated_tax_income"
                if tax_income_variance_cents < 0
                else "prior_overstated_tax_income"
                if tax_income_variance_cents > 0
                else "exact_match"
            ),
            "estimated_c_corp_21pct_tax_delta_cents": corp_tax_delta_cents,
            "estimated_c_corp_21pct_tax_delta_formatted": (
                _fmt_cents(corp_tax_delta_cents) if corp_tax_delta_cents is not None else None
            ),
            "disclaimer": (
                "Deterministic Audit Workpaper — Not Legal or Tax Filing Advice. "
                "Review material variances and statute-of-limitations dates (IRC § 6511) with a licensed CPA."
            ),
        },
        "findings": findings,
        "discrepant_accounts": non_zero_variances,
        "account_variances": account_variances,
        "unmatched_prior_accounts": unmatched_prior_accounts,
        "parse_errors": parsed_prior["parse_errors"],
        "prior_gl_forensics": gl_forensics,
    }


def render_prior_book_audit_md(report: Dict[str, Any]) -> str:
    """Render a CPA-ready Markdown forensic variance workpaper from `audit_prior_bookkeeper` output."""
    s = report["summary"]
    a = report["amendment_assessment"]
    rb = report["rebuild_baseline"]

    lines: List[str] = [
        f"# Prior-Bookkeeper Forensic Audit & Variance Workpaper — {report['display_name']} (TY{report['tax_year']})",
        "",
        f"- **Workspace:** `{report['slug']}` (`{report['template']}` · `{report['tax_form']}`)",
        f"- **Period Audited:** `{report['start_date']}` through `{report['end_date']}`",
        f"- **Rebuilt Ledger SHA-256 Chain:** `{'VERIFIED' if rb['chain_valid'] else 'INVALID'}` (`{rb['head_hash'][:16]}`) · Fully Reconciled: `{'YES' if rb['rebuild_fully_reconciled'] else 'NO'}`",
        f"- **Derivation SHA-256:** `{report['derivation_sha256'][:16]}`",
        f"- **Audit Verdict:** **`{a['verdict']}`** — {a['reason']}",
        f"- **Applicable Amended Return Form:** `{a['amended_form']}` ({a['authority']})",
    ]
    if a.get("estimated_c_corp_21pct_tax_delta_formatted") is not None:
        lines.append(
            f"- **Estimated 21% C-Corp Tax Impact (`IRC § 11(b)`):** `{a['estimated_c_corp_21pct_tax_delta_formatted']}` (positive = additional tax owed; negative = potential refund)"
        )
    lines.extend(
        [
            "",
            "## 1. Executive Variance Summary (Prior Books vs. `$0.00`-Tied-Out Rebuild)",
            "",
            "| Metric | Prior Bookkeeper | LocalCPA Rebuild | Variance (Prior - Rebuilt) |",
            "|---|---:|---:|---:|",
            f"| Gross Revenue / Receipts | {s['prior_revenue_formatted']} | {s['rebuilt_revenue_formatted']} | **{s['revenue_variance_formatted']}** |",
            f"| Total COGS & Operating Expenses (Book) | {s['prior_expenses_book_formatted']} | {s['rebuilt_expenses_book_formatted']} | **{s['expenses_book_variance_formatted']}** |",
            f"| **Book Net Income** | **{s['prior_book_net_income_formatted']}** | **{s['rebuilt_book_net_income_formatted']}** | **{s['book_net_income_variance_formatted']}** |",
            f"| **Tax-Return Net Income ({report['tax_form']})** | **{s['prior_tax_income_formatted']}** | **{s['rebuilt_tax_net_income_formatted']}** | **{s['tax_income_variance_formatted']}** |",
            f"| Cash & Credit-Card Recon Discrepancy (Abs) | — | `$0.00` | **{s['cash_and_card_abs_variance_formatted']}** |",
            f"| Prior Trial Balance Imbalance (Dr - Cr) | {s['prior_tb_imbalance_formatted']} | `$0.00` | **{s['prior_tb_imbalance_formatted']}** |",
            "",
            "## 2. Diagnostic Findings",
            "",
        ]
    )
    if report["findings"]:
        for f in report["findings"]:
            lines.append(f"- **[`{f['severity'].upper()}` · `{f['code']}`]** {f['summary']}")
    else:
        lines.append("- No discrepancies or forensic anomalies detected (`$0.00` exact tie-out).")

    lines.extend(
        [
            "",
            "## 3. Account-Level Discrepancies",
            "",
        ]
    )
    if report["discrepant_accounts"]:
        lines.extend(
            [
                "| Code | Account | Type | Prior Books | LocalCPA Rebuild | Variance (Prior - Rebuilt) |",
                "|---|---|---|---:|---:|---:|",
            ]
        )
        for row in report["discrepant_accounts"]:
            lines.append(
                f"| `{_csv_safe_cell(row['account_code'])}` | {row['account_name']} | `{row['acct_type']}` "
                f"| {row['prior_formatted']} | {row['rebuilt_formatted']} | **{row['variance_formatted']}** |"
            )
    else:
        lines.append("All matched accounts tied out to `$0.00`.")

    if report["unmatched_prior_accounts"]:
        lines.extend(
            [
                "",
                "## 4. Unmatched Prior-Bookkeeper Accounts",
                "",
                "| Row | Raw Code | Raw Account Name | Inferred Type | Prior Amount |",
                "|---:|---|---|---|---:|",
            ]
        )
        for u in report["unmatched_prior_accounts"]:
            lines.append(
                f"| {u['row']} | `{u['raw_code']}` | {u['raw_name']} | `{u['inferred_acct_type']}` | {u['display_amount_formatted']} |"
            )

    lines.extend(["", f"> *{a['disclaimer']}*", ""])
    return "\n".join(lines)
