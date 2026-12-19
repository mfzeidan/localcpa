"""
Deterministic Consolidated 1099-B -> Schedule D / Form 8949 Splitter & Tie-Out Engine.

- Pure Python stdlib (zero third-party dependencies, exact integer-cent math)
- IRC § 7216 100% local execution with context-aware PII redaction (masks account #s,
  recipient SSN/TINs, taxpayer name/address banners, and OS paths while preserving CUSIPs
  and Payer/Broker EINs)
- Enforces IRS Schedule D Exception 1 (Lines 1a / 8a) vs. Form 8949 itemized routing:
    * Exact `IRC § 1276(a)(1)` Accrued Market Discount Worksheet (Col (g) cap + Schedule B
      Line 2b ordinary interest pickup)
    * Exact `Rev. Rul. 66-7` month-end & leap-year holding-period math + `IRC § 1223(9)`
      `"INHERITED"` auto long-term + `IRC § 1223(3)` wash-sale tacking precedence
    * Complete Exception 1 disqualifier coverage: wash sales (`W`), market discount (`D`),
      Box 7 loss not allowed (`L`), Box 6 gross proceeds (`E`), RSU/ESPP supplemental basis (`B`),
      QSBS `§ 1202` (`Q`), Box 3 collectibles 28% (Schedule D Line 18), Box 3 QOF (Form 8997),
      Section 1256 (Form 6781), Box 2 ordinary, Form 1099-DA digital assets, negative proceeds,
      `$0.00` suspect basis, missing basis/term/covered flag, and out-of-tax-year sales
- 3-level exact integer-cent tie-out (Row identity, `$0.00` partition conservation, and
  Broker Summary reconciliation)
- Supports structured JSON (Claude-first Zero-Screen Agent extraction from any brokerage PDF),
  CSV (canonical + broker presets with inline subtotal capture & unofficial Gain/Loss CSV
  guardrail), pure-stdlib `.xlsx` (with Excel serial-date decoding & multi-tab merging), and
  legacy `.txf` v042 (strict version gating + lossless-only export)
"""
from __future__ import annotations

import csv
import datetime
import hashlib
import io
import json
import os
import posixpath
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from .ledger import _csv_safe_cell
from .primitives import fmt_money
from .workbook_audit import (
    MAX_FILE_BYTES,
    MAX_ZIP_ENTRIES,
    MAX_ZIP_MEMBER_BYTES,
    MAX_ZIP_TOTAL_UNCOMPRESSED_BYTES,
    _XML_ENTITY_DECL_RE,
    _col_letters_to_index,
    _local_name,
    _parse_cell_col_index,
)
from .workspaces import _chmod_0600
from .xlsx_export import (
    STYLE_BOLD,
    STYLE_DEFAULT,
    STYLE_HEADER,
    XlsxCell,
    blank_cell,
    build_xlsx_bytes,
    cents_cell,
    formula_cents_cell,
    formula_int_cell,
    int_cell,
    str_cell,
)

# ---------------------------------------------------------------------------
# Constants, Statutory Citations & Limits
# ---------------------------------------------------------------------------

MAX_1099B_FILE_BYTES = MAX_FILE_BYTES  # 25 MiB
MAX_XLSX_DETAIL_LOTS = 25_000          # Recommend --summary-only-xlsx above this

ALLOWED_1099B_EXTENSIONS = frozenset({".csv", ".xlsx", ".txf", ".json"})

SUPPORTED_BROKERS = frozenset({
    "auto",
    "generic",
    "schwab",
    "fidelity",
    "vanguard",
    "ibkr",
    "etrade",
    "robinhood",
})

CANONICAL_8949_CODES = frozenset({
    "W", "D", "B", "L", "E", "O", "Q", "C", "H", "N", "T", "X", "Y", "Z", "M",
})

BUCKET_ORDER: Tuple[str, ...] = (
    "sched_d_1a",
    "sched_d_8a",
    "f8949_A",
    "f8949_B",
    "f8949_C",
    "f8949_D",
    "f8949_E",
    "f8949_F",
    "exceptions",
)

BUCKET_LABELS: Dict[str, str] = {
    "sched_d_1a": "Schedule D, Line 1a (ST Covered, No Adjustments)",
    "sched_d_8a": "Schedule D, Line 8a (LT Covered, No Adjustments)",
    "f8949_A": "Form 8949, Part I, Box A (ST Covered, With Adjustments/Special)",
    "f8949_B": "Form 8949, Part I, Box B (ST Basis Not Reported to IRS)",
    "f8949_C": "Form 8949, Part I, Box C (ST Not Reported on Form 1099-B)",
    "f8949_D": "Form 8949, Part II, Box D (LT Covered, With Adjustments/Special)",
    "f8949_E": "Form 8949, Part II, Box E (LT Basis Not Reported to IRS)",
    "f8949_F": "Form 8949, Part II, Box F (LT Not Reported on Form 1099-B)",
    "exceptions": "Exceptions / CPA Review Required (NEEDS_FACTS or Separate Form)",
}

BUCKET_TO_BOX: Dict[str, str] = {
    "sched_d_1a": "A",
    "f8949_A": "A",
    "f8949_B": "B",
    "f8949_C": "C",
    "sched_d_8a": "D",
    "f8949_D": "D",
    "f8949_E": "E",
    "f8949_F": "F",
}

STATUTORY_CITATIONS: List[str] = [
    "IRC § 1001 (Determination of amount of and recognition of gain or loss)",
    "IRC § 1091 & Rev. Rul. 2008-5 (Wash sales; cross-account / IRA wash sales outside single-broker 1099-B scope)",
    "IRC § 1222 & Rev. Rul. 66-7 (Holding period > 1 year; last-day-of-month rule)",
    "IRC § 1223(3) (Wash-sale holding-period tacking) & IRC § 1223(9) (Inherited property automatically long-term)",
    "IRC § 1276(a)(1) & § 1278(b) (Accrued market discount ordinary income cap -> Schedule B / 1040 Line 2b)",
    "IRC § 1202 (QSBS exclusion — Code Q) & Schedule D Line 18 (28% Collectibles Rate Gain Worksheet)",
    "IRS Instructions for Schedule D (Form 1040) & Form 8949 (Exception 1: Lines 1a/8a direct entry; Exception 2: Code M statement attachment)",
]

SCOPE_DISCLAIMERS: List[str] = [
    "Single-broker scope: Cross-account, spousal, and IRA wash sales (IRC § 1091 / Rev. Rul. 2008-5) cannot be detected from a single brokerage statement and must be reviewed across all taxpayer/spouse accounts.",
    "Straddles (IRC § 1092), constructive sales (IRC § 1259), Section 1256 contracts (Form 6781), QOF deferrals (Form 8997), and Form 1099-DA digital asset reporting (Boxes G-L) require separate CPA review.",
    "Workpaper utility only: Output is formatted for entry/import into professional tax software (Drake, Lacerte, UltraTax, ProConnect) and does not constitute a filed Form 1040 / Schedule D.",
]

# Strict numeric money regex (matches US/ISO numbers, optional parens or trailing minus)
_STRICT_MONEY_RE = re.compile(r"^[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$|^[+-]?\.\d+$")
_UNKNOWN_MARKERS = frozenset({
    "", "n/a", "na", "none", "null", "unknown", "missing", "not reported",
    "not available", "unavailable", "-", "--", "---", "various",
})
_DASHED_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_LABELED_TIN_RE = re.compile(
    r"(?i)\b(?:SSN|TIN|TAX(?:PAYER)?\s*ID|SOCIAL\s*SECURITY(?:\s*NUMBER)?)\s*[:#=-]?\s*[\dX*]{3}-?[\dX*]{2}-?[\dX*]{4}\b"
)
_ACCOUNT_NUMBER_RE = re.compile(r"(?i)\b(?:ACCOUNT(?:\s*(?:NO|NUM|NUMBER|#))?|ACCT(?:\s*#)?)\s*[:#=-]?\s*([A-Z0-9-]{4,24})\b")
_EIN_RE = re.compile(r"\b\d{2}-\d{7}\b")

# Excel built-in date format IDs (ECMA-376)
_EXCEL_DATE_NUMFMT_IDS = frozenset({14, 15, 16, 17, 18, 19, 20, 21, 22, 45, 46, 47})
_EXCEL_CUSTOM_DATE_RE = re.compile(r"(?i)(?:yyyy|yy|mm|dd)")

_UNOFFICIAL_CSV_HINTS = (
    "realized gain",
    "closed positions",
    "gain/loss",
    "gain_loss",
    "account activity",
)


def _fmt_cents(cents: int) -> str:
    """Format exact integer cents as currency string (e.g. -1250 -> '-$12.50')."""
    return fmt_money(Decimal(int(cents)) / Decimal("100"))


# ---------------------------------------------------------------------------
# PII Scrubbing & Safe Formatting
# ---------------------------------------------------------------------------


def mask_account_number(raw: Optional[str]) -> str:
    """Mask an account number to last 4 alphanumeric characters (e.g. `****1234`)."""
    s = str(raw or "").strip()
    if not s:
        return ""
    alnum = re.sub(r"[^A-Za-z0-9]", "", s)
    if not alnum:
        return ""
    if len(alnum) <= 4:
        return "****" + alnum
    return "****" + alnum[-4:]


def scrub_pii_text(text: Optional[str]) -> str:
    """
    Redact recipient SSN/TIN and full account numbers from free text without corrupting
    9-digit CUSIPs (e.g. AAPL `037833100`) or Broker/Payer EINs (`XX-XXXXXXX`).
    """
    s = str(text or "").strip()
    if not s:
        return ""
    s = _LABELED_TIN_RE.sub("[REDACTED-TIN]", s)
    s = _DASHED_SSN_RE.sub("[REDACTED-TIN]", s)
    s = _ACCOUNT_NUMBER_RE.sub(lambda m: f"Account {mask_account_number(m.group(1))}", s)
    return s


def sanitize_source_file(raw: Optional[str]) -> str:
    """Strip host directory paths (which often contain client names) and keep only basename."""
    s = str(raw or "").strip()
    if not s:
        return ""
    # Handle both POSIX and Windows separators
    name = s.replace("\\", "/").rsplit("/", 1)[-1]
    return scrub_pii_text(name)


# ---------------------------------------------------------------------------
# Exact Money & Date Parsing + Rev. Rul. 66-7 Holding Period Math
# ---------------------------------------------------------------------------


def parse_exact_cents(
    raw: Any,
    *,
    allow_blank: bool = False,
) -> Tuple[Optional[int], bool, str]:
    """
    Parse a monetary value into exact integer cents without silent float conversion.

    Returns `(cents_or_none, was_subcent_rounded, error_message)`.
    When `allow_blank=True`, empty strings and explicit unknown markers (`N/A`, `--`,
    `Unknown`, `Missing`, `Not Reported`) return `(None, False, "")`.
    """
    if raw is None:
        return (None, False, "") if allow_blank else (None, False, "Missing numeric value")

    if isinstance(raw, bool):
        return (None, False, f"Boolean is not a monetary value: {raw!r}")

    if isinstance(raw, int):
        return (raw * 100, False, "")

    if isinstance(raw, Decimal):
        if not raw.is_finite():
            return (None, False, f"Non-finite Decimal: {raw!r}")
        scaled = raw * Decimal("100")
        rounded = int(scaled.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        was_subcent = (scaled != Decimal(rounded))
        return (rounded, was_subcent, "")

    s = str(raw).strip()
    if s.lower() in _UNKNOWN_MARKERS:
        return (None, False, "") if allow_blank else (None, False, f"Blank or unknown monetary cell: {raw!r}")

    # Strip leading currency symbols/whitespace and handle (123.45) or 123.45-
    neg = False
    work = s
    if work.startswith("(") and work.endswith(")"):
        neg = True
        work = work[1:-1].strip()
    if work.endswith("-") and not work.startswith("-"):
        neg = not neg
        work = work[:-1].strip()
    work = work.replace("$", "").replace("USD", "").strip()
    if work.startswith("-"):
        neg = not neg
        work = work[1:].strip()
    elif work.startswith("+"):
        work = work[1:].strip()
    work = work.replace("$", "").strip()

    if not work or not _STRICT_MONEY_RE.match(work):
        return (None, False, f"Invalid monetary value: {raw!r}")

    try:
        dec = Decimal(work.replace(",", ""))
    except InvalidOperation:
        return (None, False, f"Invalid Decimal monetary value: {raw!r}")

    if not dec.is_finite():
        return (None, False, f"Non-finite monetary value: {raw!r}")
    if neg:
        dec = -dec

    scaled = dec * Decimal("100")
    rounded = int(scaled.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    was_subcent = (scaled != Decimal(rounded))
    return (rounded, was_subcent, "")


def _parse_iso_date(raw: str) -> Optional[datetime.date]:
    s = (raw or "").strip()
    if not s:
        return None
    # Strip trailing time component (e.g. "2025-03-14 00:00:00" or "2025-03-14T10:30:00Z")
    m_ts = re.match(r"^(\S+?)[T\s]+\d{1,2}:\d{2}", s)
    candidates = [m_ts.group(1).rstrip(","), s] if m_ts else [s]
    for cand in candidates:
        for fmt in (
            "%Y-%m-%d",
            "%m/%d/%Y",
            "%m/%d/%y",
            "%Y/%m/%d",
            "%m-%d-%Y",
            "%m-%d-%y",
            "%b %d, %Y",
            "%B %d, %Y",
            "%d-%b-%Y",
            "%d-%b-%y",
            "%Y%m%d",
        ):
            try:
                return datetime.datetime.strptime(cand, fmt).date()
            except ValueError:
                continue
    return None


def parse_1099b_date(raw: Any) -> str:
    """
    Normalize a Form 1099-B date cell to ISO `YYYY-MM-DD`, `"VARIOUS"`, `"INHERITED"`, or `""`.
    """
    if raw is None:
        return ""
    if isinstance(raw, datetime.datetime):
        return raw.date().isoformat()
    if isinstance(raw, datetime.date):
        return raw.isoformat()
    s = str(raw).strip()
    if not s or s.lower() in ("n/a", "na", "-", "--", "---", "unknown", "missing"):
        return ""
    up = s.upper()
    if up in ("VARIOUS", "VAR", "VAR.", "MULTIPLE", "MULT", "VARIOUS DATES"):
        return "VARIOUS"
    if up in ("INHERITED", "INHERIT", "INH", "INHERITED PROPERTY"):
        return "INHERITED"
    parsed = _parse_iso_date(s)
    if parsed is not None:
        return parsed.isoformat()
    return s


def _excel_serial_to_iso(serial_val: Decimal, *, date_1904: bool = False) -> Optional[str]:
    """Convert an Excel serial date number to ISO YYYY-MM-DD."""
    try:
        days = int(serial_val.to_integral_value(rounding=ROUND_HALF_UP))
    except Exception:
        return None
    if days < 1 or days > 2958465:  # 1900-01-01 to 9999-12-31
        return None
    if date_1904:
        base = datetime.date(1904, 1, 1)
        return (base + datetime.timedelta(days=days)).isoformat()
    # Excel 1900 system famously treats 1900 as a leap year (serial 60 = 1900-02-29)
    base = datetime.date(1899, 12, 30)
    return (base + datetime.timedelta(days=days)).isoformat()


def classify_holding_period(date_acquired: str, date_sold: str) -> Tuple[str, bool, bool]:
    """
    Classify Short-Term vs. Long-Term under IRC § 1222, IRC § 1223(9), and Rev. Rul. 66-7.

    Returns `(term, inferred_from_inherited, is_date_inverted)`:
      - `term`: `"short" | "long" | "unknown"`
      - `inferred_from_inherited`: True if `"INHERITED"` triggered IRC § 1223(9) auto-LT
      - `is_date_inverted`: True if valid ISO `date_acquired > date_sold`
    """
    acq_s = parse_1099b_date(date_acquired)
    sold_s = parse_1099b_date(date_sold)

    if acq_s == "INHERITED":
        return ("long", True, False)

    acq_d = _parse_iso_date(acq_s)
    sold_d = _parse_iso_date(sold_s)
    if acq_d is None or sold_d is None:
        return ("unknown", False, False)

    if acq_d > sold_d:
        return ("unknown", False, True)

    # Rev. Rul. 66-7 (1966-1 C.B. 188) & IRS Pub. 550:
    # If acquired on the last day of a calendar month, held > 1 year ONLY if sold on
    # or after the 1st day of the 13th succeeding month.
    is_last_day_of_month = (acq_d + datetime.timedelta(days=1)).month != acq_d.month
    if is_last_day_of_month:
        if acq_d.month == 12:
            lt_start = datetime.date(acq_d.year + 2, 1, 1)
        else:
            lt_start = datetime.date(acq_d.year + 1, acq_d.month + 1, 1)
        return ("long" if sold_d >= lt_start else "short", False, False)

    # Non-last-day: held > 1 year ONLY if sold strictly after the same numerical day
    # of the same month in the following year.
    anniversary = datetime.date(acq_d.year + 1, acq_d.month, acq_d.day)
    return ("long" if sold_d > anniversary else "short", False, False)


# ---------------------------------------------------------------------------
# Canonical Data Models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Lot1099B:
    lot_id: str
    description: str
    symbol: str = ""
    cusip: str = ""
    date_acquired: str = ""
    date_sold: str = ""
    term: str = "unknown"                        # "short" | "long" | "unknown"
    basis_reported_to_irs: Optional[bool] = None # True (Box A/D), False (Box B/E), None (NEEDS_FACTS)
    reported_on_1099b: bool = True               # True (Box A/B/D/E), False (Box C/F)

    proceeds_cents: int = 0                      # Box 1d
    cost_basis_cents: Optional[int] = None       # Box 1e (None if blank/missing)
    wash_sale_cents: Optional[int] = None        # Box 1g (None if blank; >=0 cents)
    market_discount_cents: Optional[int] = None  # Box 1f (None if blank; >=0 cents)
    other_adjustment_cents: int = 0              # Signed cents for other Form 8949 Col (g) adjustments
    adjustment_codes: Tuple[str, ...] = ()       # Canonical IRS Col (f) codes
    reported_gain_loss_cents: Optional[int] = None

    # Box 2–7 & special statutory disqualifiers
    is_ordinary: bool = False
    is_collectible_28pct: bool = False
    is_qof: bool = False
    is_qsbs_1202: bool = False
    gross_proceeds_reported: bool = False        # Box 6 Gross (not net)
    loss_not_allowed_box7: bool = False          # Box 7 Loss not allowed based on Box 1d (Code L)
    is_section_1256: bool = False
    is_digital_asset_1099da: bool = False
    is_partial_principal_payment: bool = False
    sec_1278b_election: Optional[bool] = None
    holding_period_tacked: bool = False          # Explicitly confirmed IRC § 1223(3) / § 1223(1) tacking
    supplemental_basis_cents: Optional[int] = None
    federal_tax_withheld_cents: int = 0          # Box 4

    # Audit lineage (PII-safe)
    source_file: str = ""
    source_row: int = 0
    source_page: Optional[int] = None
    broker_section: str = ""
    payer_name: str = ""
    payer_ein: str = ""
    account_masked: str = ""
    parse_warnings: Tuple[str, ...] = ()


@dataclass(frozen=True)
class ClassifiedLot1099B:
    lot: Lot1099B
    bucket: str                                  # One of BUCKET_ORDER
    form_8949_box: str                           # "A".."F" or "" for unclassified exceptions
    resolved_term: str                           # "short" | "long" | "unknown"
    final_adjustment_codes: Tuple[str, ...]
    wash_sale_col_g_cents: int
    market_discount_col_g_cents: int
    box7_col_g_cents: int
    supplemental_basis_col_g_cents: int
    other_adjustment_col_g_cents: int
    total_adjustment_cents: int
    sched_b_ordinary_interest_cents: int         # IRC § 1276(a)(1) pickup -> Schedule B / 1040 L2b
    form_8949_gain_loss_cents: Optional[int]
    exception_reasons: Tuple[str, ...] = ()
    advisory_flags: Tuple[str, ...] = ()
    remediation_note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        l = self.lot
        return {
            "lot_id": l.lot_id,
            "bucket": self.bucket,
            "form_8949_box": self.form_8949_box,
            "resolved_term": self.resolved_term,
            "description": l.description,
            "symbol": l.symbol,
            "cusip": l.cusip,
            "date_acquired": l.date_acquired,
            "date_sold": l.date_sold,
            "basis_reported_to_irs": l.basis_reported_to_irs,
            "reported_on_1099b": l.reported_on_1099b,
            "proceeds_cents": l.proceeds_cents,
            "proceeds_formatted": _fmt_cents(l.proceeds_cents),
            "cost_basis_cents": l.cost_basis_cents,
            "cost_basis_formatted": _fmt_cents(l.cost_basis_cents) if l.cost_basis_cents is not None else "MISSING",
            "adjustment_codes": "".join(self.final_adjustment_codes),
            "adjustment_codes_list": list(self.final_adjustment_codes),
            "wash_sale_col_g_cents": self.wash_sale_col_g_cents,
            "market_discount_col_g_cents": self.market_discount_col_g_cents,
            "box7_col_g_cents": self.box7_col_g_cents,
            "supplemental_basis_col_g_cents": self.supplemental_basis_col_g_cents,
            "other_adjustment_col_g_cents": self.other_adjustment_col_g_cents,
            "total_adjustment_cents": self.total_adjustment_cents,
            "total_adjustment_formatted": _fmt_cents(self.total_adjustment_cents),
            "form_8949_gain_loss_cents": self.form_8949_gain_loss_cents,
            "form_8949_gain_loss_formatted": (
                _fmt_cents(self.form_8949_gain_loss_cents)
                if self.form_8949_gain_loss_cents is not None
                else "N/A"
            ),
            "sched_b_ordinary_interest_cents": self.sched_b_ordinary_interest_cents,
            "federal_tax_withheld_cents": l.federal_tax_withheld_cents,
            "is_collectible_28pct": l.is_collectible_28pct,
            "reported_gain_loss_cents": l.reported_gain_loss_cents,
            "exception_reasons": list(self.exception_reasons),
            "advisory_flags": list(self.advisory_flags),
            "remediation_note": self.remediation_note,
            "source_file": l.source_file,
            "source_row": l.source_row,
            "source_page": l.source_page,
            "broker_section": l.broker_section,
            "payer_name": l.payer_name,
            "payer_ein": l.payer_ein,
            "account_masked": l.account_masked,
        }


@dataclass(frozen=True)
class BrokerSummaryTotals:
    """Broker-reported 1099-B summary totals for Level 3 statement-to-detail tie-out."""
    by_box: Dict[str, Dict[str, int]] = field(default_factory=dict)
    grand_total: Optional[Dict[str, int]] = None
    source: str = ""  # "summary_json" | "inline_csv_subtotals" | "pdf_summary_table"


def _normalize_codes(raw: Any) -> Tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, (list, tuple, set)):
        tokens = [str(x).strip().upper() for x in raw if str(x).strip()]
    else:
        s = str(raw).strip().upper()
        if not s or s in ("NONE", "N/A", "-", "--"):
            return ()
        # Handle comma/space separated ("W, B") OR IRS concatenated form ("WB")
        if "," in s or " " in s or ";" in s:
            tokens = [t for t in re.split(r"[,;\s]+", s) if t]
        elif all(ch in CANONICAL_8949_CODES for ch in s):
            tokens = list(s)
        else:
            tokens = [s]
    seen: List[str] = []
    for tok in tokens:
        if tok not in seen:
            seen.append(tok)
    return tuple(sorted(seen))


def _coerce_opt_bool(raw: Any) -> Optional[bool]:
    if raw is None:
        return None
    if isinstance(raw, bool):
        return raw
    s = str(raw).strip().lower()
    if s in ("", "none", "null", "unknown", "n/a", "na", "-", "--"):
        return None
    if s in ("true", "t", "yes", "y", "1", "covered", "reported", "basis reported", "box a", "box d", "a", "d"):
        return True
    if s in (
        "false", "f", "no", "n", "0", "noncovered", "non-covered", "uncovered",
        "not reported", "basis not reported", "box b", "box e", "b", "e",
    ):
        return False
    return None


def _coerce_term(raw: Any) -> str:
    if raw is None:
        return "unknown"
    s = str(raw).strip().lower()
    if not s or s in ("unknown", "various", "undetermined", "n/a", "na", "-", "--"):
        return "unknown"
    if s in ("s", "st", "short", "short-term", "short term", "a", "b", "c", "box a", "box b", "box c"):
        return "short"
    if s in ("l", "lt", "long", "long-term", "long term", "d", "e", "f", "box d", "box e", "box f"):
        return "long"
    if "short" in s and "long" not in s:
        return "short"
    if "long" in s and "short" not in s:
        return "long"
    return "unknown"


def _box_implies_term_and_basis(raw_box: Any) -> Tuple[str, Optional[bool], Optional[bool]]:
    """Map an explicit Form 8949 Box ('A'..'F') to `(term, basis_reported, reported_on_1099b)`."""
    s = str(raw_box or "").strip().upper()
    s = re.sub(r"^(?:BOX|PART\s*[I12]+\s*BOX)\s*", "", s).strip()
    mapping: Dict[str, Tuple[str, Optional[bool], Optional[bool]]] = {
        "A": ("short", True, True),
        "B": ("short", False, True),
        "C": ("short", False, False),
        "D": ("long", True, True),
        "E": ("long", False, True),
        "F": ("long", False, False),
    }
    return mapping.get(s, ("unknown", None, None))


def _money_field_from_dict(
    d: Dict[str, Any],
    cents_key: str,
    dollar_keys: Sequence[str],
    *,
    allow_blank: bool,
    warnings: List[str],
    field_label: str,
) -> Optional[int]:
    if cents_key in d and d[cents_key] is not None and d[cents_key] != "":
        val = d[cents_key]
        if isinstance(val, bool) or not isinstance(val, int):
            raise ValueError(f"{cents_key} must be an integer number of cents, got {val!r}")
        return int(val)
    for k in dollar_keys:
        if k in d and d[k] is not None and str(d[k]).strip() != "":
            cents, subcent, err = parse_exact_cents(d[k], allow_blank=allow_blank)
            if err:
                raise ValueError(f"Invalid {field_label} ({k}={d[k]!r}): {err}")
            if subcent:
                warnings.append(f"SUBCENT_ROUNDED:{field_label}")
            return cents
    if allow_blank:
        return None
    raise ValueError(f"Missing required monetary field '{cents_key}' or {dollar_keys[0]!r}")


def lot_from_dict(d: Dict[str, Any], *, idx: int = 1, default_source: str = "json_input") -> Lot1099B:
    """Build a canonical `Lot1099B` from a structured JSON/dict record (e.g. Claude MCP call)."""
    if not isinstance(d, dict):
        raise ValueError(f"Lot #{idx} must be a JSON object.")

    warnings: List[str] = []
    box_term, box_basis, box_1099b = _box_implies_term_and_basis(
        d.get("form_8949_box") or d.get("box") or d.get("category")
    )

    term = _coerce_term(d.get("term") or d.get("holding_period"))
    if term == "unknown" and box_term != "unknown":
        term = box_term

    basis_rep = _coerce_opt_bool(
        d.get("basis_reported_to_irs")
        if "basis_reported_to_irs" in d
        else (d.get("basis_reported") if "basis_reported" in d else d.get("covered"))
    )
    if basis_rep is None and box_basis is not None:
        basis_rep = box_basis

    rep_1099b_raw = _coerce_opt_bool(d.get("reported_on_1099b"))
    if rep_1099b_raw is not None:
        reported_on_1099b = rep_1099b_raw
    elif box_1099b is not None:
        reported_on_1099b = box_1099b
    else:
        reported_on_1099b = True

    proceeds = _money_field_from_dict(
        d, "proceeds_cents", ("proceeds", "box_1d"), allow_blank=False, warnings=warnings, field_label="proceeds"
    )
    assert proceeds is not None

    cost_basis = _money_field_from_dict(
        d, "cost_basis_cents", ("cost_basis", "basis", "box_1e"), allow_blank=True, warnings=warnings, field_label="cost_basis"
    )
    wash_sale = _money_field_from_dict(
        d, "wash_sale_cents", ("wash_sale", "wash_sale_disallowed", "box_1g"), allow_blank=True, warnings=warnings, field_label="wash_sale"
    )
    market_discount = _money_field_from_dict(
        d, "market_discount_cents", ("market_discount", "accrued_market_discount", "box_1f"), allow_blank=True, warnings=warnings, field_label="market_discount"
    )
    other_adj = _money_field_from_dict(
        d, "other_adjustment_cents", ("other_adjustment", "adjustment", "col_g_other"), allow_blank=True, warnings=warnings, field_label="other_adjustment"
    ) or 0
    reported_gl = _money_field_from_dict(
        d, "reported_gain_loss_cents", ("reported_gain_loss", "gain_loss", "realized_gain_loss"), allow_blank=True, warnings=warnings, field_label="reported_gain_loss"
    )
    supp_basis = _money_field_from_dict(
        d, "supplemental_basis_cents", ("supplemental_basis", "adjusted_cost_basis"), allow_blank=True, warnings=warnings, field_label="supplemental_basis"
    )
    fed_wh = _money_field_from_dict(
        d, "federal_tax_withheld_cents", ("federal_tax_withheld", "box_4"), allow_blank=True, warnings=warnings, field_label="federal_tax_withheld"
    ) or 0

    codes = _normalize_codes(d.get("adjustment_codes") or d.get("adjustment_code") or d.get("col_f"))
    cusip_clean = str(d.get("cusip") or "").strip().upper()
    desc_clean = scrub_pii_text(d.get("description") or d.get("security") or d.get("symbol") or f"Lot {idx}")

    payer_ein_raw = str(d.get("payer_ein") or "").strip()
    m_ein = _EIN_RE.search(payer_ein_raw)
    payer_ein = m_ein.group(0) if m_ein else ""

    return Lot1099B(
        lot_id=str(d.get("lot_id") or f"row-{idx:04d}"),
        description=desc_clean,
        symbol=str(d.get("symbol") or "").strip().upper(),
        cusip=cusip_clean,
        date_acquired=parse_1099b_date(d.get("date_acquired") or d.get("box_1b") or ""),
        date_sold=parse_1099b_date(d.get("date_sold") or d.get("box_1c") or ""),
        term=term,
        basis_reported_to_irs=basis_rep,
        reported_on_1099b=reported_on_1099b,
        proceeds_cents=proceeds,
        cost_basis_cents=cost_basis,
        wash_sale_cents=wash_sale,
        market_discount_cents=market_discount,
        other_adjustment_cents=other_adj,
        adjustment_codes=codes,
        reported_gain_loss_cents=reported_gl,
        is_ordinary=bool(_coerce_opt_bool(d.get("is_ordinary")) or False),
        is_collectible_28pct=bool(_coerce_opt_bool(d.get("is_collectible_28pct") or d.get("is_collectible")) or False),
        is_qof=bool(_coerce_opt_bool(d.get("is_qof")) or False),
        is_qsbs_1202=bool(_coerce_opt_bool(d.get("is_qsbs_1202") or d.get("is_qsbs")) or False),
        gross_proceeds_reported=bool(_coerce_opt_bool(d.get("gross_proceeds_reported") or d.get("box_6_gross")) or False),
        loss_not_allowed_box7=bool(_coerce_opt_bool(d.get("loss_not_allowed_box7") or d.get("box_7")) or False),
        is_section_1256=bool(_coerce_opt_bool(d.get("is_section_1256")) or False),
        is_digital_asset_1099da=bool(_coerce_opt_bool(d.get("is_digital_asset_1099da") or d.get("is_1099da")) or False),
        is_partial_principal_payment=bool(_coerce_opt_bool(d.get("is_partial_principal_payment")) or False),
        sec_1278b_election=_coerce_opt_bool(d.get("sec_1278b_election")),
        holding_period_tacked=bool(
            _coerce_opt_bool(d.get("holding_period_tacked") if "holding_period_tacked" in d else d.get("wash_sale_tacked"))
            or False
        ),
        supplemental_basis_cents=supp_basis,
        federal_tax_withheld_cents=fed_wh,
        source_file=sanitize_source_file(d.get("source_file") or default_source),
        source_row=int(d.get("source_row") or idx),
        source_page=int(d["source_page"]) if d.get("source_page") is not None else None,
        broker_section=scrub_pii_text(d.get("broker_section") or ""),
        payer_name=scrub_pii_text(d.get("payer_name") or ""),
        payer_ein=payer_ein,
        account_masked=mask_account_number(d.get("account_masked") or d.get("account_number") or d.get("account")),
        parse_warnings=tuple(warnings),
    )


def broker_summary_from_dict(d: Optional[Dict[str, Any]], *, source: str = "summary_json") -> Optional[BrokerSummaryTotals]:
    """Normalize a broker summary dict (supporting either *_cents or dollar amounts)."""
    if not d:
        return None
    if not isinstance(d, dict):
        raise ValueError("broker_summary must be a JSON object.")

    def _norm_totals_block(block: Dict[str, Any]) -> Dict[str, int]:
        out: Dict[str, int] = {}
        w: List[str] = []
        if "lot_count" in block and block["lot_count"] is not None:
            out["lot_count"] = int(block["lot_count"])
        for ckey, dkeys in (
            ("proceeds_cents", ("proceeds",)),
            ("cost_basis_cents", ("cost_basis", "basis")),
            ("wash_sale_cents", ("wash_sale", "wash_sale_disallowed")),
            ("market_discount_cents", ("market_discount",)),
            ("net_gain_loss_cents", ("net_gain_loss", "gain_loss")),
        ):
            val = _money_field_from_dict(block, ckey, dkeys, allow_blank=True, warnings=w, field_label=ckey)
            if val is not None:
                out[ckey] = val
        return out

    by_box: Dict[str, Dict[str, int]] = {}
    raw_by_box = d.get("by_box")
    if isinstance(raw_by_box, dict):
        for k, v in raw_by_box.items():
            box_k = str(k).strip().upper().replace("BOX ", "").strip()
            if box_k in ("A", "B", "C", "D", "E", "F") and isinstance(v, dict):
                blk = _norm_totals_block(v)
                if blk:
                    by_box[box_k] = blk
    # Also allow top-level keys "A".."F" for convenience
    for k in ("A", "B", "C", "D", "E", "F"):
        if k in d and isinstance(d[k], dict) and k not in by_box:
            blk = _norm_totals_block(d[k])
            if blk:
                by_box[k] = blk

    grand_total: Optional[Dict[str, int]] = None
    if isinstance(d.get("grand_total"), dict):
        grand_total = _norm_totals_block(d["grand_total"]) or None
    elif not by_box:
        # Flat summary dict directly representing grand_total
        flat = _norm_totals_block(d)
        if flat:
            grand_total = flat

    if not by_box and not grand_total:
        return None
    return BrokerSummaryTotals(by_box=by_box, grand_total=grand_total, source=source)


# ---------------------------------------------------------------------------
# Deterministic IRS Form 8949 / Schedule D Classifier
# ---------------------------------------------------------------------------

_REMEDIATION_HINTS: Dict[str, str] = {
    "OUT_OF_TAX_YEAR": "Date sold is outside the target tax year; verify whether this row belongs on a prior/subsequent return.",
    "SHORT_SALE_OR_DATE_INVERSION": "Date acquired is after date sold; verify short-sale closing rules (Treas. Reg. § 1.1233-1) or broker date column mapping.",
    "SECTION_1256_FORM_6781": "Section 1256 contract; report 60/40 split on Form 6781 rather than Form 8949.",
    "ORDINARY_GAIN_LOSS": "Form 1099-B Box 2 Ordinary checked; report as ordinary gain/loss (Form 4797 / Schedule 1), not Schedule D capital gain.",
    "QOF_FORM_8997_REQUIRED": "Box 3 QOF checked; verify Code Z/Y and complete Form 8997.",
    "DIGITAL_ASSET_1099DA": "Form 1099-DA digital asset transaction (TY2025+ Form 8949 Boxes G-L); segregate from equity 1099-B Boxes A-F.",
    "MISSING_TERM": "Holding period (short vs. long) is missing or 'Various' without a broker term section; confirm term from official 1099-B.",
    "MISSING_BASIS_REPORTED_FLAG": "Unknown whether cost basis was reported to the IRS (Box A/D vs. B/E); verify official 1099-B section header.",
    "NONCOVERED_MISSING_BASIS": "Cost basis is blank/missing; obtain taxpayer purchase records before reporting (never silently assume $0.00 basis).",
    "ZERO_COST_BASIS_REVIEW": "Cost basis is $0.00 with positive proceeds; check for RSU/ESPP supplemental basis (Code B) or confirm genuine $0 basis (e.g. expired short option).",
    "NEGATIVE_PROCEEDS_REVIEW": "Proceeds are negative (Box 1d < $0); disqualified from Schedule D Line 1a/8a — review closing option/forward treatment.",
    "GROSS_PROCEEDS_BOX6_REVIEW": "Box 6 indicates gross proceeds (not net of commissions); confirm selling expenses and enter Code E on Form 8949 if applicable.",
    "MARKET_DISCOUNT_AMBIGUOUS": "Accrued market discount with partial principal payment or § 1278(b) election requires manual IRS Form 8949 Market Discount Worksheet review.",
    "ROW_MATH_MISMATCH": "Proceeds - Basis + Adjustment does not equal broker-reported gain/loss; inspect raw statement line for sign inversion or missing fees.",
    "TERM_DATE_CONFLICT_REVIEW": "Broker/extracted term disagrees with holding period dates (Rev. Rul. 66-7); verify extraction accuracy or set holding_period_tacked=True if confirmed IRC § 1223(3) wash-sale tacking / IRC § 1223(1) carryover holding period.",
}


def classify_lot(lot: Lot1099B, *, tax_year: Optional[int] = None) -> ClassifiedLot1099B:
    """
    Deterministically route a single `Lot1099B` into exactly one mutually exclusive bucket
    (`sched_d_1a`, `sched_d_8a`, `f8949_A`..`f8949_F`, or `exceptions`).
    """
    exceptions: List[str] = []
    advisories: List[str] = list(lot.parse_warnings)

    # 1. Tax-year period check
    if tax_year is not None:
        sold_d = _parse_iso_date(lot.date_sold)
        if sold_d is not None and sold_d.year != int(tax_year):
            exceptions.append("OUT_OF_TAX_YEAR")

    # 2. Term resolution (explicit broker term takes precedence over date math for IRC § 1223(3) tacking)
    date_term, is_inherited_lt, is_inverted = classify_holding_period(lot.date_acquired, lot.date_sold)
    if is_inverted:
        exceptions.append("SHORT_SALE_OR_DATE_INVERSION")

    resolved_term = lot.term if lot.term in ("short", "long") else "unknown"
    if resolved_term != "unknown":
        if date_term in ("short", "long") and date_term != resolved_term:
            if lot.holding_period_tacked:
                advisories.append(
                    f"HOLDING_PERIOD_TACKED_CONFIRMED:broker={resolved_term},dates={date_term} (IRC § 1223(3) confirmed)"
                )
            else:
                exceptions.append("TERM_DATE_CONFLICT_REVIEW")
                advisories.append(
                    f"TERM_DATE_CONFLICT:broker={resolved_term},dates={date_term} (verify extraction or set holding_period_tacked=True)"
                )
    else:
        if date_term in ("short", "long"):
            resolved_term = date_term
            advisories.append("TERM_INFERRED_INHERITED" if is_inherited_lt else "TERM_INFERRED_FROM_DATES")

    # 3. Hard separate-form exclusions & NEEDS_FACTS refusals
    if lot.is_section_1256:
        exceptions.append("SECTION_1256_FORM_6781")
    if lot.is_ordinary:
        exceptions.append("ORDINARY_GAIN_LOSS")
    if lot.is_qof:
        exceptions.append("QOF_FORM_8997_REQUIRED")
    if lot.is_digital_asset_1099da:
        exceptions.append("DIGITAL_ASSET_1099DA")
    if resolved_term == "unknown":
        exceptions.append("MISSING_TERM")
    if lot.reported_on_1099b and lot.basis_reported_to_irs is None:
        exceptions.append("MISSING_BASIS_REPORTED_FLAG")
    if lot.cost_basis_cents is None:
        exceptions.append("NONCOVERED_MISSING_BASIS")

    has_explicit_basis_override = (
        ("B" in lot.adjustment_codes)
        or (lot.supplemental_basis_cents is not None and lot.supplemental_basis_cents != lot.cost_basis_cents)
    )
    if lot.cost_basis_cents == 0 and lot.proceeds_cents > 0 and not has_explicit_basis_override:
        exceptions.append("ZERO_COST_BASIS_REVIEW")

    if lot.proceeds_cents < 0:
        exceptions.append("NEGATIVE_PROCEEDS_REVIEW")

    if lot.gross_proceeds_reported and "E" not in lot.adjustment_codes:
        exceptions.append("GROSS_PROCEEDS_BOX6_REVIEW")

    if (lot.market_discount_cents or 0) > 0 and (
        lot.is_partial_principal_payment or lot.sec_1278b_election is True
    ):
        exceptions.append("MARKET_DISCOUNT_AMBIGUOUS")

    # 4. Compute exact Form 8949 Col (f) & Col (g) adjustments (even for exceptions where computable)
    codes_set = set(lot.adjustment_codes)

    wash_col_g = 0
    if lot.wash_sale_cents is not None and lot.wash_sale_cents != 0:
        wash_col_g = abs(int(lot.wash_sale_cents))
        if "W" not in codes_set:
            codes_set.add("W")
            advisories.append("INFERRED_CODE_W")

    md_col_g = 0
    sched_b_pickup = 0
    if lot.market_discount_cents is not None and lot.market_discount_cents != 0:
        md_abs = abs(int(lot.market_discount_cents))
        if lot.cost_basis_cents is not None and "MARKET_DISCOUNT_AMBIGUOUS" not in exceptions:
            raw_gain = lot.proceeds_cents - lot.cost_basis_cents
            # Exact IRC § 1276(a)(1) & IRS Form 8949 Accrued Market Discount Worksheet:
            if raw_gain <= 0:
                md_col_g = 0
                sched_b_pickup = 0
                advisories.append("MARKET_DISCOUNT_LOSS_CAPPED_ZERO")
            else:
                recognized_md = min(raw_gain, md_abs)
                md_col_g = -recognized_md
                sched_b_pickup = recognized_md
                if "D" not in codes_set:
                    codes_set.add("D")
                    advisories.append("INFERRED_CODE_D")
                if recognized_md < md_abs:
                    advisories.append("MARKET_DISCOUNT_GAIN_CAPPED")
        else:
            if "D" not in codes_set:
                codes_set.add("D")

    box7_col_g = 0
    if lot.loss_not_allowed_box7:
        if "L" not in codes_set:
            codes_set.add("L")
            advisories.append("INFERRED_CODE_L")
        if lot.cost_basis_cents is not None:
            raw_gl = lot.proceeds_cents - lot.cost_basis_cents
            if raw_gl < 0:
                box7_col_g = abs(raw_gl)

    supp_col_g = 0
    if (
        lot.supplemental_basis_cents is not None
        and lot.cost_basis_cents is not None
        and lot.supplemental_basis_cents != lot.cost_basis_cents
    ):
        # Keep IRS Box 1e in Col (e); apply Code B adjustment = Box1e - SupplementalBasis
        supp_col_g = lot.cost_basis_cents - lot.supplemental_basis_cents
        if "B" not in codes_set:
            codes_set.add("B")
            advisories.append("SUPPLEMENTAL_BASIS_CODE_B")

    if lot.is_qsbs_1202 and "Q" not in codes_set:
        codes_set.add("Q")

    other_col_g = int(lot.other_adjustment_cents)
    total_adj = wash_col_g + md_col_g + box7_col_g + supp_col_g + other_col_g

    f8949_gl: Optional[int] = None
    if lot.cost_basis_cents is not None:
        f8949_gl = lot.proceeds_cents - lot.cost_basis_cents + total_adj

    # 5. Level 1 Row-Level Mathematical Identity Verification
    if lot.cost_basis_cents is not None and lot.reported_gain_loss_cents is not None:
        raw_gl = lot.proceeds_cents - lot.cost_basis_cents
        broker_wash_gl = raw_gl + wash_col_g
        acceptable_gl = {raw_gl, broker_wash_gl, f8949_gl}
        if lot.reported_gain_loss_cents not in acceptable_gl:
            exceptions.append("ROW_MATH_MISMATCH")
            advisories.append(
                f"ROW_MATH_DETAIL:reported={_fmt_cents(lot.reported_gain_loss_cents)},"
                f"computed_8949={_fmt_cents(f8949_gl or 0)},broker_wash={_fmt_cents(broker_wash_gl)}"
            )

    final_codes = tuple(sorted(codes_set))

    # Deduplicate exceptions preserving order
    dedup_exc: List[str] = []
    for e in exceptions:
        if e not in dedup_exc:
            dedup_exc.append(e)

    if dedup_exc:
        remediation = " | ".join(_REMEDIATION_HINTS.get(e, e) for e in dedup_exc)
        # Keep box hint if known for audit visibility, else ""
        box_hint = ""
        if resolved_term == "short":
            box_hint = "C" if not lot.reported_on_1099b else ("A" if lot.basis_reported_to_irs is True else ("B" if lot.basis_reported_to_irs is False else ""))
        elif resolved_term == "long":
            box_hint = "F" if not lot.reported_on_1099b else ("D" if lot.basis_reported_to_irs is True else ("E" if lot.basis_reported_to_irs is False else ""))
        return ClassifiedLot1099B(
            lot=lot,
            bucket="exceptions",
            form_8949_box=box_hint,
            resolved_term=resolved_term,
            final_adjustment_codes=final_codes,
            wash_sale_col_g_cents=wash_col_g,
            market_discount_col_g_cents=md_col_g,
            box7_col_g_cents=box7_col_g,
            supplemental_basis_col_g_cents=supp_col_g,
            other_adjustment_col_g_cents=other_col_g,
            total_adjustment_cents=total_adj,
            sched_b_ordinary_interest_cents=0,  # Never claim Sched B pickup on an unresolved exception!
            form_8949_gain_loss_cents=f8949_gl,
            exception_reasons=tuple(dedup_exc),
            advisory_flags=tuple(advisories),
            remediation_note=remediation,
        )

    # 6. Assign Mutually Exclusive Schedule D vs. Form 8949 Bucket
    has_adj_or_special = (
        (total_adj != 0)
        or (len(final_codes) > 0)
        or lot.is_collectible_28pct
        or lot.is_qsbs_1202
    )

    if resolved_term == "short":
        if not lot.reported_on_1099b:
            bucket, box = "f8949_C", "C"
        elif lot.basis_reported_to_irs is True:
            bucket, box = ("f8949_A", "A") if has_adj_or_special else ("sched_d_1a", "A")
        else:
            bucket, box = "f8949_B", "B"
    else:  # resolved_term == "long"
        if not lot.reported_on_1099b:
            bucket, box = "f8949_F", "F"
        elif lot.basis_reported_to_irs is True:
            bucket, box = ("f8949_D", "D") if has_adj_or_special else ("sched_d_8a", "D")
        else:
            bucket, box = "f8949_E", "E"

    return ClassifiedLot1099B(
        lot=lot,
        bucket=bucket,
        form_8949_box=box,
        resolved_term=resolved_term,
        final_adjustment_codes=final_codes,
        wash_sale_col_g_cents=wash_col_g,
        market_discount_col_g_cents=md_col_g,
        box7_col_g_cents=box7_col_g,
        supplemental_basis_col_g_cents=supp_col_g,
        other_adjustment_col_g_cents=other_col_g,
        total_adjustment_cents=total_adj,
        sched_b_ordinary_interest_cents=sched_b_pickup,
        form_8949_gain_loss_cents=f8949_gl,
        exception_reasons=(),
        advisory_flags=tuple(advisories),
        remediation_note="",
    )


# ---------------------------------------------------------------------------
# Aggregation & 3-Level Exact Tie-Out Engine
# ---------------------------------------------------------------------------


def _aggregate_classified(items: Sequence[ClassifiedLot1099B]) -> Dict[str, Any]:
    proceeds = sum(c.lot.proceeds_cents for c in items)
    basis_known = [c.lot.cost_basis_cents for c in items if c.lot.cost_basis_cents is not None]
    basis_sum = sum(basis_known)
    missing_basis_count = len(items) - len(basis_known)
    wash_sum = sum(c.wash_sale_col_g_cents for c in items)
    md_sum = sum(c.market_discount_col_g_cents for c in items)
    total_adj = sum(c.total_adjustment_cents for c in items)
    gl_known = [c.form_8949_gain_loss_cents for c in items if c.form_8949_gain_loss_cents is not None]
    gl_sum = sum(gl_known)
    sched_b_md = sum(c.sched_b_ordinary_interest_cents for c in items)
    fed_wh = sum(c.lot.federal_tax_withheld_cents for c in items)
    return {
        "lot_count": len(items),
        "missing_basis_count": missing_basis_count,
        "proceeds_cents": proceeds,
        "proceeds_formatted": _fmt_cents(proceeds),
        "cost_basis_cents": basis_sum,
        "cost_basis_formatted": _fmt_cents(basis_sum),
        "wash_sale_cents": wash_sum,
        "wash_sale_formatted": _fmt_cents(wash_sum),
        "market_discount_col_g_cents": md_sum,
        "total_adjustment_cents": total_adj,
        "total_adjustment_formatted": _fmt_cents(total_adj),
        "net_gain_loss_cents": gl_sum,
        "net_gain_loss_formatted": _fmt_cents(gl_sum),
        "sched_b_ordinary_interest_cents": sched_b_md,
        "federal_tax_withheld_cents": fed_wh,
    }


def _compare_summary_block(
    label: str,
    computed: Dict[str, Any],
    expected: Dict[str, int],
) -> Dict[str, Any]:
    """Compare one computed summary block against broker summary totals."""
    lot_count = int(computed["lot_count"])
    count_expected = expected.get("lot_count")
    count_matches = (count_expected is None) or (int(count_expected) == lot_count)

    # Max per-lot half-cent rounding drift is ceil(lot_count / 2) cents
    max_rounding_cents = (lot_count + 1) // 2

    checks: Dict[str, Dict[str, Any]] = {}
    block_status = "TIED_EXACT"

    if count_expected is not None and int(count_expected) != lot_count:
        checks["lot_count"] = {
            "computed": lot_count,
            "expected": int(count_expected),
            "variance": lot_count - int(count_expected),
            "status": "UNTIED_VARIANCE",
        }
        block_status = "UNTIED_VARIANCE"

    for col in ("proceeds_cents", "cost_basis_cents", "wash_sale_cents", "net_gain_loss_cents"):
        if col not in expected:
            continue
        comp_v = int(computed[col])
        exp_v = int(expected[col])
        var = comp_v - exp_v
        if var == 0:
            st = "TIED_EXACT"
        else:
            is_whole_dollar_summary = (exp_v % 100 == 0) and abs(var) < 100
            within_per_lot_rounding = count_matches and (abs(var) <= max_rounding_cents)
            if within_per_lot_rounding or (count_matches and is_whole_dollar_summary):
                st = "TIED_WITH_ROUNDING_WARNING"
                if block_status == "TIED_EXACT":
                    block_status = "TIED_WITH_ROUNDING_WARNING"
            else:
                st = "UNTIED_VARIANCE"
                block_status = "UNTIED_VARIANCE"
        checks[col] = {
            "computed_cents": comp_v,
            "computed_formatted": _fmt_cents(comp_v),
            "expected_cents": exp_v,
            "expected_formatted": _fmt_cents(exp_v),
            "variance_cents": var,
            "variance_formatted": _fmt_cents(var),
            "status": st,
        }

    return {
        "section": label,
        "status": block_status,
        "lot_count_computed": lot_count,
        "lot_count_expected": count_expected,
        "max_rounding_bound_cents": max_rounding_cents,
        "columns": checks,
    }


def split_1099b_lots(
    lots: Sequence[Lot1099B],
    *,
    tax_year: Optional[int] = None,
    broker_summary: Optional[BrokerSummaryTotals] = None,
    source_trust: str = "OFFICIAL_1099B",
    broker_preset: str = "generic",
    input_sha256: str = "",
    parser_warnings: Sequence[str] = (),
) -> Dict[str, Any]:
    """
    Classify a sequence of `Lot1099B` records into Schedule D Lines 1a/8a vs. Form 8949
    Boxes A–F vs. Exceptions, run all 3 tie-out levels, and return a complete deterministic
    result dict with `derivation_hash`.
    """
    classified: List[ClassifiedLot1099B] = [classify_lot(l, tax_year=tax_year) for l in lots]

    buckets: Dict[str, List[ClassifiedLot1099B]] = {k: [] for k in BUCKET_ORDER}
    for item in classified:
        buckets[item.bucket].append(item)

    bucket_summaries: Dict[str, Dict[str, Any]] = {
        k: _aggregate_classified(buckets[k]) for k in BUCKET_ORDER
    }

    # --- Level 2: Partition Conservation Check (Hard $0.00 Invariant) ---
    all_totals = _aggregate_classified(classified)
    sum_bucket_counts = sum(bucket_summaries[k]["lot_count"] for k in BUCKET_ORDER)
    sum_bucket_proceeds = sum(bucket_summaries[k]["proceeds_cents"] for k in BUCKET_ORDER)
    sum_bucket_basis = sum(bucket_summaries[k]["cost_basis_cents"] for k in BUCKET_ORDER)
    sum_bucket_wash = sum(bucket_summaries[k]["wash_sale_cents"] for k in BUCKET_ORDER)
    sum_bucket_adj = sum(bucket_summaries[k]["total_adjustment_cents"] for k in BUCKET_ORDER)
    sum_bucket_gl = sum(bucket_summaries[k]["net_gain_loss_cents"] for k in BUCKET_ORDER)

    level2_variances = {
        "lot_count": sum_bucket_counts - all_totals["lot_count"],
        "proceeds_cents": sum_bucket_proceeds - all_totals["proceeds_cents"],
        "cost_basis_cents": sum_bucket_basis - all_totals["cost_basis_cents"],
        "wash_sale_cents": sum_bucket_wash - all_totals["wash_sale_cents"],
        "total_adjustment_cents": sum_bucket_adj - all_totals["total_adjustment_cents"],
        "net_gain_loss_cents": sum_bucket_gl - all_totals["net_gain_loss_cents"],
    }
    if any(v != 0 for v in level2_variances.values()):
        raise AssertionError(f"Level 2 partition conservation failed: {level2_variances}")

    # --- Code M (Exception 2) Combined Box Roll-up (A = 1a + 8949_A, D = 8a + 8949_D, etc.) ---
    combined_by_box: Dict[str, Dict[str, Any]] = {}
    for box_code in ("A", "B", "C", "D", "E", "F"):
        box_items = [c for c in classified if c.bucket != "exceptions" and c.form_8949_box == box_code]
        # For Level 3 tie-out against broker summary, include exceptions that have that known box hint
        box_items_with_exc = [c for c in classified if c.form_8949_box == box_code]
        combined_by_box[box_code] = _aggregate_classified(box_items)
        combined_by_box[box_code]["with_exceptions_for_tieout"] = _aggregate_classified(box_items_with_exc)

    # --- Level 3: Broker Summary Reconciliation ---
    level3_checks: List[Dict[str, Any]] = []
    if broker_summary is None:
        level3_status = "NO_SUMMARY_PROVIDED"
    else:
        level3_status = "TIED_EXACT"
        for box_code, exp_block in sorted(broker_summary.by_box.items()):
            comp_block = combined_by_box[box_code]["with_exceptions_for_tieout"]
            res = _compare_summary_block(f"Box {box_code}", comp_block, exp_block)
            level3_checks.append(res)
            if res["status"] == "UNTIED_VARIANCE":
                level3_status = "UNTIED_VARIANCE"
            elif res["status"] == "TIED_WITH_ROUNDING_WARNING" and level3_status == "TIED_EXACT":
                level3_status = "TIED_WITH_ROUNDING_WARNING"
        if broker_summary.grand_total:
            res_gt = _compare_summary_block("Grand Total", all_totals, broker_summary.grand_total)
            level3_checks.append(res_gt)
            if res_gt["status"] == "UNTIED_VARIANCE":
                level3_status = "UNTIED_VARIANCE"
            elif res_gt["status"] == "TIED_WITH_ROUNDING_WARNING" and level3_status == "TIED_EXACT":
                level3_status = "TIED_WITH_ROUNDING_WARNING"

    # --- Tax Return Side-Schedule Pickups ---
    box4_wh_cents = sum(c.lot.federal_tax_withheld_cents for c in classified)
    sched_b_md_cents = sum(c.sched_b_ordinary_interest_cents for c in classified)
    collectible_items = [c for c in classified if c.bucket != "exceptions" and c.lot.is_collectible_28pct]
    collectibles_28pct = _aggregate_classified(collectible_items)

    # --- Warnings & Filing Readiness ---
    warnings: List[str] = list(parser_warnings)
    if source_trust == "UNOFFICIAL_GAIN_LOSS_CSV":
        warnings.append(
            "UNOFFICIAL_GAIN_LOSS_CSV_NOT_1099B: Realized Gain/Loss CSVs may omit Jan Year+1 wash sales, "
            "retroactive ROC/REIT basis adjustments, Box 1f/2/3/4/6/7, and RSU supplemental basis. "
            "Reconcile to official Form 1099-B summary totals before filing."
        )
    if len(classified) > MAX_XLSX_DETAIL_LOTS:
        warnings.append(
            f"LARGE_LOT_COUNT ({len(classified)} lots > {MAX_XLSX_DETAIL_LOTS}): "
            "Recommend --summary-only-xlsx + CSV splits to avoid oversized Excel XML."
        )
    if box4_wh_cents > 0:
        warnings.append(
            f"BOX4_FEDERAL_WITHHOLDING_DETECTED: {_fmt_cents(box4_wh_cents)} federal tax withheld -> report on Form 1040 Line 25b."
        )
    if sched_b_md_cents > 0:
        warnings.append(
            f"SCHEDULE_B_MARKET_DISCOUNT_PICKUP: {_fmt_cents(sched_b_md_cents)} ordinary interest income -> report on Schedule B / Form 1040 Line 2b."
        )
    if collectibles_28pct["lot_count"] > 0:
        warnings.append(
            f"COLLECTIBLES_28PCT_DETECTED: {collectibles_28pct['lot_count']} lot(s), net {collectibles_28pct['net_gain_loss_formatted']} -> Schedule D Line 18 (28% Rate Gain Worksheet)."
        )

    term_conflict_ids = [c.lot.lot_id for c in buckets["exceptions"] if "TERM_DATE_CONFLICT_REVIEW" in c.exception_reasons]
    if term_conflict_ids:
        sample = ", ".join(term_conflict_ids[:10]) + (f" (+{len(term_conflict_ids) - 10} more)" if len(term_conflict_ids) > 10 else "")
        warnings.append(
            f"TERM_DATE_CONFLICT_DETECTED: {len(term_conflict_ids)} lot(s) have broker term disagreeing with acquisition/sale dates "
            f"({sample}) -> routed to Exceptions (Tab 4); verify extraction or set holding_period_tacked=True for IRC § 1223(3) tacking."
        )

    tacked_ids = [
        c.lot.lot_id for c in classified
        if c.bucket != "exceptions" and any(f.startswith("HOLDING_PERIOD_TACKED_CONFIRMED") for f in c.advisory_flags)
    ]
    if tacked_ids:
        sample = ", ".join(tacked_ids[:10]) + (f" (+{len(tacked_ids) - 10} more)" if len(tacked_ids) > 10 else "")
        warnings.append(
            f"HOLDING_PERIOD_TACKED_CONFIRMED: {len(tacked_ids)} lot(s) kept broker term over date math via holding_period_tacked=True ({sample})."
        )

    subcent_ids = [
        c.lot.lot_id for c in classified
        if any(f.startswith("SUBCENT_ROUNDED") for f in c.advisory_flags)
    ]
    if subcent_ids:
        sample = ", ".join(subcent_ids[:10]) + (f" (+{len(subcent_ids) - 10} more)" if len(subcent_ids) > 10 else "")
        warnings.append(
            f"SUBCENT_VALUES_ROUNDED: {len(subcent_ids)} lot(s) contained sub-cent input decimals rounded HALF_UP to exact cents ({sample})."
        )

    level1_mismatch_count = sum(1 for c in buckets["exceptions"] if "ROW_MATH_MISMATCH" in c.exception_reasons)

    # Overall status
    if level3_status == "UNTIED_VARIANCE":
        overall_status = "FAILED_TIE_OUT"
    elif len(buckets["exceptions"]) > 0:
        overall_status = "NEEDS_CPA_REVIEW"
    elif source_trust == "UNOFFICIAL_GAIN_LOSS_CSV" and level3_status != "TIED_EXACT":
        overall_status = "DRAFT_UNOFFICIAL_UNTIED"
    elif level3_status == "TIED_WITH_ROUNDING_WARNING":
        overall_status = "TIED_WITH_ROUNDING_WARNING"
    elif level3_status == "NO_SUMMARY_PROVIDED":
        overall_status = "DRAFT_NO_BROKER_SUMMARY"
    else:
        overall_status = "READY_TIED_EXACT"

    # Extract distinct masked accounts & Payer info
    accounts = sorted({c.lot.account_masked for c in classified if c.lot.account_masked})
    payers = sorted({
        (c.lot.payer_name, c.lot.payer_ein)
        for c in classified
        if c.lot.payer_name or c.lot.payer_ein
    })

    # Clean up internal tie-out helper key from combined_by_box before serialization
    code_m_summary: Dict[str, Dict[str, Any]] = {}
    for b in ("A", "B", "C", "D", "E", "F"):
        blk = dict(combined_by_box[b])
        blk.pop("with_exceptions_for_tieout", None)
        code_m_summary[b] = blk

    sched_d_direct_lots = buckets["sched_d_1a"] + buckets["sched_d_8a"]
    form_8949_itemized_lots = (
        buckets["f8949_A"]
        + buckets["f8949_B"]
        + buckets["f8949_C"]
        + buckets["f8949_D"]
        + buckets["f8949_E"]
        + buckets["f8949_F"]
    )

    payload: Dict[str, Any] = {
        "schema_version": "1099b-split-v1",
        "overall_status": overall_status,
        "tax_year": tax_year,
        "broker_preset": broker_preset,
        "source_trust": source_trust,
        "input_sha256": input_sha256,
        "accounts_masked": accounts,
        "payers": [{"payer_name": n, "payer_ein": e} for n, e in payers],
        "totals": {
            "all_input_lots": all_totals,
            "sched_d_direct": _aggregate_classified(sched_d_direct_lots),
            "form_8949_itemized": _aggregate_classified(form_8949_itemized_lots),
            "exceptions": bucket_summaries["exceptions"],
            "by_bucket": bucket_summaries,
            "code_m_by_box": code_m_summary,
        },
        "pickups": {
            "box4_federal_tax_withheld_cents": box4_wh_cents,
            "box4_federal_tax_withheld_formatted": _fmt_cents(box4_wh_cents),
            "sched_b_ordinary_interest_cents": sched_b_md_cents,
            "sched_b_ordinary_interest_formatted": _fmt_cents(sched_b_md_cents),
            "collectibles_28pct": collectibles_28pct,
        },
        "tie_out": {
            "level1_row_math_mismatches": level1_mismatch_count,
            "level2_partition_conservation": {
                "status": "TIED_EXACT",
                "variances": level2_variances,
            },
            "level3_broker_summary": {
                "status": level3_status,
                "summary_source": broker_summary.source if broker_summary else "",
                "checks": level3_checks,
            },
        },
        "buckets": {
            k: [c.to_dict() for c in buckets[k]] for k in BUCKET_ORDER
        },
        "warnings": warnings,
        "statutory_citations": STATUTORY_CITATIONS,
        "scope_disclaimers": SCOPE_DISCLAIMERS,
    }

    canonical_json = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    payload["derivation_hash"] = hashlib.sha256(canonical_json).hexdigest()
    return payload


# ---------------------------------------------------------------------------
# Input Parsers: CSV, Pure-Stdlib XLSX (with Serial Dates), Legacy TXF v042
# ---------------------------------------------------------------------------

_HEADER_ALIASES: Dict[str, Tuple[str, ...]] = {
    "description": (
        "description", "description of property", "security", "security description",
        "asset", "investment", "name", "box 1a", "1a", "property description",
    ),
    "symbol": ("symbol", "ticker", "cusip/symbol"),
    "cusip": ("cusip", "cusip number", "cusip/isin"),
    "date_acquired": (
        "date acquired", "date_acquired", "acquired", "acquisition date", "open date",
        "opened date", "purchase date", "box 1b", "1b", "bought",
    ),
    "date_sold": (
        "date sold", "date_sold", "date sold or disposed", "sold", "sale date",
        "close date", "closed date", "disposition date", "box 1c", "1c", "date disposed",
    ),
    "proceeds": (
        "proceeds", "sales proceeds", "sale proceeds", "gross proceeds", "net proceeds",
        "box 1d", "1d", "amount realized", "total proceeds",
    ),
    "cost_basis": (
        "cost basis", "cost_basis", "cost or other basis", "cost", "basis",
        "adjusted cost basis", "box 1e", "1e", "cost basis (box 1e)",
    ),
    "term": ("term", "holding period", "short/long", "gain/loss term", "type", "short or long"),
    "basis_reported": (
        "basis reported", "basis_reported", "basis reported to irs", "basis_reported_to_irs",
        "covered", "covered/noncovered", "covered status", "irs basis", "reported to irs",
    ),
    "reported_on_1099b": ("reported_on_1099b", "reported on 1099-b", "on 1099-b"),
    "box": ("box", "form 8949 box", "8949 box", "form_8949_box", "category", "reporting category"),
    "wash_sale": (
        "wash sale", "wash_sale", "wash sale loss disallowed", "wash sale disallowed",
        "disallowed wash sale", "box 1g", "1g", "wash sale adj", "wash sale adjustment",
    ),
    "market_discount": (
        "market discount", "market_discount", "accrued market discount", "box 1f", "1f",
    ),
    "other_adjustment": (
        "other adjustment", "other_adjustment", "adjustment", "adjustment amount", "col g", "column g",
    ),
    "adjustment_code": (
        "adjustment code", "adjustment_code", "adjustment codes", "adjustment_codes",
        "code", "codes", "col f", "column f", "adj code",
    ),
    "reported_gain_loss": (
        "reported_gain_loss", "gain/loss", "gain or loss", "gain (loss)", "realized gain/loss",
        "realized gain/(loss)", "net gain/loss", "net gain or loss", "gain/loss ($)",
        "total gain/loss", "short-term gain/loss", "long-term gain/loss",
    ),
    "supplemental_basis": (
        "supplemental basis", "supplemental_basis", "adjusted basis", "supplemental cost basis",
    ),
    "federal_tax_withheld": (
        "federal tax withheld", "federal_tax_withheld", "fed tax withheld", "box 4", "4",
    ),
    "is_ordinary": ("is_ordinary", "ordinary", "box 2 ordinary"),
    "is_collectible": ("is_collectible", "is_collectible_28pct", "collectible", "collectibles"),
    "is_qof": ("is_qof", "qof"),
    "is_qsbs": ("is_qsbs", "is_qsbs_1202", "qsbs"),
    "gross_proceeds_reported": ("gross_proceeds_reported", "box 6 gross", "gross proceeds flag"),
    "loss_not_allowed_box7": ("loss_not_allowed_box7", "loss not allowed", "box 7"),
    "is_section_1256": ("is_section_1256", "section 1256", "1256"),
    "is_digital_asset_1099da": ("is_digital_asset_1099da", "1099-da", "digital asset"),
    "holding_period_tacked": ("holding_period_tacked", "wash_sale_tacked", "tacked"),
    "account": ("account", "account number", "account #", "acct"),
    "payer_name": ("payer", "payer name", "broker", "brokerage"),
    "payer_ein": ("payer ein", "payer_ein", "broker ein"),
}


def _norm_header(cell: str) -> str:
    s = str(cell or "").strip().lower()
    s = re.sub(r"[\s_\-]+", " ", s)
    s = re.sub(r"\(\$\)", "", s).strip()
    return s


def _match_header_row(row: Sequence[str]) -> Dict[str, int]:
    """Return canonical_field -> col_idx mapping if row looks like a 1099-B table header."""
    mapping: Dict[str, int] = {}
    for idx, raw_cell in enumerate(row):
        norm = _norm_header(raw_cell)
        if not norm:
            continue
        for canon, aliases in _HEADER_ALIASES.items():
            if canon in mapping:
                continue
            if norm in aliases:
                mapping[canon] = idx
                break
    # Must at minimum have proceeds AND (description or symbol or date_sold)
    if "proceeds" in mapping and (
        "description" in mapping or "symbol" in mapping or "date_sold" in mapping
    ):
        return mapping
    return {}


def _detect_section_context(text: str) -> Tuple[Optional[str], Optional[bool], Optional[bool], bool]:
    """
    Detect broker section banners like:
      "Short-Term Transactions for Which Basis Is Reported to the IRS (Box A)"
      "Long-Term Transactions for Which Basis Is NOT Reported to the IRS (Box E)"
      "Section 1256 Contracts"
    Returns `(term, basis_reported, reported_on_1099b, is_1256)`.
    """
    low = text.lower()
    if "section 1256" in low or "regulated futures" in low:
        return (None, None, None, True)

    term: Optional[str] = None
    if "short-term" in low or "short term" in low:
        term = "short"
    elif "long-term" in low or "long term" in low:
        term = "long"

    basis_rep: Optional[bool] = None
    rep_1099b: Optional[bool] = None
    if "not reported on form 1099-b" in low or "not reported on 1099-b" in low:
        basis_rep = False
        rep_1099b = False
    elif "basis is not reported" in low or "basis not reported" in low or "noncovered" in low or "non-covered" in low or "uncovered" in low:
        basis_rep = False
        rep_1099b = True
    elif "basis is reported" in low or "basis reported" in low or "covered" in low:
        basis_rep = True
        rep_1099b = True

    # Explicit Box A..F mention
    m_box = re.search(r"\bbox\s*([abcdef])\b", low)
    if m_box:
        bt, bb, br = _box_implies_term_and_basis(m_box.group(1))
        if term is None and bt != "unknown":
            term = bt
        if basis_rep is None:
            basis_rep = bb
        if rep_1099b is None:
            rep_1099b = br

    return (term, basis_rep, rep_1099b, False)


def _is_subtotal_label(text: str) -> bool:
    low = text.strip().lower()
    if not low:
        return False
    return bool(
        re.match(r"^(?:total|subtotal|sub-total|grand total|net total)\b", low)
        or re.search(r"\b(?:total|subtotal)\s+(?:short|long|covered|noncovered|non-covered|box\s*[a-f])\b", low)
        or low.endswith(" total")
        or low.endswith(" totals")
        or low.endswith(" subtotal")
    )


def _is_footer_noise(joined_line: str) -> bool:
    low = joined_line.strip().lower()
    if not low:
        return True
    noise_prefixes = (
        "disclaimer", "important information", "this information is provided",
        "consult your tax advisor", "data provided by", "generated on",
        "the information provided", "note:", "notes:", "*", "brokerage services",
        "account holder", "taxpayer name", "recipient name", "recipient address",
    )
    return any(low.startswith(p) for p in noise_prefixes)


def _detect_broker_preset(all_rows: Sequence[Sequence[str]], requested: str) -> Tuple[str, str]:
    """
    Detect broker preset and source trustworthiness (`OFFICIAL_1099B` vs `UNOFFICIAL_GAIN_LOSS_CSV`).
    """
    sample_text = "\n".join(
        " ".join(str(c or "") for c in r) for r in all_rows[:25]
    ).lower()

    is_unofficial = any(h in sample_text for h in _UNOFFICIAL_CSV_HINTS) and "1099-b" not in sample_text
    source_trust = "UNOFFICIAL_GAIN_LOSS_CSV" if is_unofficial else "OFFICIAL_1099B"

    if requested and requested != "auto":
        return (requested, source_trust)

    if "charles schwab" in sample_text or "schwab" in sample_text:
        return ("schwab", source_trust)
    if "fidelity" in sample_text:
        return ("fidelity", source_trust)
    if "vanguard" in sample_text:
        return ("vanguard", source_trust)
    if "interactive brokers" in sample_text or "ibkr" in sample_text:
        return ("ibkr", source_trust)
    if "e*trade" in sample_text or "etrade" in sample_text:
        return ("etrade", source_trust)
    if "robinhood" in sample_text:
        return ("robinhood", source_trust)
    return ("generic", source_trust)


def _parse_tabular_rows(
    rows: Sequence[Sequence[str]],
    *,
    source_file: str,
    broker: str = "auto",
    initial_section: str = "",
) -> Tuple[List[Lot1099B], Optional[BrokerSummaryTotals], str, str, List[str]]:
    """
    Core tabular row-classifier & parser shared by CSV and `.xlsx` inputs.
    Classifies every row as HEADER / SECTION_HEADER / LOT / SUBTOTAL / FOOTER so inline
    subtotal rows are captured as Level 3 BrokerSummaryTotals instead of double-counted!
    """
    detected_broker, source_trust = _detect_broker_preset(rows, broker)
    warnings: List[str] = []

    lots: List[Lot1099B] = []
    subtotals_by_box: Dict[str, Dict[str, int]] = {}
    grand_total: Optional[Dict[str, int]] = None

    col_map: Dict[str, int] = {}
    ctx_term: Optional[str] = None
    ctx_basis_rep: Optional[bool] = None
    ctx_rep_1099b: Optional[bool] = None
    ctx_1256: bool = False
    ctx_section_label: str = initial_section
    ctx_account_masked: str = ""
    ctx_payer_name: str = ""
    ctx_payer_ein: str = ""

    if initial_section:
        t, b, r, s1256 = _detect_section_context(initial_section)
        ctx_term, ctx_basis_rep, ctx_rep_1099b, ctx_1256 = t, b, r, s1256

    safe_src = sanitize_source_file(source_file)

    def _cell(row: Sequence[str], key: str) -> str:
        idx = col_map.get(key)
        if idx is None or idx >= len(row):
            return ""
        return str(row[idx] or "").strip()

    for r_idx, raw_row in enumerate(rows, start=1):
        row = [str(c if c is not None else "").strip() for c in raw_row]
        non_empty = [c for c in row if c]
        if not non_empty:
            continue

        joined = " ".join(non_empty)

        # Extract account number & payer EIN from banner metadata before skipping
        m_acct = _ACCOUNT_NUMBER_RE.search(joined)
        if m_acct and not ctx_account_masked:
            ctx_account_masked = mask_account_number(m_acct.group(1))
        m_ein = _EIN_RE.search(joined)
        if m_ein and not ctx_payer_ein:
            ctx_payer_ein = m_ein.group(0)

        # 1. Check if this row is a table header (supports repeated multi-section headers!)
        matched_hdr = _match_header_row(row)
        if matched_hdr:
            col_map = matched_hdr
            continue

        # 2. Check if this row is a section header (typically 1-2 non-empty cells, no proceeds number)
        if len(non_empty) <= 2:
            sec_t, sec_b, sec_r, sec_1256 = _detect_section_context(joined)
            if sec_t is not None or sec_b is not None or sec_r is not None or sec_1256:
                if sec_t is not None:
                    ctx_term = sec_t
                if sec_b is not None:
                    ctx_basis_rep = sec_b
                if sec_r is not None:
                    ctx_rep_1099b = sec_r
                ctx_1256 = sec_1256
                ctx_section_label = scrub_pii_text(joined)
                continue

        # 3. Skip preamble/footer noise before header or disclaimer lines
        if not col_map or _is_footer_noise(joined):
            continue

        # 4. Check if this row is an inline SUBTOTAL / GRAND TOTAL row
        desc_val = _cell(row, "description") or _cell(row, "symbol") or non_empty[0]
        if _is_subtotal_label(desc_val) or _is_subtotal_label(non_empty[0]):
            sub_block: Dict[str, int] = {}
            for k_out, k_col in (
                ("proceeds_cents", "proceeds"),
                ("cost_basis_cents", "cost_basis"),
                ("wash_sale_cents", "wash_sale"),
                ("net_gain_loss_cents", "reported_gain_loss"),
            ):
                raw_v = _cell(row, k_col)
                if raw_v:
                    c_val, _, err = parse_exact_cents(raw_v, allow_blank=True)
                    if not err and c_val is not None:
                        sub_block[k_out] = c_val
            if sub_block:
                st_label = (desc_val + " " + non_empty[0]).lower()
                if "grand" in st_label or (
                    "short" not in st_label and "long" not in st_label and "box" not in st_label
                    and ctx_term is None
                ):
                    grand_total = sub_block
                else:
                    st_t, st_b, st_r, _ = _detect_section_context(st_label)
                    eff_t = st_t or ctx_term
                    eff_b = st_b if st_b is not None else ctx_basis_rep
                    eff_r = st_r if st_r is not None else (ctx_rep_1099b if ctx_rep_1099b is not None else True)
                    box_k = ""
                    if eff_t == "short":
                        box_k = "C" if not eff_r else ("A" if eff_b is True else ("B" if eff_b is False else ""))
                    elif eff_t == "long":
                        box_k = "F" if not eff_r else ("D" if eff_b is True else ("E" if eff_b is False else ""))
                    if box_k:
                        subtotals_by_box[box_k] = sub_block
            continue

        # 5. Parse LOT row
        proc_raw = _cell(row, "proceeds")
        proc_cents, proc_subcent, proc_err = parse_exact_cents(proc_raw, allow_blank=False)
        if proc_err or proc_cents is None:
            # Check if this looks like an unparsed numeric row rather than a text note
            if any(re.search(r"\$\s*\d|\d+\.\d{2}", c) for c in non_empty):
                warnings.append(f"UNPARSED_NUMERIC_ROW:row={r_idx}:{scrub_pii_text(joined[:80])}")
            continue

        row_warnings: List[str] = []
        if proc_subcent:
            row_warnings.append("SUBCENT_ROUNDED:proceeds")

        def _opt_money(col_key: str, label: str) -> Optional[int]:
            raw_v = _cell(row, col_key)
            if not raw_v:
                return None
            val, subc, err = parse_exact_cents(raw_v, allow_blank=True)
            if err:
                row_warnings.append(f"PARSE_ERR:{label}:{raw_v}")
                return None
            if subc:
                row_warnings.append(f"SUBCENT_ROUNDED:{label}")
            return val

        basis_cents = _opt_money("cost_basis", "cost_basis")
        wash_cents = _opt_money("wash_sale", "wash_sale")
        md_cents = _opt_money("market_discount", "market_discount")
        other_adj_cents = _opt_money("other_adjustment", "other_adjustment") or 0
        rep_gl_cents = _opt_money("reported_gain_loss", "reported_gain_loss")
        supp_basis_cents = _opt_money("supplemental_basis", "supplemental_basis")
        fed_wh_cents = _opt_money("federal_tax_withheld", "federal_tax_withheld") or 0

        # Resolve term / basis_reported / 1099b from box col, row cols, or active section header
        box_t, box_b, box_r = _box_implies_term_and_basis(_cell(row, "box"))
        row_term = _coerce_term(_cell(row, "term"))
        if row_term == "unknown":
            row_term = box_t if box_t != "unknown" else (ctx_term or "unknown")

        row_basis_rep = _coerce_opt_bool(_cell(row, "basis_reported"))
        if row_basis_rep is None:
            row_basis_rep = box_b if box_b is not None else ctx_basis_rep

        row_1099b_opt = _coerce_opt_bool(_cell(row, "reported_on_1099b"))
        if row_1099b_opt is not None:
            row_rep_1099b = row_1099b_opt
        elif box_r is not None:
            row_rep_1099b = box_r
        elif ctx_rep_1099b is not None:
            row_rep_1099b = ctx_rep_1099b
        else:
            row_rep_1099b = True

        acct_cell = _cell(row, "account")
        acct_masked = mask_account_number(acct_cell) if acct_cell else ctx_account_masked
        payer_name = scrub_pii_text(_cell(row, "payer_name")) or ctx_payer_name
        ein_cell = _cell(row, "payer_ein")
        m_cell_ein = _EIN_RE.search(ein_cell) if ein_cell else None
        payer_ein = m_cell_ein.group(0) if m_cell_ein else ctx_payer_ein

        lot = Lot1099B(
            lot_id=f"row-{len(lots) + 1:04d}",
            description=scrub_pii_text(_cell(row, "description") or _cell(row, "symbol") or f"Row {r_idx}"),
            symbol=_cell(row, "symbol").upper(),
            cusip=_cell(row, "cusip").upper(),
            date_acquired=parse_1099b_date(_cell(row, "date_acquired")),
            date_sold=parse_1099b_date(_cell(row, "date_sold")),
            term=row_term,
            basis_reported_to_irs=row_basis_rep,
            reported_on_1099b=row_rep_1099b,
            proceeds_cents=proc_cents,
            cost_basis_cents=basis_cents,
            wash_sale_cents=wash_cents,
            market_discount_cents=md_cents,
            other_adjustment_cents=other_adj_cents,
            adjustment_codes=_normalize_codes(_cell(row, "adjustment_code")),
            reported_gain_loss_cents=rep_gl_cents,
            is_ordinary=bool(_coerce_opt_bool(_cell(row, "is_ordinary")) or False),
            is_collectible_28pct=bool(_coerce_opt_bool(_cell(row, "is_collectible")) or False),
            is_qof=bool(_coerce_opt_bool(_cell(row, "is_qof")) or False),
            is_qsbs_1202=bool(_coerce_opt_bool(_cell(row, "is_qsbs")) or False),
            gross_proceeds_reported=bool(_coerce_opt_bool(_cell(row, "gross_proceeds_reported")) or False),
            loss_not_allowed_box7=bool(_coerce_opt_bool(_cell(row, "loss_not_allowed_box7")) or False),
            is_section_1256=bool(_coerce_opt_bool(_cell(row, "is_section_1256")) or ctx_1256),
            is_digital_asset_1099da=bool(_coerce_opt_bool(_cell(row, "is_digital_asset_1099da")) or False),
            holding_period_tacked=bool(_coerce_opt_bool(_cell(row, "holding_period_tacked")) or False),
            supplemental_basis_cents=supp_basis_cents,
            federal_tax_withheld_cents=fed_wh_cents,
            source_file=safe_src,
            source_row=r_idx,
            source_page=None,
            broker_section=ctx_section_label,
            payer_name=payer_name,
            payer_ein=payer_ein,
            account_masked=acct_masked,
            parse_warnings=tuple(row_warnings),
        )
        lots.append(lot)

    summary: Optional[BrokerSummaryTotals] = None
    if subtotals_by_box or grand_total:
        summary = BrokerSummaryTotals(
            by_box=subtotals_by_box,
            grand_total=grand_total,
            source="inline_csv_subtotals",
        )
    return lots, summary, detected_broker, source_trust, warnings


def parse_1099b_csv(
    csv_text: str,
    *,
    source_file: str = "input.csv",
    broker: str = "auto",
) -> Tuple[List[Lot1099B], Optional[BrokerSummaryTotals], str, str, List[str]]:
    """Parse a 1099-B or broker Realized Gain/Loss CSV string."""
    if len(csv_text.encode("utf-8")) > MAX_1099B_FILE_BYTES:
        raise ValueError(f"CSV input exceeds maximum size of {MAX_1099B_FILE_BYTES} bytes.")
    cleaned = csv_text.lstrip("\ufeff")
    reader = csv.reader(io.StringIO(cleaned))
    rows = [r for r in reader]
    return _parse_tabular_rows(rows, source_file=source_file, broker=broker)


def _safe_read_zip_member(zf: zipfile.ZipFile, name: str, running_total: List[int]) -> bytes:
    info = zf.getinfo(name)
    if info.file_size > MAX_ZIP_MEMBER_BYTES:
        raise ValueError(f"XLSX member '{name}' exceeds max uncompressed size ({MAX_ZIP_MEMBER_BYTES} bytes).")
    with zf.open(info, "r") as fp:
        data = fp.read(MAX_ZIP_MEMBER_BYTES + 1)
    if len(data) > MAX_ZIP_MEMBER_BYTES:
        raise ValueError(f"XLSX member '{name}' expanded beyond {MAX_ZIP_MEMBER_BYTES} bytes.")
    running_total[0] += len(data)
    if running_total[0] > MAX_ZIP_TOTAL_UNCOMPRESSED_BYTES:
        raise ValueError("XLSX cumulative uncompressed bytes exceeded safety cap.")
    if _XML_ENTITY_DECL_RE.search(data):
        raise ValueError(f"XLSX member '{name}' contains forbidden XML DOCTYPE/ENTITY declaration.")
    return data


def _extract_xlsx_date_style_indices(styles_bytes: bytes) -> set[int]:
    """Identify `cellXfs` style indices (`s="..."`) whose `numFmtId` represents a date."""
    root = ET.fromstring(styles_bytes)
    custom_date_fmts: set[int] = set()
    for elem in root.iter():
        if _local_name(elem.tag) == "numFmt":
            try:
                nf_id = int(elem.attrib.get("numFmtId", "-1"))
            except ValueError:
                continue
            code = elem.attrib.get("formatCode", "")
            # Ignore pure currency/number formats; look for date patterns
            if "$" not in code and "#" not in code and _EXCEL_CUSTOM_DATE_RE.search(code):
                custom_date_fmts.add(nf_id)

    date_xf_indices: set[int] = set()
    for elem in root.iter():
        if _local_name(elem.tag) == "cellXfs":
            xf_idx = 0
            for child in elem:
                if _local_name(child.tag) == "xf":
                    try:
                        nf_id = int(child.attrib.get("numFmtId", "0"))
                    except ValueError:
                        nf_id = 0
                    if nf_id in _EXCEL_DATE_NUMFMT_IDS or nf_id in custom_date_fmts:
                        date_xf_indices.add(xf_idx)
                    xf_idx += 1
            break
    return date_xf_indices


def parse_1099b_xlsx(
    path: Union[str, Path],
    *,
    broker: str = "auto",
) -> Tuple[List[Lot1099B], Optional[BrokerSummaryTotals], str, str, List[str]]:
    """
    Pure-stdlib safe `.xlsx` 1099-B parser with:
      - Zip-bomb & XXE guards
      - `xl/styles.xml` date-style detection (decodes Excel serial dates to ISO YYYY-MM-DD!)
      - Multi-sheet support (e.g. separate Short-Term & Long-Term broker tabs)
      - Multi-row banner skipping + inline subtotal capture
    """
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"XLSX file not found: {p}")
    if p.stat().st_size > MAX_1099B_FILE_BYTES:
        raise ValueError(f"XLSX file exceeds maximum size of {MAX_1099B_FILE_BYTES} bytes.")

    running_total = [0]
    all_lots: List[Lot1099B] = []
    merged_by_box: Dict[str, Dict[str, int]] = {}
    merged_grand: Optional[Dict[str, int]] = None
    final_broker = broker
    final_trust = "OFFICIAL_1099B"
    all_warnings: List[str] = []

    with zipfile.ZipFile(p, "r") as zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise ValueError(f"XLSX archive exceeds {MAX_ZIP_ENTRIES} entries.")
        names = set(zf.namelist())

        # Shared strings
        shared_strings: List[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_bytes = _safe_read_zip_member(zf, "xl/sharedStrings.xml", running_total)
            ss_root = ET.fromstring(ss_bytes)
            for si in ss_root:
                if _local_name(si.tag) == "si":
                    shared_strings.append("".join(
                        t.text or "" for t in si.iter() if _local_name(t.tag) == "t"
                    ))

        # Date style indices
        date_styles: set[int] = set()
        if "xl/styles.xml" in names:
            st_bytes = _safe_read_zip_member(zf, "xl/styles.xml", running_total)
            date_styles = _extract_xlsx_date_style_indices(st_bytes)

        # Workbook & sheet relationships
        wb_bytes = _safe_read_zip_member(zf, "xl/workbook.xml", running_total)
        wb_root = ET.fromstring(wb_bytes)
        date_1904 = False
        for el in wb_root.iter():
            if _local_name(el.tag) == "workbookPr":
                date_1904 = el.attrib.get("date1904", "0") in ("1", "true", "True")
                break

        rels_map: Dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            rels_bytes = _safe_read_zip_member(zf, "xl/_rels/workbook.xml.rels", running_total)
            rels_root = ET.fromstring(rels_bytes)
            for rel in rels_root.iter():
                if _local_name(rel.tag) == "Relationship":
                    rid = rel.attrib.get("Id", "")
                    tgt = rel.attrib.get("Target", "")
                    if rid and tgt:
                        norm_tgt = posixpath.normpath(posixpath.join("xl", tgt.lstrip("/")))
                        rels_map[rid] = norm_tgt

        sheet_targets: List[Tuple[str, str]] = []
        for el in wb_root.iter():
            if _local_name(el.tag) == "sheet":
                sname = el.attrib.get("name", "Sheet")
                rid = ""
                for ak, av in el.attrib.items():
                    if ak.endswith("}id") or ak == "r:id":
                        rid = av
                        break
                tgt = rels_map.get(rid, "")
                if tgt in names:
                    sheet_targets.append((sname, tgt))

        for sname, tgt in sheet_targets:
            ws_bytes = _safe_read_zip_member(zf, tgt, running_total)
            ws_root = ET.fromstring(ws_bytes)
            grid_rows: List[List[str]] = []
            for row_el in ws_root.iter():
                if _local_name(row_el.tag) != "row":
                    continue
                row_cells: Dict[int, str] = {}
                max_col = -1
                fallback_col = 0
                for c_el in row_el:
                    if _local_name(c_el.tag) != "c":
                        continue
                    c_idx = _parse_cell_col_index(c_el.attrib.get("r"), fallback_col)
                    fallback_col = c_idx + 1
                    c_type = c_el.attrib.get("t", "")
                    style_idx = int(c_el.attrib.get("s", "-1")) if c_el.attrib.get("s", "").isdigit() else -1

                    val_str = ""
                    if c_type == "inlineStr":
                        val_str = "".join(t.text or "" for t in c_el.iter() if _local_name(t.tag) == "t")
                    else:
                        v_el = next((ch for ch in c_el if _local_name(ch.tag) == "v"), None)
                        raw_v = (v_el.text or "").strip() if v_el is not None else ""
                        if c_type == "s" and raw_v.isdigit():
                            si_i = int(raw_v)
                            val_str = shared_strings[si_i] if 0 <= si_i < len(shared_strings) else ""
                        elif c_type == "b":
                            val_str = "TRUE" if raw_v == "1" else "FALSE"
                        elif c_type in ("", "n") and raw_v and style_idx in date_styles:
                            try:
                                iso_d = _excel_serial_to_iso(Decimal(raw_v), date_1904=date_1904)
                                val_str = iso_d or raw_v
                            except InvalidOperation:
                                val_str = raw_v
                        else:
                            val_str = raw_v
                    row_cells[c_idx] = val_str
                    if c_idx > max_col:
                        max_col = c_idx
                if max_col >= 0:
                    grid_rows.append([row_cells.get(i, "") for i in range(max_col + 1)])

            s_lots, s_sum, s_broker, s_trust, s_warn = _parse_tabular_rows(
                grid_rows,
                source_file=p.name,
                broker=broker,
                initial_section=sname,
            )
            # Re-number lot_ids globally across sheets so every lot_id is unique
            for sl in s_lots:
                all_lots.append(
                    Lot1099B(
                        **{**sl.__dict__, "lot_id": f"row-{len(all_lots) + 1:04d}"}
                    )
                )
            if s_sum:
                for bk, blk in s_sum.by_box.items():
                    merged_by_box[bk] = blk
                if s_sum.grand_total:
                    merged_grand = s_sum.grand_total
            if s_broker != "generic" and final_broker == "auto":
                final_broker = s_broker
            if s_trust == "UNOFFICIAL_GAIN_LOSS_CSV":
                final_trust = "UNOFFICIAL_GAIN_LOSS_CSV"
            all_warnings.extend(s_warn)

    if final_broker == "auto":
        final_broker = "generic"

    merged_summary: Optional[BrokerSummaryTotals] = None
    if merged_by_box or merged_grand:
        merged_summary = BrokerSummaryTotals(
            by_box=merged_by_box,
            grand_total=merged_grand,
            source="inline_xlsx_subtotals",
        )
    return all_lots, merged_summary, final_broker, final_trust, all_warnings


# TXF v042 Record Number mapping: (term, basis_reported_to_irs, reported_on_1099b)
_TXF_V042_CODES: Dict[str, Tuple[str, Optional[bool], bool]] = {
    "N321": ("short", True, True),     # Form 8949 Part I, Box A
    "N323": ("long", True, True),      # Form 8949 Part II, Box D
    "N711": ("short", False, True),    # Form 8949 Part I, Box B
    "N712": ("short", False, False),   # Form 8949 Part I, Box C
    "N713": ("long", False, True),     # Form 8949 Part II, Box E
    "N714": ("long", False, False),    # Form 8949 Part II, Box F
    "N673": ("unknown", True, True),   # Copy A unknown term
    "N715": ("unknown", False, True),  # Copy B unknown term
    "N716": ("unknown", False, False), # Copy C unknown term
    "N682": ("unknown", True, True),   # Legacy wash sale Copy A (term unknown from code alone)
    "N718": ("unknown", False, True),  # Legacy wash sale Copy B (term unknown from code alone)
}


def parse_1099b_txf(
    txf_text: str,
    *,
    source_file: str = "input.txf",
) -> Tuple[List[Lot1099B], Optional[BrokerSummaryTotals], str, str, List[str]]:
    """
    Parse legacy TXF (Tax Exchange Format) v042 brokerage exports.

    Strict guardrails:
      - Checks TXF version header (`V042`). For versions < `V042`, sets `basis_reported_to_irs=None`
        (`NEEDS_FACTS`) with explicit warning because pre-V042 did not distinguish covered basis!
      - Respects TXF Record Format 4/5 inverted money order: 1st `$` = Cost Basis, 2nd `$` = Proceeds,
        3rd `$` = Wash Sale Disallowed.
    """
    if len(txf_text.encode("utf-8")) > MAX_1099B_FILE_BYTES:
        raise ValueError(f"TXF input exceeds maximum size of {MAX_1099B_FILE_BYTES} bytes.")

    lines = [ln.strip() for ln in txf_text.lstrip("\ufeff").splitlines() if ln.strip()]
    version = ""
    warnings: List[str] = []
    lots: List[Lot1099B] = []
    safe_src = sanitize_source_file(source_file)

    # Split into records delimited by "^"
    records: List[List[str]] = []
    cur: List[str] = []
    for ln in lines:
        if ln == "^":
            if cur:
                records.append(cur)
                cur = []
        else:
            cur.append(ln)
    if cur:
        records.append(cur)

    for rec_idx, rec in enumerate(records, start=1):
        # Header record starts with Vxxx (e.g. V042)
        for ln in rec:
            if re.match(r"^V\d{3}$", ln):
                version = ln
        if not any(ln.startswith("TD") or ln.startswith("TS") for ln in rec):
            continue

        code_line = next((ln for ln in rec if ln.startswith("N") and ln[1:].isdigit()), "")
        if code_line not in _TXF_V042_CODES:
            warnings.append(f"TXF_UNSUPPORTED_RECORD_CODE:{code_line or 'UNKNOWN'}:record={rec_idx}")
            continue

        term, basis_rep, rep_1099b = _TXF_V042_CODES[code_line]
        if version and version < "V042":
            basis_rep = None
            if "TXF_PRE_V042_UNKNOWN_BASIS_REPORTED" not in warnings:
                warnings.append(
                    f"TXF_PRE_V042_UNKNOWN_BASIS_REPORTED: TXF version {version} predates V042 covered-basis codes; "
                    "routing basis_reported_to_irs=None to exceptions."
                )

        desc = ""
        dates: List[str] = []
        money_vals: List[str] = []
        for ln in rec:
            if ln.startswith("P"):
                desc = ln[1:].strip()
            elif ln.startswith("D"):
                dates.append(ln[1:].strip())
            elif ln.startswith("$"):
                money_vals.append(ln[1:].strip())

        date_acq = parse_1099b_date(dates[0]) if len(dates) >= 1 else ""
        date_sold = parse_1099b_date(dates[1]) if len(dates) >= 2 else ""

        # TXF Format 4/5: $1 = Cost Basis, $2 = Proceeds, $3 = Wash Sale Disallowed
        if len(money_vals) < 2:
            warnings.append(f"TXF_MISSING_MONEY_FIELDS:record={rec_idx}")
            continue

        row_warn: List[str] = []
        basis_c, b_sub, b_err = parse_exact_cents(money_vals[0], allow_blank=True)
        if b_err:
            row_warn.append(f"PARSE_ERR:cost_basis:{money_vals[0]}")
        if b_sub:
            row_warn.append("SUBCENT_ROUNDED:cost_basis")

        proc_c, p_sub, p_err = parse_exact_cents(money_vals[1], allow_blank=False)
        if p_err or proc_c is None:
            warnings.append(f"TXF_INVALID_PROCEEDS:record={rec_idx}:{money_vals[1]}")
            continue
        if p_sub:
            row_warn.append("SUBCENT_ROUNDED:proceeds")

        wash_c: Optional[int] = None
        if len(money_vals) >= 3 and money_vals[2].strip():
            wc, w_sub, w_err = parse_exact_cents(money_vals[2], allow_blank=True)
            if not w_err:
                wash_c = wc
            if w_sub:
                row_warn.append("SUBCENT_ROUNDED:wash_sale")

        codes = ("W",) if (wash_c is not None and wash_c != 0) or code_line in ("N682", "N718") else ()

        lots.append(
            Lot1099B(
                lot_id=f"row-{len(lots) + 1:04d}",
                description=scrub_pii_text(desc or f"TXF Record {rec_idx}"),
                date_acquired=date_acq,
                date_sold=date_sold,
                term=term,
                basis_reported_to_irs=basis_rep,
                reported_on_1099b=rep_1099b,
                proceeds_cents=proc_c,
                cost_basis_cents=basis_c,
                wash_sale_cents=wash_c,
                adjustment_codes=codes,
                source_file=safe_src,
                source_row=rec_idx,
                broker_section=f"TXF {version or 'V042'} {code_line}",
                parse_warnings=tuple(row_warn),
            )
        )

    return lots, None, "txf", "OFFICIAL_1099B", warnings


# ---------------------------------------------------------------------------
# Unified High-Level Entry Point
# ---------------------------------------------------------------------------


def split_1099b_input(
    *,
    lots_data: Optional[Sequence[Dict[str, Any]]] = None,
    csv_text: Optional[str] = None,
    txf_text: Optional[str] = None,
    file_path: Optional[Union[str, Path]] = None,
    broker: str = "auto",
    tax_year: Optional[int] = None,
    broker_summary_data: Optional[Dict[str, Any]] = None,
    source_trust_override: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Unified entry point accepting exactly one of `lots_data`, `csv_text`, `txf_text`, or `file_path`.
    """
    provided = sum(x is not None for x in (lots_data, csv_text, txf_text, file_path))
    if provided != 1:
        raise ValueError("Provide exactly one of: lots_data, csv_text, txf_text, or file_path.")

    input_sha256 = ""
    parsed_summary: Optional[BrokerSummaryTotals] = None
    parser_warnings: List[str] = []
    detected_broker = broker
    source_trust = "OFFICIAL_1099B"

    if lots_data is not None:
        raw_bytes = json.dumps(list(lots_data), sort_keys=True).encode("utf-8")
        input_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        lots = [lot_from_dict(item, idx=i) for i, item in enumerate(lots_data, start=1)]
        detected_broker = broker if broker != "auto" else "structured_json"
    elif csv_text is not None:
        input_sha256 = hashlib.sha256(csv_text.encode("utf-8")).hexdigest()
        lots, parsed_summary, detected_broker, source_trust, parser_warnings = parse_1099b_csv(
            csv_text, source_file="inline.csv", broker=broker
        )
    elif txf_text is not None:
        input_sha256 = hashlib.sha256(txf_text.encode("utf-8")).hexdigest()
        lots, parsed_summary, detected_broker, source_trust, parser_warnings = parse_1099b_txf(
            txf_text, source_file="inline.txf"
        )
    else:
        assert file_path is not None
        p = Path(file_path)
        if not p.is_file():
            raise FileNotFoundError(f"Input file not found: {p}")
        ext = p.suffix.lower()
        if ext not in ALLOWED_1099B_EXTENSIONS:
            raise ValueError(
                f"Unsupported 1099-B input extension '{ext}'. Supported: {', '.join(sorted(ALLOWED_1099B_EXTENSIONS))}"
            )
        raw_bytes = p.read_bytes()
        if len(raw_bytes) > MAX_1099B_FILE_BYTES:
            raise ValueError(f"Input file exceeds maximum size of {MAX_1099B_FILE_BYTES} bytes.")
        input_sha256 = hashlib.sha256(raw_bytes).hexdigest()

        if ext == ".csv":
            lots, parsed_summary, detected_broker, source_trust, parser_warnings = parse_1099b_csv(
                raw_bytes.decode("utf-8-sig", errors="replace"),
                source_file=p.name,
                broker=broker,
            )
        elif ext == ".xlsx":
            lots, parsed_summary, detected_broker, source_trust, parser_warnings = parse_1099b_xlsx(
                p, broker=broker
            )
        elif ext == ".txf":
            lots, parsed_summary, detected_broker, source_trust, parser_warnings = parse_1099b_txf(
                raw_bytes.decode("utf-8-sig", errors="replace"),
                source_file=p.name,
            )
        else:  # .json
            obj = json.loads(raw_bytes.decode("utf-8-sig"))
            if isinstance(obj, list):
                lots = [lot_from_dict(item, idx=i, default_source=p.name) for i, item in enumerate(obj, start=1)]
            elif isinstance(obj, dict) and isinstance(obj.get("lots"), list):
                lots = [lot_from_dict(item, idx=i, default_source=p.name) for i, item in enumerate(obj["lots"], start=1)]
                if broker_summary_data is None and isinstance(obj.get("broker_summary"), dict):
                    broker_summary_data = obj["broker_summary"]
            else:
                raise ValueError("JSON input must be a list of lot objects or {'lots': [...], 'broker_summary': {...}}.")
            detected_broker = broker if broker != "auto" else "structured_json"

    if source_trust_override:
        source_trust = source_trust_override

    explicit_summary = broker_summary_from_dict(broker_summary_data, source="summary_json") if broker_summary_data else None
    effective_summary = explicit_summary or parsed_summary

    return split_1099b_lots(
        lots,
        tax_year=tax_year,
        broker_summary=effective_summary,
        source_trust=source_trust,
        broker_preset=detected_broker,
        input_sha256=input_sha256,
        parser_warnings=parser_warnings,
    )


# ---------------------------------------------------------------------------
# Exporters: Pure-Stdlib Multi-Tab .xlsx, CSV Bundle, Lossless TXF v042, Markdown
# ---------------------------------------------------------------------------


def _atomic_write_0600(dest: Path, data: bytes) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".localcpa_1099b_", suffix=".tmp", dir=str(dest.parent))
    tmp_p = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fp:
            fp.write(data)
        _chmod_0600(tmp_p)
        os.replace(tmp_p, dest)
        _chmod_0600(dest)
    except Exception:
        try:
            tmp_p.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return dest


def export_1099b_xlsx(
    result: Dict[str, Any],
    dest_path: Optional[Union[str, Path]] = None,
    *,
    summary_only: bool = False,
) -> bytes:
    """
    Build a deterministic pure-stdlib `.xlsx` CPA workpaper with live `SUMIF`/`COUNTIF`
    formulas referencing single-quoted detail tabs and zero-row guards.
    """
    buckets = result["buckets"]
    totals = result["totals"]
    pickups = result["pickups"]
    tie_out = result["tie_out"]
    tax_year = result.get("tax_year") or 2025

    tab1_name = "1_Summary_TieOut"
    tab2_name = "2_SchedD_Direct_1a_8a"
    tab3_name = "3_Form_8949_Itemized"
    tab4_name = "4_Exceptions_Review"

    # --- Tab 2: Clean Schedule D Direct Lots (Lines 1a & 8a) ---
    sched_d_rows: List[List[XlsxCell]] = [
        [
            str_cell("Bucket", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("8949 Box", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Term", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Lot ID", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("(a) Description", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Symbol", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("CUSIP", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("(b) Date Acquired", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("(c) Date Sold", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("(d) Proceeds", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("(e) Cost Basis", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("(g) Adjustments", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("(h) Gain or (Loss)", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Source Lineage", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Audit Advisories", style=STYLE_HEADER, neutralize_formula=False),
        ]
    ]
    sched_d_items = buckets["sched_d_1a"] + buckets["sched_d_8a"]
    if not summary_only:
        for item in sched_d_items:
            lineage = f"{item['source_file']}#r{item['source_row']}" + (
                f",p{item['source_page']}" if item.get("source_page") else ""
            )
            sched_d_rows.append([
                str_cell(item["bucket"], neutralize_formula=False),
                str_cell(item["form_8949_box"], neutralize_formula=False),
                str_cell(item["resolved_term"], neutralize_formula=False),
                str_cell(item["lot_id"], neutralize_formula=False),
                str_cell(item["description"]),
                str_cell(item["symbol"]),
                str_cell(item["cusip"]),
                str_cell(item["date_acquired"], neutralize_formula=False),
                str_cell(item["date_sold"], neutralize_formula=False),
                cents_cell(item["proceeds_cents"]),
                cents_cell(item["cost_basis_cents"] or 0),
                cents_cell(item["total_adjustment_cents"]),
                cents_cell(item["form_8949_gain_loss_cents"] or 0),
                str_cell(lineage),
                str_cell("; ".join(item.get("advisory_flags") or ())),
            ])
    sched_d_last_row = len(sched_d_rows)

    # --- Tab 3: Form 8949 Itemized Lots (Boxes A-F) ---
    f8949_rows: List[List[XlsxCell]] = [
        [
            str_cell("Bucket", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("8949 Box", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Term", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Lot ID", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("(a) Description", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("(b) Date Acquired", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("(c) Date Sold", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("(d) Proceeds", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("(e) Cost Basis", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("(f) Code(s)", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("(g) Adjustment", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("(h) Gain or (Loss)", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Sched B Interest", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("28% Collectible", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Source Lineage", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Audit Advisories", style=STYLE_HEADER, neutralize_formula=False),
        ]
    ]
    f8949_items = (
        buckets["f8949_A"]
        + buckets["f8949_B"]
        + buckets["f8949_C"]
        + buckets["f8949_D"]
        + buckets["f8949_E"]
        + buckets["f8949_F"]
    )
    if not summary_only:
        for item in f8949_items:
            lineage = f"{item['source_file']}#r{item['source_row']}" + (
                f",p{item['source_page']}" if item.get("source_page") else ""
            )
            f8949_rows.append([
                str_cell(item["bucket"], neutralize_formula=False),
                str_cell(item["form_8949_box"], neutralize_formula=False),
                str_cell(item["resolved_term"], neutralize_formula=False),
                str_cell(item["lot_id"], neutralize_formula=False),
                str_cell(item["description"]),
                str_cell(item["date_acquired"], neutralize_formula=False),
                str_cell(item["date_sold"], neutralize_formula=False),
                cents_cell(item["proceeds_cents"]),
                cents_cell(item["cost_basis_cents"] or 0),
                str_cell(item["adjustment_codes"], neutralize_formula=False),
                cents_cell(item["total_adjustment_cents"]),
                cents_cell(item["form_8949_gain_loss_cents"] or 0),
                cents_cell(item["sched_b_ordinary_interest_cents"]),
                str_cell("YES" if item["is_collectible_28pct"] else "NO", neutralize_formula=False),
                str_cell(lineage),
                str_cell("; ".join(item.get("advisory_flags") or ())),
            ])
    f8949_last_row = len(f8949_rows)

    # --- Tab 4: Exceptions / CPA Review Required ---
    exc_rows: List[List[XlsxCell]] = [
        [
            str_cell("Lot ID", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Description", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Date Acquired", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Date Sold", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Proceeds", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Cost Basis", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Exception Reason(s)", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Remediation Guidance", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Source Lineage", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Audit Advisories", style=STYLE_HEADER, neutralize_formula=False),
        ]
    ]
    for item in buckets["exceptions"]:
        lineage = f"{item['source_file']}#r{item['source_row']}" + (
            f",p{item['source_page']}" if item.get("source_page") else ""
        )
        basis_cell = (
            cents_cell(item["cost_basis_cents"])
            if item["cost_basis_cents"] is not None
            else str_cell("MISSING", neutralize_formula=False)
        )
        exc_rows.append([
            str_cell(item["lot_id"], neutralize_formula=False),
            str_cell(item["description"]),
            str_cell(item["date_acquired"], neutralize_formula=False),
            str_cell(item["date_sold"], neutralize_formula=False),
            cents_cell(item["proceeds_cents"]),
            basis_cell,
            str_cell(", ".join(item["exception_reasons"])),
            str_cell(item["remediation_note"]),
            str_cell(lineage),
            str_cell("; ".join(item.get("advisory_flags") or ())),
        ])

    # --- Helper for safe live cross-sheet SUMIF/COUNTIF with empty-tab & summary_only guards ---
    def _countif_or_int(sheet: str, last_row: int, criteria: str, cached: int, *, bold: bool = False) -> XlsxCell:
        if summary_only or last_row < 2:
            return int_cell(cached, bold=bold)
        return formula_int_cell(f"COUNTIF('{sheet}'!$A$2:$A${last_row},\"{criteria}\")", cached, bold=bold)

    def _sumif_or_cents(sheet: str, last_row: int, sum_col: str, criteria: str, cached: int, *, bold: bool = False) -> XlsxCell:
        if summary_only or last_row < 2:
            return cents_cell(cached, bold=bold)
        return formula_cents_cell(
            f"SUMIF('{sheet}'!$A$2:$A${last_row},\"{criteria}\",'{sheet}'!${sum_col}$2:${sum_col}${last_row})",
            cached,
            bold=bold,
        )

    # --- Tab 1: Executive Summary & 3-Level Tie-Out ---
    payers_str = ", ".join(
        f"{p['payer_name']} ({p['payer_ein']})" if p["payer_ein"] else p["payer_name"]
        for p in result["payers"]
    ) or "Not Specified"

    s1: List[List[XlsxCell]] = [
        [str_cell("LocalCPA — Consolidated Form 1099-B -> Schedule D / Form 8949 Split & Tie-Out Workpaper", style=STYLE_BOLD, neutralize_formula=False)],
        [str_cell("Overall Status", style=STYLE_BOLD, neutralize_formula=False), str_cell(result["overall_status"], neutralize_formula=False)],
        [str_cell("Tax Year", style=STYLE_BOLD, neutralize_formula=False), str_cell(str(result.get("tax_year") or "Unspecified"), neutralize_formula=False)],
        [str_cell("Source Trustworthiness", style=STYLE_BOLD, neutralize_formula=False), str_cell(result["source_trust"], neutralize_formula=False)],
        [str_cell("Broker Preset", style=STYLE_BOLD, neutralize_formula=False), str_cell(result["broker_preset"], neutralize_formula=False)],
        [str_cell("Payer / Broker", style=STYLE_BOLD, neutralize_formula=False), str_cell(payers_str)],
        [str_cell("Masked Account(s)", style=STYLE_BOLD, neutralize_formula=False), str_cell(", ".join(result["accounts_masked"]) or "N/A", neutralize_formula=False)],
        [str_cell("Input SHA-256", style=STYLE_BOLD, neutralize_formula=False), str_cell(result["input_sha256"], neutralize_formula=False)],
        [str_cell("Derivation SHA-256", style=STYLE_BOLD, neutralize_formula=False), str_cell(result["derivation_hash"], neutralize_formula=False)],
        [blank_cell()],
        # Section A: Schedule D Direct Entry (Lines 1a & 8a)
        [str_cell("1. Schedule D Direct Entry (Exception 1 — Basis Reported to IRS & Zero Adjustments)", style=STYLE_BOLD, neutralize_formula=False)],
        [
            str_cell("Destination", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Lots", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Proceeds (d)", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Cost Basis (e)", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Adjustments (g)", style=STYLE_HEADER, neutralize_formula=False),
            str_cell("Net Gain / (Loss) (h)", style=STYLE_HEADER, neutralize_formula=False),
        ],
    ]
    sd_start = len(s1) + 1
    for bkey in ("sched_d_1a", "sched_d_8a"):
        bs = totals["by_bucket"][bkey]
        s1.append([
            str_cell(BUCKET_LABELS[bkey], neutralize_formula=False),
            _countif_or_int(tab2_name, sched_d_last_row, bkey, bs["lot_count"]),
            _sumif_or_cents(tab2_name, sched_d_last_row, "J", bkey, bs["proceeds_cents"]),
            _sumif_or_cents(tab2_name, sched_d_last_row, "K", bkey, bs["cost_basis_cents"]),
            _sumif_or_cents(tab2_name, sched_d_last_row, "L", bkey, bs["total_adjustment_cents"]),
            _sumif_or_cents(tab2_name, sched_d_last_row, "M", bkey, bs["net_gain_loss_cents"]),
        ])
    sd_end = len(s1)
    sd_tot = totals["sched_d_direct"]
    s1.append([
        str_cell("Total Schedule D Direct (Lines 1a + 8a)", style=STYLE_BOLD, neutralize_formula=False),
        formula_int_cell(f"SUM(B{sd_start}:B{sd_end})", sd_tot["lot_count"], bold=True),
        formula_cents_cell(f"SUM(C{sd_start}:C{sd_end})", sd_tot["proceeds_cents"], bold=True),
        formula_cents_cell(f"SUM(D{sd_start}:D{sd_end})", sd_tot["cost_basis_cents"], bold=True),
        formula_cents_cell(f"SUM(E{sd_start}:E{sd_end})", sd_tot["total_adjustment_cents"], bold=True),
        formula_cents_cell(f"SUM(F{sd_start}:F{sd_end})", sd_tot["net_gain_loss_cents"], bold=True),
    ])
    sd_tot_row = len(s1)

    s1.append([blank_cell()])
    # Section B: Form 8949 Itemized Summary by Box
    s1.append([str_cell("2. Form 8949 Itemized Summary (Adjustments Present or Basis Not Reported to IRS)", style=STYLE_BOLD, neutralize_formula=False)])
    s1.append([
        str_cell("Destination", style=STYLE_HEADER, neutralize_formula=False),
        str_cell("Lots", style=STYLE_HEADER, neutralize_formula=False),
        str_cell("Proceeds (d)", style=STYLE_HEADER, neutralize_formula=False),
        str_cell("Cost Basis (e)", style=STYLE_HEADER, neutralize_formula=False),
        str_cell("Adjustments (g)", style=STYLE_HEADER, neutralize_formula=False),
        str_cell("Net Gain / (Loss) (h)", style=STYLE_HEADER, neutralize_formula=False),
    ])
    f_start = len(s1) + 1
    for bkey in ("f8949_A", "f8949_B", "f8949_C", "f8949_D", "f8949_E", "f8949_F"):
        bs = totals["by_bucket"][bkey]
        s1.append([
            str_cell(BUCKET_LABELS[bkey], neutralize_formula=False),
            _countif_or_int(tab3_name, f8949_last_row, bkey, bs["lot_count"]),
            _sumif_or_cents(tab3_name, f8949_last_row, "H", bkey, bs["proceeds_cents"]),
            _sumif_or_cents(tab3_name, f8949_last_row, "I", bkey, bs["cost_basis_cents"]),
            _sumif_or_cents(tab3_name, f8949_last_row, "K", bkey, bs["total_adjustment_cents"]),
            _sumif_or_cents(tab3_name, f8949_last_row, "L", bkey, bs["net_gain_loss_cents"]),
        ])
    f_end = len(s1)
    f_tot = totals["form_8949_itemized"]
    s1.append([
        str_cell("Total Form 8949 Itemized (Boxes A-F)", style=STYLE_BOLD, neutralize_formula=False),
        formula_int_cell(f"SUM(B{f_start}:B{f_end})", f_tot["lot_count"], bold=True),
        formula_cents_cell(f"SUM(C{f_start}:C{f_end})", f_tot["proceeds_cents"], bold=True),
        formula_cents_cell(f"SUM(D{f_start}:D{f_end})", f_tot["cost_basis_cents"], bold=True),
        formula_cents_cell(f"SUM(E{f_start}:E{f_end})", f_tot["total_adjustment_cents"], bold=True),
        formula_cents_cell(f"SUM(F{f_start}:F{f_end})", f_tot["net_gain_loss_cents"], bold=True),
    ])
    f_tot_row = len(s1)

    # Exceptions line & Grand Partition Tie-Out
    exc_tot = totals["exceptions"]
    s1.append([
        str_cell("Exceptions / CPA Review Required (Tab 4)", style=STYLE_BOLD, neutralize_formula=False),
        int_cell(exc_tot["lot_count"]),
        cents_cell(exc_tot["proceeds_cents"]),
        cents_cell(exc_tot["cost_basis_cents"]),
        cents_cell(exc_tot["total_adjustment_cents"]),
        cents_cell(exc_tot["net_gain_loss_cents"]),
    ])
    exc_row = len(s1)

    all_tot = totals["all_input_lots"]
    s1.append([
        str_cell("Grand Total (Sched D + Form 8949 + Exceptions)", style=STYLE_BOLD, neutralize_formula=False),
        formula_int_cell(f"B{sd_tot_row}+B{f_tot_row}+B{exc_row}", all_tot["lot_count"], bold=True),
        formula_cents_cell(f"C{sd_tot_row}+C{f_tot_row}+C{exc_row}", all_tot["proceeds_cents"], bold=True),
        formula_cents_cell(f"D{sd_tot_row}+D{f_tot_row}+D{exc_row}", all_tot["cost_basis_cents"], bold=True),
        formula_cents_cell(f"E{sd_tot_row}+E{f_tot_row}+E{exc_row}", all_tot["total_adjustment_cents"], bold=True),
        formula_cents_cell(f"F{sd_tot_row}+F{f_tot_row}+F{exc_row}", all_tot["net_gain_loss_cents"], bold=True),
    ])

    s1.append([blank_cell()])
    # Section C: Side-Schedule Pickups
    s1.append([str_cell("3. Mandatory Tax Return Side-Schedule Pickups", style=STYLE_BOLD, neutralize_formula=False)])
    s1.append([
        str_cell("Pickup Item", style=STYLE_HEADER, neutralize_formula=False),
        str_cell("Tax Return Destination", style=STYLE_HEADER, neutralize_formula=False),
        str_cell("Amount", style=STYLE_HEADER, neutralize_formula=False),
    ])
    s1.append([
        str_cell("Form 1099-B Box 4 Federal Income Tax Withheld", neutralize_formula=False),
        str_cell("Form 1040, Line 25b", neutralize_formula=False),
        cents_cell(pickups["box4_federal_tax_withheld_cents"]),
    ])
    s1.append([
        str_cell("Accrued Market Discount Ordinary Interest (IRC § 1276(a)(1))", neutralize_formula=False),
        str_cell("Schedule B / Form 1040, Line 2b", neutralize_formula=False),
        cents_cell(pickups["sched_b_ordinary_interest_cents"]),
    ])
    s1.append([
        str_cell("28% Collectibles Net Gain / (Loss) (Box 3)", neutralize_formula=False),
        str_cell("Schedule D, Line 18 (28% Rate Gain Worksheet)", neutralize_formula=False),
        cents_cell(pickups["collectibles_28pct"]["net_gain_loss_cents"]),
    ])

    s1.append([blank_cell()])
    # Section D: Optional Form 8949 Exception 2 (Code M) Roll-Up
    s1.append([
        str_cell(
            "4. Optional Form 8949 Exception 2 (Code M) Summary by Box (Requires Attaching Full Broker Statement PDF / Form 8453)",
            style=STYLE_BOLD,
            neutralize_formula=False,
        )
    ])
    s1.append([
        str_cell("1099-B Box", style=STYLE_HEADER, neutralize_formula=False),
        str_cell("Lots", style=STYLE_HEADER, neutralize_formula=False),
        str_cell("Proceeds (d)", style=STYLE_HEADER, neutralize_formula=False),
        str_cell("Cost Basis (e)", style=STYLE_HEADER, neutralize_formula=False),
        str_cell("Adjustments (g)", style=STYLE_HEADER, neutralize_formula=False),
        str_cell("Net Gain / (Loss) (h)", style=STYLE_HEADER, neutralize_formula=False),
    ])
    for b in ("A", "B", "C", "D", "E", "F"):
        cm = totals["code_m_by_box"][b]
        if cm["lot_count"] > 0:
            s1.append([
                str_cell(f"Box {b} (Code M Combined)", neutralize_formula=False),
                int_cell(cm["lot_count"]),
                cents_cell(cm["proceeds_cents"]),
                cents_cell(cm["cost_basis_cents"]),
                cents_cell(cm["total_adjustment_cents"]),
                cents_cell(cm["net_gain_loss_cents"]),
            ])

    s1.append([blank_cell()])
    # Section E: Tie-Out Proof & Warnings
    s1.append([str_cell("5. Three-Level Tie-Out Proof", style=STYLE_BOLD, neutralize_formula=False)])
    s1.append([str_cell("Level 1 Row Math Mismatches", neutralize_formula=False), int_cell(tie_out["level1_row_math_mismatches"])])
    s1.append([str_cell("Level 2 Partition Conservation", neutralize_formula=False), str_cell(tie_out["level2_partition_conservation"]["status"], neutralize_formula=False)])
    s1.append([str_cell("Level 3 Broker Summary Reconciliation", neutralize_formula=False), str_cell(tie_out["level3_broker_summary"]["status"], neutralize_formula=False)])

    if result["warnings"]:
        s1.append([blank_cell()])
        s1.append([str_cell("6. Warnings & Audit Notices", style=STYLE_BOLD, neutralize_formula=False)])
        for w in result["warnings"]:
            s1.append([str_cell(w)])

    s1.append([blank_cell()])
    s1.append([str_cell("7. Statutory Authorities & Scope Boundaries", style=STYLE_BOLD, neutralize_formula=False)])
    for cite in result["statutory_citations"]:
        s1.append([str_cell(cite, neutralize_formula=False)])
    for disc in result["scope_disclaimers"]:
        s1.append([str_cell(disc, neutralize_formula=False)])

    sheets: List[Tuple[str, Sequence[Sequence[XlsxCell]], Optional[Sequence[int]]]] = [
        (tab1_name, s1, [54, 14, 18, 18, 18, 20]),
        (tab2_name, sched_d_rows, [14, 10, 10, 12, 34, 10, 14, 14, 14, 16, 16, 16, 16, 26, 38]),
        (tab3_name, f8949_rows, [12, 10, 10, 12, 34, 14, 14, 16, 16, 10, 16, 16, 16, 14, 26, 38]),
        (tab4_name, exc_rows, [12, 34, 14, 14, 16, 16, 30, 56, 26, 38]),
    ]

    fixed_year = int(tax_year) if isinstance(tax_year, int) and 1980 <= tax_year <= 2100 else 2026
    xlsx_bytes = build_xlsx_bytes(sheets, fixed_dt=(fixed_year, 12, 31, 0, 0, 0))
    if dest_path is not None:
        _atomic_write_0600(Path(dest_path), xlsx_bytes)
    return xlsx_bytes


def export_1099b_csv_bundle(result: Dict[str, Any], out_dir: Union[str, Path]) -> Dict[str, str]:
    """Write formula-neutralized CSV splits (`sched_d_direct.csv`, `form_8949_itemized.csv`, `exceptions.csv`)."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    buckets = result["buckets"]

    def _write_csv(filename: str, headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(headers)
        for r in rows:
            w.writerow([_csv_safe_cell(c) for c in r])
        dest = out / filename
        _atomic_write_0600(dest, buf.getvalue().encode("utf-8"))
        return str(dest)

    sd_items = buckets["sched_d_1a"] + buckets["sched_d_8a"]
    sd_path = _write_csv(
        "sched_d_direct.csv",
        ["bucket", "box", "term", "lot_id", "description", "symbol", "cusip", "date_acquired", "date_sold", "proceeds", "cost_basis", "adjustment", "gain_loss", "source_file", "source_row", "advisory_flags"],
        [
            [
                x["bucket"], x["form_8949_box"], x["resolved_term"], x["lot_id"], x["description"],
                x["symbol"], x["cusip"], x["date_acquired"], x["date_sold"],
                f"{Decimal(x['proceeds_cents']) / Decimal(100):.2f}",
                f"{Decimal(x['cost_basis_cents'] or 0) / Decimal(100):.2f}",
                f"{Decimal(x['total_adjustment_cents']) / Decimal(100):.2f}",
                f"{Decimal(x['form_8949_gain_loss_cents'] or 0) / Decimal(100):.2f}",
                x["source_file"], x["source_row"],
                "; ".join(x.get("advisory_flags") or ()),
            ]
            for x in sd_items
        ],
    )

    f8949_items = (
        buckets["f8949_A"] + buckets["f8949_B"] + buckets["f8949_C"]
        + buckets["f8949_D"] + buckets["f8949_E"] + buckets["f8949_F"]
    )
    f8949_path = _write_csv(
        "form_8949_itemized.csv",
        ["bucket", "box", "term", "lot_id", "description", "date_acquired", "date_sold", "proceeds", "cost_basis", "adjustment_codes", "adjustment", "gain_loss", "sched_b_ordinary_interest", "is_collectible_28pct", "source_file", "source_row", "advisory_flags"],
        [
            [
                x["bucket"], x["form_8949_box"], x["resolved_term"], x["lot_id"], x["description"],
                x["date_acquired"], x["date_sold"],
                f"{Decimal(x['proceeds_cents']) / Decimal(100):.2f}",
                f"{Decimal(x['cost_basis_cents'] or 0) / Decimal(100):.2f}",
                x["adjustment_codes"],
                f"{Decimal(x['total_adjustment_cents']) / Decimal(100):.2f}",
                f"{Decimal(x['form_8949_gain_loss_cents'] or 0) / Decimal(100):.2f}",
                f"{Decimal(x['sched_b_ordinary_interest_cents']) / Decimal(100):.2f}",
                "YES" if x["is_collectible_28pct"] else "NO",
                x["source_file"], x["source_row"],
                "; ".join(x.get("advisory_flags") or ()),
            ]
            for x in f8949_items
        ],
    )

    exc_path = _write_csv(
        "exceptions.csv",
        ["lot_id", "description", "date_acquired", "date_sold", "proceeds", "cost_basis", "exception_reasons", "remediation_note", "source_file", "source_row", "advisory_flags"],
        [
            [
                x["lot_id"], x["description"], x["date_acquired"], x["date_sold"],
                f"{Decimal(x['proceeds_cents']) / Decimal(100):.2f}",
                f"{Decimal(x['cost_basis_cents']) / Decimal(100):.2f}" if x["cost_basis_cents"] is not None else "MISSING",
                "; ".join(x["exception_reasons"]),
                x["remediation_note"],
                x["source_file"], x["source_row"],
                "; ".join(x.get("advisory_flags") or ()),
            ]
            for x in buckets["exceptions"]
        ],
    )

    return {
        "sched_d_direct_csv": sd_path,
        "form_8949_itemized_csv": f8949_path,
        "exceptions_csv": exc_path,
    }


_BOX_TO_TXF_CODE: Dict[str, str] = {
    "A": "N321",
    "B": "N711",
    "C": "N712",
    "D": "N323",
    "E": "N713",
    "F": "N714",
}


def _iso_to_txf_date(d: str) -> str:
    parsed = _parse_iso_date(d)
    if parsed is not None:
        return parsed.strftime("%m/%d/%Y")
    return d or "Various"


def export_1099b_txf(
    result: Dict[str, Any],
    *,
    include_sched_d_clean: bool = False,
) -> Tuple[str, List[Dict[str, Any]]]:
    """
    Lossless TXF v042 exporter.

    TXF v042 Record Format 5 can ONLY encode clean lots and pure wash-sale (`W`) adjustments.
    Any lot with non-wash-sale adjustment codes (`D`, `B`, `L`, `E`, `O`, `Q`, `Z`, `Y`),
    non-wash-sale adjustment cents, or 28% collectibles is REFUSED from TXF output and
    returned in `refused_lots` so adjustments are NEVER silently dropped!
    """
    buckets = result["buckets"]
    candidates: List[Dict[str, Any]] = []
    if include_sched_d_clean:
        candidates.extend(buckets["sched_d_1a"])
        candidates.extend(buckets["sched_d_8a"])
    for bk in ("f8949_A", "f8949_B", "f8949_C", "f8949_D", "f8949_E", "f8949_F"):
        candidates.extend(buckets[bk])

    out_lines: List[str] = [
        "V042",
        "ALocalCPA",
        f"D{datetime.date.today().strftime('%m/%d/%Y')}",
        "^",
    ]
    refused: List[Dict[str, Any]] = []

    for item in candidates:
        codes = set(item["adjustment_codes_list"])
        non_wash_codes = codes - {"W"}
        non_wash_cents = (
            int(item["market_discount_col_g_cents"])
            + int(item["box7_col_g_cents"])
            + int(item["supplemental_basis_col_g_cents"])
            + int(item["other_adjustment_col_g_cents"])
        )
        if non_wash_codes or non_wash_cents != 0 or item.get("is_collectible_28pct"):
            refused.append({
                "lot_id": item["lot_id"],
                "description": item["description"],
                "form_8949_box": item["form_8949_box"],
                "adjustment_codes": item["adjustment_codes"],
                "reason": "TXF v042 cannot represent non-wash-sale Form 8949 adjustment codes or 28% collectibles without data loss.",
            })
            continue

        txf_code = _BOX_TO_TXF_CODE.get(item["form_8949_box"])
        if not txf_code:
            refused.append({
                "lot_id": item["lot_id"],
                "description": item["description"],
                "reason": f"Unmappable Form 8949 box: {item['form_8949_box']!r}",
            })
            continue

        # TXF Record Format 4/5: Cost Basis FIRST, Proceeds SECOND, Wash Sale THIRD!
        basis_str = f"{Decimal(item['cost_basis_cents'] or 0) / Decimal(100):.2f}"
        proc_str = f"{Decimal(item['proceeds_cents']) / Decimal(100):.2f}"
        wash_c = int(item["wash_sale_col_g_cents"])

        out_lines.extend([
            "TD",
            txf_code,
            "C1",
            "L1",
            f"P{item['description']}",
            f"D{_iso_to_txf_date(item['date_acquired'])}",
            f"D{_iso_to_txf_date(item['date_sold'])}",
            f"${basis_str}",
            f"${proc_str}",
        ])
        if wash_c != 0:
            out_lines.append(f"${Decimal(wash_c) / Decimal(100):.2f}")
        out_lines.append("^")

    return ("\n".join(out_lines) + "\n", refused)


def render_1099b_markdown(result: Dict[str, Any]) -> str:
    """Render a concise CPA-ready Markdown summary memo."""
    totals = result["totals"]
    pickups = result["pickups"]
    tie = result["tie_out"]
    lines: List[str] = [
        f"# Consolidated 1099-B -> Schedule D / Form 8949 Split Summary",
        "",
        f"- **Overall Status:** `{result['overall_status']}`",
        f"- **Tax Year:** `{result.get('tax_year') or 'Unspecified'}` | **Source Trust:** `{result['source_trust']}` | **Preset:** `{result['broker_preset']}`",
        f"- **Masked Account(s):** {', '.join(result['accounts_masked']) or 'N/A'}",
        f"- **Derivation SHA-256:** `{result['derivation_hash'][:16]}...`",
        "",
        "## 1. Schedule D Direct Entry (Lines 1a & 8a — Basis Reported, Zero Adjustments)",
        "",
        "| Destination | Lots | Proceeds | Cost Basis | Adjustments | Net Gain / (Loss) |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for bk in ("sched_d_1a", "sched_d_8a"):
        bs = totals["by_bucket"][bk]
        lines.append(
            f"| {BUCKET_LABELS[bk]} | {bs['lot_count']} | {bs['proceeds_formatted']} | "
            f"{bs['cost_basis_formatted']} | {bs['total_adjustment_formatted']} | {bs['net_gain_loss_formatted']} |"
        )
    sd_t = totals["sched_d_direct"]
    lines.append(
        f"| **Total Schedule D Direct** | **{sd_t['lot_count']}** | **{sd_t['proceeds_formatted']}** | "
        f"**{sd_t['cost_basis_formatted']}** | **{sd_t['total_adjustment_formatted']}** | **{sd_t['net_gain_loss_formatted']}** |"
    )

    lines.extend([
        "",
        "## 2. Form 8949 Itemized Required (Adjustments or Basis Not Reported)",
        "",
        "| Destination | Lots | Proceeds | Cost Basis | Adjustments | Net Gain / (Loss) |",
        "|---|---:|---:|---:|---:|---:|",
    ])
    for bk in ("f8949_A", "f8949_B", "f8949_C", "f8949_D", "f8949_E", "f8949_F"):
        bs = totals["by_bucket"][bk]
        if bs["lot_count"] > 0:
            lines.append(
                f"| {BUCKET_LABELS[bk]} | {bs['lot_count']} | {bs['proceeds_formatted']} | "
                f"{bs['cost_basis_formatted']} | {bs['total_adjustment_formatted']} | {bs['net_gain_loss_formatted']} |"
            )
    f_t = totals["form_8949_itemized"]
    lines.append(
        f"| **Total Form 8949 Itemized** | **{f_t['lot_count']}** | **{f_t['proceeds_formatted']}** | "
        f"**{f_t['cost_basis_formatted']}** | **{f_t['total_adjustment_formatted']}** | **{f_t['net_gain_loss_formatted']}** |"
    )

    lines.extend([
        "",
        "## 3. Side-Schedule Pickups & Tie-Out Proof",
        "",
        f"- **Box 4 Federal Tax Withheld (Form 1040 Line 25b):** {pickups['box4_federal_tax_withheld_formatted']}",
        f"- **Accrued Market Discount Interest Pickup (Schedule B / 1040 Line 2b):** {pickups['sched_b_ordinary_interest_formatted']}",
        f"- **28% Collectibles Net Gain/(Loss) (Schedule D Line 18):** {pickups['collectibles_28pct']['net_gain_loss_formatted']} ({pickups['collectibles_28pct']['lot_count']} lot(s))",
        f"- **Level 1 Row Math Mismatches:** {tie['level1_row_math_mismatches']}",
        f"- **Level 2 Partition Conservation:** `{tie['level2_partition_conservation']['status']}` ($0.00)",
        f"- **Level 3 Broker Summary Reconciliation:** `{tie['level3_broker_summary']['status']}`",
        f"- **Exceptions Requiring CPA Review:** {totals['exceptions']['lot_count']}",
    ])

    exc_list = result["buckets"]["exceptions"]
    if exc_list:
        lines.extend([
            "",
            "## 4. Exceptions Requiring CPA Review",
            "",
            "| Lot ID | Description | Acquired | Sold | Reason(s) |",
            "|---|---|---|---|---|",
        ])
        for ex in exc_list:
            lines.append(
                f"| {ex['lot_id']} | {ex['description']} | {ex['date_acquired']} | {ex['date_sold']} | "
                f"{', '.join(ex['exception_reasons'])} |"
            )

    if result["warnings"]:
        sec_num = 5 if exc_list else 4
        lines.extend(["", f"## {sec_num}. Warnings & Audit Notices", ""])
        for w in result["warnings"]:
            lines.append(f"- {w}")

    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# MCP Tool Definitions (Read-Only `split_1099b_statement` + Write-Gated `export_1099b_workpaper`)
# ---------------------------------------------------------------------------

_SHARED_1099B_INPUT_PROPS: Dict[str, Any] = {
    "lots": {
        "type": "array",
        "description": (
            "Structured array of 1099-B lot objects extracted from any brokerage PDF/statement. "
            "Each item accepts description, date_acquired, date_sold, proceeds (or proceeds_cents), "
            "cost_basis (or cost_basis_cents), term ('short'|'long'|'unknown'), basis_reported_to_irs (bool|null), "
            "wash_sale, market_discount, other_adjustment, adjustment_codes, reported_gain_loss, "
            "supplemental_basis, federal_tax_withheld, is_ordinary, is_collectible_28pct, is_qof, "
            "is_qsbs_1202, gross_proceeds_reported, loss_not_allowed_box7, is_section_1256, is_digital_asset_1099da, "
            "holding_period_tacked (set true ONLY when broker term legitimately overrides date math via IRC § 1223(3) wash-sale tacking)."
        ),
        "items": {"type": "object"},
    },
    "csv_text": {
        "type": "string",
        "description": "In-memory CSV text from a brokerage 1099-B or Realized Gain/Loss export.",
    },
    "txf_text": {
        "type": "string",
        "description": "In-memory legacy TXF v042 brokerage export text.",
    },
    "file_path": {
        "type": "string",
        "description": "Path to a .csv, .xlsx, .txf, or .json file strictly inside LOCAL_CPA_HOME.",
    },
    "broker": {
        "type": "string",
        "enum": sorted(SUPPORTED_BROKERS),
        "default": "auto",
        "description": "Broker CSV/XLSX preset (default 'auto').",
    },
    "tax_year": {
        "type": "integer",
        "description": "Target tax year (e.g. 2025 or 2026) used to catch out-of-period sales.",
    },
    "broker_summary": {
        "type": "object",
        "description": (
            "Optional broker-reported 1099-B summary totals for Level 3 $0.00 reconciliation "
            "(e.g. {'by_box': {'A': {'proceeds': '10000.00', 'cost_basis': '8000.00', 'wash_sale': '500.00'}}, 'grand_total': {...}})."
        ),
    },
    "source_trust": {
        "type": "string",
        "enum": ["OFFICIAL_1099B", "UNOFFICIAL_GAIN_LOSS_CSV"],
        "description": "Optional explicit override for source trustworthiness classification.",
    },
}

TAX_1099B_READ_TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "split_1099b_statement",
        "description": (
            "100% read-only deterministic Consolidated 1099-B -> Schedule D (Lines 1a/8a) vs. Form 8949 (Boxes A-F) "
            "splitter and 3-level exact integer-cent tie-out engine. Accepts structured JSON `lots` + `broker_summary` "
            "(extracted from any brokerage PDF), `csv_text`, `txf_text`, or a confined `.csv`/`.xlsx`/`.txf`/`.json` `file_path`. "
            "Enforces Schedule D Exception 1 disqualifiers, IRC § 1276(a)(1) market discount cap + Schedule B pickup, "
            "Rev. Rul. 66-7 holding periods, and PII scrubbing. Never writes files to disk."
        ),
        "inputSchema": {
            "type": "object",
            "properties": dict(_SHARED_1099B_INPUT_PROPS),
        },
    },
]

TAX_1099B_WRITE_TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "export_1099b_workpaper",
        "description": (
            "Write-gated deterministic exporter that runs the 1099-B splitter and writes a standardized 4-tab "
            "live-formula Excel CPA workpaper (.xlsx) strictly inside LOCAL_CPA_HOME/exports/1099b/ using a plain "
            "basename (`output_filename`). Never touches ledger.sqlite or books.sqlite."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **dict(_SHARED_1099B_INPUT_PROPS),
                "output_filename": {
                    "type": "string",
                    "description": "Plain filename ending in .xlsx (no path separators or '..', e.g. 'client_2025_1099b_split.xlsx').",
                },
                "summary_only": {
                    "type": "boolean",
                    "default": False,
                    "description": "If true, omit individual lot rows from Tabs 2-3 for huge HFT files (>25,000 lots).",
                },
            },
            "required": ["output_filename"],
        },
    },
]

TAX_1099B_TOOL_DEFINITIONS: List[Dict[str, Any]] = (
    TAX_1099B_READ_TOOL_DEFINITIONS + TAX_1099B_WRITE_TOOL_DEFINITIONS
)
