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


# ---------------------------------------------------------------------------
# Pure-Decimal / Integer-Cent Multi-Niche Capital Gain & Digital Asset Helpers
#   1. FifoLotLedger / reconcile_fifo_lots (Rev. Proc. 2024-28, Rev. Rul. 2023-14, Form 1099-DA, RSU W-2)
#   2. scan_wash_sales_1091 (IRC § 1091, IRC § 1223(3), Rev. Rul. 2008-5 IRA permanent disallowance)
#   3. calc_section_1256_summary (IRC § 1256(a)(1)-(3) 40% ST / 60% LT + § 1256(a)(2) prior Dec 31 MTM)
#   4. calc_capital_loss_carryover_1212b (IRC §§ 1211(b), 1212(b) ST-before-LT absorption)
# ---------------------------------------------------------------------------

_SPOT_DIGITAL_ASSET_SYMBOLS = frozenset(
    {
        "BTC",
        "ETH",
        "SOL",
        "ADA",
        "DOT",
        "AVAX",
        "MATIC",
        "POL",
        "ATOM",
        "DOGE",
        "LTC",
        "XRP",
        "LINK",
        "UNI",
        "USDC",
        "USDT",
    }
)
_IRA_ACCOUNT_TYPES = frozenset(
    {
        "ira",
        "traditional_ira",
        "trad_ira",
        "roth_ira",
        "roth",
        "sep_ira",
        "simple_ira",
        "rollover_ira",
        "hsa",
    }
)
_IRA_ACCOUNT_NAME_RE = re.compile(
    r"\b(?:ROTH\s+IRA|TRAD(?:ITIONAL)?\s+IRA|ROLLOVER\s+IRA|SEP\s+IRA|SIMPLE\s+IRA|IRA|HSA)\b",
    re.IGNORECASE,
)


def _strict_dec(val: Any, field_name: str = "value") -> Decimal:
    """Parse an exact Decimal quantity or dollar amount without floating-point drift."""
    if isinstance(val, Decimal):
        if not val.is_finite():
            raise ValueError(f"Non-finite Decimal for {field_name}: {val!r}")
        return val
    if isinstance(val, bool) or val is None:
        raise ValueError(f"Invalid numeric {field_name}: {val!r}")
    if isinstance(val, float):
        raise ValueError(
            f"Float not allowed for {field_name} ({val!r}); pass Decimal, int, or decimal string."
        )
    s = str(val).replace("$", "").replace(",", "").strip()
    try:
        d = Decimal(s)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid Decimal for {field_name}: {val!r}") from exc
    if not d.is_finite():
        raise ValueError(f"Non-finite Decimal for {field_name}: {val!r}")
    return d


def _coerce_money_cents(
    dollar_val: Any = None,
    cents_val: Optional[int] = None,
    *,
    field_name: str = "amount",
    default: Optional[int] = None,
) -> int:
    """Resolve either an integer `*_cents` argument or an exact Decimal/string dollar value into integer cents."""
    if cents_val is not None:
        if isinstance(cents_val, bool) or not isinstance(cents_val, int):
            raise ValueError(f"{field_name}_cents must be an exact integer, got {cents_val!r}")
        return int(cents_val)
    if dollar_val is not None and str(dollar_val).strip() != "":
        if isinstance(dollar_val, float):
            raise ValueError(
                f"Float not allowed for {field_name} ({dollar_val!r}); pass integer cents, Decimal, or string."
            )
        cents, _sub, err = parse_exact_cents(dollar_val, allow_blank=False)
        if err or cents is None:
            raise ValueError(f"Invalid {field_name}: {err or dollar_val!r}")
        return int(cents)
    if default is not None:
        return default
    raise ValueError(f"Missing required monetary value for {field_name}.")


def _cents_to_dec(cents: int) -> Decimal:
    return (Decimal(int(cents)) / Decimal("100")).quantize(Decimal("0.01"))


def _require_iso_date_str(raw: Any, field_name: str) -> str:
    d = _parse_iso_date(str(raw or "").strip())
    if d is None:
        raise ValueError(f"Invalid ISO date for {field_name}: {raw!r} (expected YYYY-MM-DD).")
    return d.isoformat()


@dataclass
class _OpenFifoLot:
    lot_id: str
    account: str
    symbol: str
    acq_date: str
    seq: int
    original_qty: Decimal
    remaining_qty: Decimal
    original_basis_cents: int
    remaining_basis_cents: int
    source_type: str = "buy"
    broker_reported_basis_cents: Optional[int] = None
    is_digital_asset: bool = False
    holding_period_tacked: bool = False
    capitalized_transfer_fee_cents: int = 0
    origin_lot_id: str = ""


class FifoLotLedger:
    """
    Strict Chronological Per-Account / Per-Wallet FIFO Cost-Basis & Lot Engine
    (`Rev. Proc. 2024-28`, `Treas. Reg. § 1.1012-1(j)`, `Rev. Rul. 2023-14`, `Form 1099-DA`).

    Invariants:
      - Per-wallet / per-account lot isolation: lots in Wallet A are never co-mingled with Wallet B
        unless explicitly moved via a non-taxable `transfer(...)`.
      - Strict chronological consumption ordered by `(acq_date, seq)` within each `(account, symbol)`
        queue so older lots arriving via self-custody transfer are consumed ahead of newer lots.
      - Exact Decimal quantities (supports 8–18 decimal fractional crypto) and exact integer-cent
        proportional basis conservation (`$0.00` rounding drift across arbitrary partial fills).
    """

    def __init__(self) -> None:
        self._seq_counter: int = 0
        self._queues: Dict[Tuple[str, str], List[_OpenFifoLot]] = {}
        self.dispositions: List[Dict[str, Any]] = []
        self.transfers: List[Dict[str, Any]] = []
        self.staking_income_events: List[Dict[str, Any]] = []

    def _next_seq(self) -> int:
        self._seq_counter += 1
        return self._seq_counter

    @staticmethod
    def _norm_key(account: str, symbol: str) -> Tuple[str, str]:
        acct = str(account or "").strip() or "default"
        sym = str(symbol or "").strip().upper()
        if not sym:
            raise ValueError("Asset symbol is required.")
        return acct, sym

    def _insert_open_lot(self, lot: _OpenFifoLot) -> None:
        key = (lot.account, lot.symbol)
        q = self._queues.setdefault(key, [])
        q.append(lot)
        q.sort(key=lambda x: (x.acq_date, x.seq))

    def add_lot(
        self,
        account: str,
        symbol: str,
        acq_date: Any,
        qty: Any,
        cost_basis: Any = None,
        *,
        cost_basis_cents: Optional[int] = None,
        fee: Any = None,
        fee_cents: Optional[int] = None,
        lot_id: Optional[str] = None,
        source_type: str = "buy",
        broker_reported_basis: Any = None,
        broker_reported_basis_cents: Optional[int] = None,
        is_digital_asset: Optional[bool] = None,
        holding_period_tacked: bool = False,
    ) -> Dict[str, Any]:
        acct, sym = self._norm_key(account, symbol)
        adate = _require_iso_date_str(acq_date, "acq_date")
        q_dec = _strict_dec(qty, "qty")
        if q_dec <= Decimal("0"):
            raise ValueError(f"Lot qty must be > 0, got {q_dec}")
        base_c = _coerce_money_cents(cost_basis, cost_basis_cents, field_name="cost_basis")
        add_fee_c = _coerce_money_cents(fee, fee_cents, field_name="fee", default=0)
        if base_c < 0 or add_fee_c < 0:
            raise ValueError("cost_basis and purchase fee must be non-negative.")
        tot_basis_c = base_c + add_fee_c

        brk_c: Optional[int] = None
        if broker_reported_basis is not None or broker_reported_basis_cents is not None:
            brk_c = _coerce_money_cents(
                broker_reported_basis,
                broker_reported_basis_cents,
                field_name="broker_reported_basis",
            )

        is_da = (
            bool(is_digital_asset)
            if is_digital_asset is not None
            else (sym in _SPOT_DIGITAL_ASSET_SYMBOLS or source_type == "staking_reward")
        )
        seq = self._next_seq()
        lid = str(lot_id or f"lot-{seq:04d}")
        lot = _OpenFifoLot(
            lot_id=lid,
            account=acct,
            symbol=sym,
            acq_date=adate,
            seq=seq,
            original_qty=q_dec,
            remaining_qty=q_dec,
            original_basis_cents=tot_basis_c,
            remaining_basis_cents=tot_basis_c,
            source_type=source_type,
            broker_reported_basis_cents=brk_c,
            is_digital_asset=is_da,
            holding_period_tacked=bool(holding_period_tacked),
            origin_lot_id=lid,
        )
        self._insert_open_lot(lot)
        return {
            "lot_id": lid,
            "account": acct,
            "symbol": sym,
            "acq_date": adate,
            "qty": q_dec,
            "cost_basis_cents": tot_basis_c,
            "cost_basis": _cents_to_dec(tot_basis_c),
            "source_type": source_type,
            "is_digital_asset": is_da,
        }

    def add_rsu_vest(
        self,
        account: str,
        symbol: str,
        vest_date: Any,
        qty: Any,
        *,
        vest_fmv_per_share: Any = None,
        w2_vest_fmv: Any = None,
        w2_vest_fmv_cents: Optional[int] = None,
        broker_reported_basis: Any = None,
        broker_reported_basis_cents: Optional[int] = 0,
        lot_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Record an RSU vest lot at W-2 ordinary-income vest FMV (preventing $0-basis double taxation)."""
        q_dec = _strict_dec(qty, "qty")
        if q_dec <= Decimal("0"):
            raise ValueError("RSU vest qty must be > 0.")
        if vest_fmv_per_share is not None:
            px = _strict_dec(vest_fmv_per_share, "vest_fmv_per_share")
            if px < Decimal("0"):
                raise ValueError("vest_fmv_per_share must be non-negative.")
            fmv_c = int((q_dec * px * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        else:
            fmv_c = _coerce_money_cents(w2_vest_fmv, w2_vest_fmv_cents, field_name="w2_vest_fmv")
        return self.add_lot(
            account,
            symbol,
            vest_date,
            q_dec,
            cost_basis_cents=fmv_c,
            lot_id=lot_id,
            source_type="rsu_vest",
            broker_reported_basis=broker_reported_basis,
            broker_reported_basis_cents=broker_reported_basis_cents,
            is_digital_asset=False,
        )

    def add_staking_reward(
        self,
        account: str,
        symbol: str,
        reward_date: Any,
        qty: Any,
        *,
        receipt_fmv: Any = None,
        receipt_fmv_cents: Optional[int] = None,
        fmv_per_unit: Any = None,
        lot_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Record a digital-asset staking/validation reward under `Rev. Rul. 2023-14`:
          1. Recognizes ordinary gross income at receipt FMV when dominion & control is gained.
          2. Establishes a per-wallet FIFO lot with cost basis equal to that exact receipt FMV.
        """
        rdate = _require_iso_date_str(reward_date, "reward_date")
        q_dec = _strict_dec(qty, "qty")
        if q_dec <= Decimal("0"):
            raise ValueError("Staking reward qty must be > 0.")
        if fmv_per_unit is not None:
            px = _strict_dec(fmv_per_unit, "fmv_per_unit")
            if px < Decimal("0"):
                raise ValueError("fmv_per_unit must be non-negative.")
            fmv_c = int((q_dec * px * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        else:
            fmv_c = _coerce_money_cents(receipt_fmv, receipt_fmv_cents, field_name="receipt_fmv")
        created = self.add_lot(
            account,
            symbol,
            rdate,
            q_dec,
            cost_basis_cents=fmv_c,
            lot_id=lot_id,
            source_type="staking_reward",
            is_digital_asset=True,
        )
        pickup = {
            "lot_id": created["lot_id"],
            "account": created["account"],
            "symbol": created["symbol"],
            "reward_date": rdate,
            "qty": q_dec,
            "ordinary_income_cents": fmv_c,
            "ordinary_income": _cents_to_dec(fmv_c),
            "ordinary_income_formatted": _fmt_cents(fmv_c),
            "authority": "Rev. Rul. 2023-14 (Ordinary income at dominion & control establishes tax basis)",
        }
        self.staking_income_events.append(pickup)
        return {**created, "ordinary_income_cents": fmv_c, "ordinary_income": _cents_to_dec(fmv_c)}

    def _consume_fifo_slices(
        self,
        account: str,
        symbol: str,
        qty_needed: Decimal,
    ) -> List[Dict[str, Any]]:
        acct, sym = self._norm_key(account, symbol)
        q = self._queues.get((acct, sym), [])
        avail = sum((l.remaining_qty for l in q), Decimal("0"))
        if qty_needed > avail:
            raise ValueError(
                f"Insufficient FIFO balance in account {acct!r} for {sym}: "
                f"requested {qty_needed}, available {avail}."
            )
        q.sort(key=lambda x: (x.acq_date, x.seq))
        rem = qty_needed
        slices: List[Dict[str, Any]] = []
        while rem > Decimal("0") and q:
            head = q[0]
            take = min(rem, head.remaining_qty)
            if take == head.remaining_qty:
                part_basis_c = head.remaining_basis_cents
                part_brk_c = head.broker_reported_basis_cents
                q.pop(0)
            else:
                part_basis_c = int(
                    ((Decimal(head.remaining_basis_cents) * take) / head.remaining_qty).quantize(
                        Decimal("1"), rounding=ROUND_HALF_UP
                    )
                )
                part_brk_c = None
                if head.broker_reported_basis_cents is not None:
                    part_brk_c = int(
                        ((Decimal(head.broker_reported_basis_cents) * take) / head.remaining_qty).quantize(
                            Decimal("1"), rounding=ROUND_HALF_UP
                        )
                    )
                    head.broker_reported_basis_cents -= part_brk_c
                head.remaining_qty -= take
                head.remaining_basis_cents -= part_basis_c
            slices.append(
                {
                    "lot_id": head.lot_id,
                    "origin_lot_id": head.origin_lot_id or head.lot_id,
                    "acq_date": head.acq_date,
                    "qty": take,
                    "basis_cents": part_basis_c,
                    "broker_reported_basis_cents": part_brk_c,
                    "source_type": head.source_type,
                    "is_digital_asset": head.is_digital_asset,
                    "holding_period_tacked": head.holding_period_tacked,
                    "capitalized_transfer_fee_cents": head.capitalized_transfer_fee_cents,
                }
            )
            rem -= take
        return slices

    def transfer(
        self,
        from_account: str,
        to_account: str,
        symbol: str,
        transfer_date: Any,
        qty: Any,
        *,
        fee: Any = None,
        fee_cents: Optional[int] = None,
        fee_in_asset_qty: Any = None,
        fee_fmv: Any = None,
        fee_fmv_cents: Optional[int] = None,
        transfer_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Execute a non-taxable self-custody / wallet-to-wallet transfer (`Rev. Proc. 2024-28` /
        `Form 1099-DA` basis recovery):
          - Consumes `qty` from `(from_account, symbol)` in strict chronological FIFO order.
          - Carries each slice's original `acq_date` and cost basis into `(to_account, symbol)`.
          - Capitalizes outbound withdrawal fee (`fee` / `fee_cents`) pro-rata into transferred
            lot basis (`IRC § 1012`), preserving `$0.00` penny conservation.
          - If an in-kind crypto network fee (`fee_in_asset_qty`) is paid:
              * When `fee_fmv` / `fee_fmv_cents` is provided, disposes of `fee_in_asset_qty` at
                `fee_fmv` (`IRC § 1001`) and capitalizes `fee_fmv` into the transferred lot(s).
              * When no `fee_fmv` is provided, consumes `qty + fee_in_asset_qty` and carries
                100% of consumed basis onto `qty` received in `to_account`.
        """
        src_acct, sym = self._norm_key(from_account, symbol)
        dst_acct, _ = self._norm_key(to_account, symbol)
        if src_acct == dst_acct:
            raise ValueError("from_account and to_account must be distinct for a wallet transfer.")
        tdate = _require_iso_date_str(transfer_date, "transfer_date")
        q_dec = _strict_dec(qty, "qty")
        if q_dec <= Decimal("0"):
            raise ValueError("Transfer qty must be > 0.")

        cash_fee_c = _coerce_money_cents(fee, fee_cents, field_name="fee", default=0)
        if cash_fee_c < 0:
            raise ValueError("Outbound transfer fee must be non-negative.")

        in_kind_qty = _strict_dec(fee_in_asset_qty, "fee_in_asset_qty") if fee_in_asset_qty is not None else Decimal("0")
        if in_kind_qty < Decimal("0"):
            raise ValueError("fee_in_asset_qty cannot be negative.")

        fee_disp_record: Optional[Dict[str, Any]] = None
        extra_basis_from_in_kind_c = 0

        if in_kind_qty > Decimal("0") and (fee_fmv is not None or fee_fmv_cents is not None):
            fmv_c = _coerce_money_cents(fee_fmv, fee_fmv_cents, field_name="fee_fmv")
            fee_disp_record = self.sell(
                src_acct,
                sym,
                tdate,
                in_kind_qty,
                proceeds_cents=fmv_c,
                basis_reported_to_irs=False,
                reported_on_1099b=False,
                sale_id=f"{transfer_id or 'xfer'}-gas-fee",
            )
            extra_basis_from_in_kind_c = fmv_c
            slices = self._consume_fifo_slices(src_acct, sym, q_dec)
        elif in_kind_qty > Decimal("0"):
            raw_slices = self._consume_fifo_slices(src_acct, sym, q_dec + in_kind_qty)
            tot_consumed_qty = q_dec + in_kind_qty
            # Scale slice quantities proportionally to received `q_dec` while carrying 100% of consumed basis
            rem_q = q_dec
            slices = []
            for idx, sl in enumerate(raw_slices):
                if idx == len(raw_slices) - 1:
                    scaled_q = rem_q
                else:
                    scaled_q = (sl["qty"] * q_dec) / tot_consumed_qty
                    rem_q -= scaled_q
                slices.append({**sl, "qty": scaled_q})
        else:
            slices = self._consume_fifo_slices(src_acct, sym, q_dec)

        total_cap_fee_c = cash_fee_c + extra_basis_from_in_kind_c
        carried_basis_c = sum(int(s["basis_cents"]) for s in slices)

        rem_fee_c = total_cap_fee_c
        rem_qty_for_fee = q_dec
        transferred_lots: List[Dict[str, Any]] = []
        for idx, sl in enumerate(slices):
            if sl["acq_date"] > tdate:
                raise ValueError(
                    f"Cannot transfer lot {sl['lot_id']} acquired {sl['acq_date']} on earlier transfer_date {tdate}."
                )
            if idx == len(slices) - 1:
                alloc_fee_c = rem_fee_c
            else:
                alloc_fee_c = int(
                    ((Decimal(rem_fee_c) * sl["qty"]) / rem_qty_for_fee).quantize(
                        Decimal("1"), rounding=ROUND_HALF_UP
                    )
                )
                rem_fee_c -= alloc_fee_c
                rem_qty_for_fee -= sl["qty"]

            new_basis_c = int(sl["basis_cents"]) + alloc_fee_c
            seq = self._next_seq()
            new_lid = f"{sl['lot_id']}-xfer-{seq}"
            new_lot = _OpenFifoLot(
                lot_id=new_lid,
                account=dst_acct,
                symbol=sym,
                acq_date=sl["acq_date"],
                seq=seq,
                original_qty=sl["qty"],
                remaining_qty=sl["qty"],
                original_basis_cents=new_basis_c,
                remaining_basis_cents=new_basis_c,
                source_type="transfer_in",
                is_digital_asset=bool(sl["is_digital_asset"]),
                holding_period_tacked=bool(sl["holding_period_tacked"]),
                capitalized_transfer_fee_cents=int(sl["capitalized_transfer_fee_cents"]) + alloc_fee_c,
                origin_lot_id=str(sl["origin_lot_id"]),
            )
            self._insert_open_lot(new_lot)
            transferred_lots.append(
                {
                    "new_lot_id": new_lid,
                    "origin_lot_id": sl["origin_lot_id"],
                    "acq_date": sl["acq_date"],
                    "qty": sl["qty"],
                    "carried_basis_cents": int(sl["basis_cents"]),
                    "capitalized_fee_cents": alloc_fee_c,
                    "new_basis_cents": new_basis_c,
                }
            )

        rec = {
            "transfer_id": str(transfer_id or f"xfer-{len(self.transfers) + 1:04d}"),
            "from_account": src_acct,
            "to_account": dst_acct,
            "symbol": sym,
            "transfer_date": tdate,
            "qty": q_dec,
            "taxable": False,
            "realized_gain_loss_cents": 0,
            "carried_basis_cents": carried_basis_c,
            "capitalized_withdrawal_fee_cents": total_cap_fee_c,
            "total_transferred_basis_cents": carried_basis_c + total_cap_fee_c,
            "total_transferred_basis": _cents_to_dec(carried_basis_c + total_cap_fee_c),
            "in_kind_fee_disposition": fee_disp_record,
            "transferred_slices": transferred_lots,
        }
        self.transfers.append(rec)
        return rec

    def sell(
        self,
        account: str,
        symbol: str,
        date_sold: Any,
        qty: Any,
        proceeds: Any = None,
        *,
        proceeds_cents: Optional[int] = None,
        selling_fee: Any = None,
        selling_fee_cents: Optional[int] = None,
        basis_reported_to_irs: bool = False,
        reported_on_1099b: bool = True,
        is_digital_asset: Optional[bool] = None,
        broker_reported_basis: Any = None,
        broker_reported_basis_cents: Optional[int] = None,
        w2_vest_basis_override: Any = None,
        w2_vest_basis_override_cents: Optional[int] = None,
        sale_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        acct, sym = self._norm_key(account, symbol)
        sdate = _require_iso_date_str(date_sold, "date_sold")
        q_dec = _strict_dec(qty, "qty")
        if q_dec <= Decimal("0"):
            raise ValueError("Sale qty must be > 0.")

        gross_proc_c = _coerce_money_cents(proceeds, proceeds_cents, field_name="proceeds")
        sell_fee_c = _coerce_money_cents(selling_fee, selling_fee_cents, field_name="selling_fee", default=0)
        if gross_proc_c < 0 or sell_fee_c < 0:
            raise ValueError("proceeds and selling_fee must be non-negative.")
        net_proc_c = gross_proc_c - sell_fee_c

        explicit_brk_c: Optional[int] = None
        if broker_reported_basis is not None or broker_reported_basis_cents is not None:
            explicit_brk_c = _coerce_money_cents(
                broker_reported_basis,
                broker_reported_basis_cents,
                field_name="broker_reported_basis",
            )

        w2_override_c: Optional[int] = None
        if w2_vest_basis_override is not None or w2_vest_basis_override_cents is not None:
            w2_override_c = _coerce_money_cents(
                w2_vest_basis_override,
                w2_vest_basis_override_cents,
                field_name="w2_vest_basis_override",
            )

        slices = self._consume_fifo_slices(acct, sym, q_dec)

        rem_proc_c = net_proc_c
        rem_brk_c = explicit_brk_c
        rem_w2_c = w2_override_c
        rem_qty = q_dec

        slice_dispositions: List[Dict[str, Any]] = []
        lot1099b_items: List[Lot1099B] = []
        sid = str(sale_id or f"sale-{len(self.dispositions) + 1:04d}")

        for idx, sl in enumerate(slices):
            is_last = idx == len(slices) - 1
            if is_last:
                sl_proc_c = rem_proc_c
                sl_brk_c = rem_brk_c if explicit_brk_c is not None else sl["broker_reported_basis_cents"]
                sl_true_basis_c = rem_w2_c if w2_override_c is not None else int(sl["basis_cents"])
            else:
                sl_proc_c = int(
                    ((Decimal(rem_proc_c) * sl["qty"]) / rem_qty).quantize(
                        Decimal("1"), rounding=ROUND_HALF_UP
                    )
                )
                rem_proc_c -= sl_proc_c
                if explicit_brk_c is not None and rem_brk_c is not None:
                    sl_brk_c = int(
                        ((Decimal(rem_brk_c) * sl["qty"]) / rem_qty).quantize(
                            Decimal("1"), rounding=ROUND_HALF_UP
                        )
                    )
                    rem_brk_c -= sl_brk_c
                else:
                    sl_brk_c = sl["broker_reported_basis_cents"]
                if w2_override_c is not None and rem_w2_c is not None:
                    sl_true_basis_c = int(
                        ((Decimal(rem_w2_c) * sl["qty"]) / rem_qty).quantize(
                            Decimal("1"), rounding=ROUND_HALF_UP
                        )
                    )
                    rem_w2_c -= sl_true_basis_c
                else:
                    sl_true_basis_c = int(sl["basis_cents"])
                rem_qty -= sl["qty"]

            term, _inh, inv = classify_holding_period(sl["acq_date"], sdate)
            if inv:
                raise ValueError(
                    f"Date inversion on sale {sid}: slice lot {sl['lot_id']} acquired {sl['acq_date']} > sold {sdate}."
                )
            is_da = bool(is_digital_asset) if is_digital_asset is not None else bool(sl["is_digital_asset"])

            if reported_on_1099b:
                if basis_reported_to_irs:
                    box_8949 = "A" if term == "short" else "D"
                    da_box = "G" if term == "short" else "J"
                else:
                    box_8949 = "B" if term == "short" else "E"
                    da_box = "H" if term == "short" else "K"
            else:
                box_8949 = "C" if term == "short" else "F"
                da_box = "I" if term == "short" else "L"

            # Form 8949 Col (e) / Col (f) / Col (g) presentation:
            # - If basis_reported_to_irs=True and broker reported incorrect/zero basis (e.g. RSU),
            #   report broker basis in Col (e), Code 'B' in Col (f), and negative adjustment in Col (g).
            # - If basis_reported_to_irs=False (Box B/E or Form 1099-DA Box H/K noncovered),
            #   report recovered true tax basis directly in Col (e) with $0 Col (g) adjustment.
            if basis_reported_to_irs and sl_brk_c is not None and sl_brk_c != sl_true_basis_c:
                col_e_c = sl_brk_c
                adj_codes: Tuple[str, ...] = ("B",)
                col_g_c = sl_brk_c - sl_true_basis_c
                supp_c: Optional[int] = sl_true_basis_c
            else:
                col_e_c = sl_true_basis_c
                adj_codes = ()
                col_g_c = 0
                supp_c = None

            gl_c = sl_proc_c - sl_true_basis_c
            sub_id = f"{sid}-{idx + 1}" if len(slices) > 1 else sid
            lot_obj = Lot1099B(
                lot_id=sub_id,
                description=f"{sl['qty']} {sym}",
                symbol=sym,
                date_acquired=sl["acq_date"],
                date_sold=sdate,
                term=term,
                basis_reported_to_irs=bool(basis_reported_to_irs) if reported_on_1099b else False,
                reported_on_1099b=bool(reported_on_1099b),
                proceeds_cents=sl_proc_c,
                cost_basis_cents=col_e_c,
                adjustment_codes=adj_codes,
                supplemental_basis_cents=supp_c,
                is_digital_asset_1099da=is_da,
                holding_period_tacked=bool(sl["holding_period_tacked"]),
                account_masked=mask_account_number(acct),
            )
            lot1099b_items.append(lot_obj)

            slice_dispositions.append(
                {
                    "lot_id": sub_id,
                    "matched_open_lot_id": sl["lot_id"],
                    "origin_lot_id": sl["origin_lot_id"],
                    "account": acct,
                    "symbol": sym,
                    "qty": sl["qty"],
                    "date_acquired": sl["acq_date"],
                    "date_sold": sdate,
                    "term": term,
                    "form_8949_box": box_8949,
                    "digital_asset_8949_box": da_box if is_da else "",
                    "proceeds_cents": sl_proc_c,
                    "proceeds": _cents_to_dec(sl_proc_c),
                    "recovered_cost_basis_cents": sl_true_basis_c,
                    "recovered_cost_basis": _cents_to_dec(sl_true_basis_c),
                    "broker_reported_basis_cents": sl_brk_c,
                    "form_8949_col_e_basis_cents": col_e_c,
                    "adjustment_codes": "".join(adj_codes),
                    "form_8949_col_g_adjustment_cents": col_g_c,
                    "realized_gain_loss_cents": gl_c,
                    "realized_gain_loss": _cents_to_dec(gl_c),
                    "source_type": sl["source_type"],
                    "is_digital_asset": is_da,
                    "capitalized_transfer_fee_cents": sl["capitalized_transfer_fee_cents"],
                }
            )

        tot_true_basis_c = sum(int(s["recovered_cost_basis_cents"]) for s in slice_dispositions)
        tot_gl_c = net_proc_c - tot_true_basis_c
        st_gl_c = sum(
            int(s["realized_gain_loss_cents"]) for s in slice_dispositions if s["term"] == "short"
        )
        lt_gl_c = sum(
            int(s["realized_gain_loss_cents"]) for s in slice_dispositions if s["term"] == "long"
        )

        sale_rec = {
            "sale_id": sid,
            "account": acct,
            "symbol": sym,
            "date_sold": sdate,
            "qty": q_dec,
            "proceeds_cents": net_proc_c,
            "proceeds": _cents_to_dec(net_proc_c),
            "recovered_cost_basis_cents": tot_true_basis_c,
            "recovered_cost_basis": _cents_to_dec(tot_true_basis_c),
            "realized_gain_loss_cents": tot_gl_c,
            "realized_gain_loss": _cents_to_dec(tot_gl_c),
            "short_term_gain_loss_cents": st_gl_c,
            "long_term_gain_loss_cents": lt_gl_c,
            "slices": slice_dispositions,
            "lots_1099b": lot1099b_items,
        }
        self.dispositions.append(sale_rec)
        return sale_rec

    def open_lots(
        self,
        *,
        account: Optional[str] = None,
        symbol: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        acct_f = str(account).strip() if account is not None else None
        sym_f = str(symbol).strip().upper() if symbol is not None else None
        out: List[Dict[str, Any]] = []
        for (acct, sym), q in sorted(self._queues.items()):
            if acct_f is not None and acct != acct_f:
                continue
            if sym_f is not None and sym != sym_f:
                continue
            for l in sorted(q, key=lambda x: (x.acq_date, x.seq)):
                out.append(
                    {
                        "lot_id": l.lot_id,
                        "origin_lot_id": l.origin_lot_id,
                        "account": l.account,
                        "symbol": l.symbol,
                        "acq_date": l.acq_date,
                        "remaining_qty": l.remaining_qty,
                        "remaining_basis_cents": l.remaining_basis_cents,
                        "remaining_basis": _cents_to_dec(l.remaining_basis_cents),
                        "source_type": l.source_type,
                        "is_digital_asset": l.is_digital_asset,
                        "capitalized_transfer_fee_cents": l.capitalized_transfer_fee_cents,
                    }
                )
        return out

    def summary(self, *, tax_year: Optional[int] = None) -> Dict[str, Any]:
        yr_prefix = f"{int(tax_year)}-" if tax_year is not None else None
        filt_disp = [
            d
            for d in self.dispositions
            if yr_prefix is None or str(d["date_sold"]).startswith(yr_prefix)
        ]
        filt_slices = [s for d in filt_disp for s in d["slices"]]
        filt_staking = [
            st
            for st in self.staking_income_events
            if yr_prefix is None or str(st["reward_date"]).startswith(yr_prefix)
        ]
        filt_xfers = [
            xf
            for xf in self.transfers
            if yr_prefix is None or str(xf["transfer_date"]).startswith(yr_prefix)
        ]

        tot_proc_c = sum(int(s["proceeds_cents"]) for s in filt_slices)
        tot_basis_c = sum(int(s["recovered_cost_basis_cents"]) for s in filt_slices)
        st_gl_c = sum(int(s["realized_gain_loss_cents"]) for s in filt_slices if s["term"] == "short")
        lt_gl_c = sum(int(s["realized_gain_loss_cents"]) for s in filt_slices if s["term"] == "long")
        staking_inc_c = sum(int(x["ordinary_income_cents"]) for x in filt_staking)
        cap_xfer_fees_c = sum(int(x["capitalized_withdrawal_fee_cents"]) for x in filt_xfers)
        open_inv = self.open_lots()

        return {
            "standard": "Rev. Proc. 2024-28 (Per-Wallet FIFO), Rev. Rul. 2023-14 (Staking), Form 1099-DA & Form 8949",
            "tax_year": tax_year,
            "disposition_count": len(filt_disp),
            "slice_count": len(filt_slices),
            "total_proceeds_cents": tot_proc_c,
            "total_proceeds": _cents_to_dec(tot_proc_c),
            "total_recovered_basis_cents": tot_basis_c,
            "total_recovered_basis": _cents_to_dec(tot_basis_c),
            "net_short_term_gain_loss_cents": st_gl_c,
            "net_short_term_gain_loss": _cents_to_dec(st_gl_c),
            "net_long_term_gain_loss_cents": lt_gl_c,
            "net_long_term_gain_loss": _cents_to_dec(lt_gl_c),
            "total_realized_gain_loss_cents": st_gl_c + lt_gl_c,
            "total_realized_gain_loss": _cents_to_dec(st_gl_c + lt_gl_c),
            "staking_ordinary_income_cents": staking_inc_c,
            "staking_ordinary_income": _cents_to_dec(staking_inc_c),
            "non_taxable_transfer_count": len(filt_xfers),
            "capitalized_transfer_fees_cents": cap_xfer_fees_c,
            "capitalized_transfer_fees": _cents_to_dec(cap_xfer_fees_c),
            "dispositions": filt_disp,
            "form_8949_slices": filt_slices,
            "staking_income_events": filt_staking,
            "transfers": filt_xfers,
            "ending_open_lots": open_inv,
            "ending_open_basis_cents": sum(int(l["remaining_basis_cents"]) for l in open_inv),
        }


def reconcile_fifo_lots(
    events: Sequence[Dict[str, Any]],
    *,
    tax_year: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Functional batch runner around `FifoLotLedger`.

    Accepts a sequence of event dicts (`type` / `event_type` / `action` in
    `{'buy', 'acquire', 'rsu_vest', 'staking_reward', 'mining_reward', 'transfer', 'sell', 'sale', 'dispose'}`),
    orders events chronologically by `(event_date, phase_priority, input_index)` so multi-wallet
    exports and same-day RSU vest + sell-to-cover execute deterministically, and returns
    `ledger.summary(tax_year=tax_year)` plus `"ledger": ledger`.
    """
    if not isinstance(events, (list, tuple)):
        raise ValueError("events must be a list or tuple of event dicts.")

    phase_order = {
        "buy": 0,
        "acquire": 0,
        "purchase": 0,
        "rsu_vest": 0,
        "vest": 0,
        "staking_reward": 0,
        "staking": 0,
        "mining_reward": 0,
        "transfer": 1,
        "self_transfer": 1,
        "wallet_transfer": 1,
        "sell": 2,
        "sale": 2,
        "dispose": 2,
    }

    indexed: List[Tuple[str, int, int, str, Dict[str, Any]]] = []
    for idx, ev in enumerate(events):
        if not isinstance(ev, dict):
            raise ValueError(f"events[{idx}] must be a dict.")
        etype = str(ev.get("event_type") or ev.get("type") or ev.get("action") or "").strip().lower()
        if etype not in phase_order:
            raise ValueError(
                f"events[{idx}] has unsupported event_type {etype!r}. "
                f"Choose from: {sorted(phase_order)}"
            )
        raw_dt = (
            ev.get("date")
            or ev.get("txn_date")
            or ev.get("acq_date")
            or ev.get("vest_date")
            or ev.get("reward_date")
            or ev.get("transfer_date")
            or ev.get("date_sold")
        )
        iso_dt = _require_iso_date_str(raw_dt, f"events[{idx}].date")
        indexed.append((iso_dt, phase_order[etype], idx, etype, ev))

    indexed.sort(key=lambda item: (item[0], item[1], item[2]))

    ledger = FifoLotLedger()
    for iso_dt, _prio, _idx, etype, ev in indexed:
        sym = str(ev.get("symbol") or ev.get("asset") or "")
        qty = ev.get("qty") if ev.get("qty") is not None else ev.get("quantity")
        if etype in ("buy", "acquire", "purchase"):
            ledger.add_lot(
                str(ev.get("account") or ev.get("wallet") or "default"),
                sym,
                iso_dt,
                qty,
                cost_basis=ev.get("cost_basis"),
                cost_basis_cents=ev.get("cost_basis_cents"),
                fee=ev.get("fee"),
                fee_cents=ev.get("fee_cents"),
                lot_id=ev.get("lot_id"),
                is_digital_asset=ev.get("is_digital_asset"),
                holding_period_tacked=bool(ev.get("holding_period_tacked", False)),
            )
        elif etype in ("rsu_vest", "vest"):
            ledger.add_rsu_vest(
                str(ev.get("account") or ev.get("wallet") or "default"),
                sym,
                iso_dt,
                qty,
                vest_fmv_per_share=ev.get("vest_fmv_per_share"),
                w2_vest_fmv=ev.get("w2_vest_fmv") if ev.get("w2_vest_fmv") is not None else ev.get("cost_basis"),
                w2_vest_fmv_cents=ev.get("w2_vest_fmv_cents") if ev.get("w2_vest_fmv_cents") is not None else ev.get("cost_basis_cents"),
                broker_reported_basis=ev.get("broker_reported_basis"),
                broker_reported_basis_cents=ev.get("broker_reported_basis_cents", 0),
                lot_id=ev.get("lot_id"),
            )
        elif etype in ("staking_reward", "staking", "mining_reward"):
            ledger.add_staking_reward(
                str(ev.get("account") or ev.get("wallet") or "default"),
                sym,
                iso_dt,
                qty,
                receipt_fmv=ev.get("receipt_fmv") if ev.get("receipt_fmv") is not None else ev.get("fmv"),
                receipt_fmv_cents=ev.get("receipt_fmv_cents") if ev.get("receipt_fmv_cents") is not None else ev.get("fmv_cents"),
                fmv_per_unit=ev.get("fmv_per_unit"),
                lot_id=ev.get("lot_id"),
            )
        elif etype in ("transfer", "self_transfer", "wallet_transfer"):
            ledger.transfer(
                str(ev.get("from_account") or ev.get("from_wallet") or ""),
                str(ev.get("to_account") or ev.get("to_wallet") or ""),
                sym,
                iso_dt,
                qty,
                fee=ev.get("fee"),
                fee_cents=ev.get("fee_cents"),
                fee_in_asset_qty=ev.get("fee_in_asset_qty") if ev.get("fee_in_asset_qty") is not None else ev.get("fee_qty"),
                fee_fmv=ev.get("fee_fmv"),
                fee_fmv_cents=ev.get("fee_fmv_cents"),
                transfer_id=ev.get("transfer_id") or ev.get("lot_id"),
            )
        else:
            ledger.sell(
                str(ev.get("account") or ev.get("wallet") or "default"),
                sym,
                iso_dt,
                qty,
                proceeds=ev.get("proceeds"),
                proceeds_cents=ev.get("proceeds_cents"),
                selling_fee=ev.get("selling_fee") if ev.get("selling_fee") is not None else ev.get("fee"),
                selling_fee_cents=ev.get("selling_fee_cents") if ev.get("selling_fee_cents") is not None else ev.get("fee_cents"),
                basis_reported_to_irs=bool(ev.get("basis_reported_to_irs", False)),
                reported_on_1099b=bool(ev.get("reported_on_1099b", True)),
                is_digital_asset=ev.get("is_digital_asset"),
                broker_reported_basis=ev.get("broker_reported_basis"),
                broker_reported_basis_cents=ev.get("broker_reported_basis_cents"),
                w2_vest_basis_override=ev.get("w2_vest_basis_override"),
                w2_vest_basis_override_cents=ev.get("w2_vest_basis_override_cents"),
                sale_id=ev.get("sale_id") or ev.get("lot_id"),
            )

    res = ledger.summary(tax_year=tax_year)
    res["ledger"] = ledger
    return res


def _is_ira_replacement_account(item: Dict[str, Any]) -> bool:
    if bool(item.get("is_ira")):
        return True
    atype = str(item.get("account_type") or "").strip().lower()
    if atype in _IRA_ACCOUNT_TYPES:
        return True
    acct_name = str(item.get("account") or item.get("account_name") or "").strip()
    return bool(_IRA_ACCOUNT_NAME_RE.search(acct_name))


def _is_spot_digital_asset_item(item: Dict[str, Any], symbol: str) -> bool:
    if item.get("is_digital_asset") is not None:
        return bool(item["is_digital_asset"])
    if item.get("is_spot_crypto") is not None:
        return bool(item["is_spot_crypto"])
    aclass = str(item.get("asset_class") or "").strip().lower()
    if aclass in ("digital_asset", "crypto", "spot_crypto", "1099da"):
        return True
    if aclass in ("equity", "stock", "security", "etf", "option"):
        return False
    return symbol in _SPOT_DIGITAL_ASSET_SYMBOLS


def scan_wash_sales_1091(
    sales: Optional[Sequence[Dict[str, Any]]] = None,
    purchases: Optional[Sequence[Dict[str, Any]]] = None,
    *,
    transactions: Optional[Sequence[Dict[str, Any]]] = None,
    tax_year: Optional[int] = None,
    window_days: int = 30,
) -> Dict[str, Any]:
    """
    Cross-Account, Cross-Year (`Dec -> Jan`), and IRA Wash-Sale Detector (`IRC § 1091`,
    `IRC § 1223(3)`, `Rev. Rul. 2008-5`).

    Features:
      - Exact 61-day window (`[date_sold - 30 days, date_sold + 30 days]`), spanning
        multi-broker accounts and Dec -> Jan year boundaries.
      - Partial share replacement (`disallowed = loss * replacement_shares / loss_shares`)
        and single-bite replacement share consumption (`Treas. Reg. § 1.1091-1(e)`).
      - Taxable replacement lots receive `IRC § 1091(d)` basis step-up (`+disallowed_cents`)
        and `IRC § 1223(3)` holding-period tacking (`tacked_holding_days`, `effective_acq_date`).
      - IRA / Roth IRA / HSA replacement purchases trigger **permanent** loss disallowance
        under `Rev. Rul. 2008-5` (`basis_added_cents = 0`, no holding-period tacking).
      - Excludes spot digital assets from `IRC § 1091` (property, not stock or securities).
    """
    if isinstance(window_days, bool) or not isinstance(window_days, int) or window_days < 0:
        raise ValueError("window_days must be a non-negative integer (standard = 30).")

    raw_sales: List[Dict[str, Any]] = []
    raw_buys: List[Dict[str, Any]] = []

    if transactions is not None:
        for idx, tx in enumerate(transactions):
            if not isinstance(tx, dict):
                raise ValueError(f"transactions[{idx}] must be a dict.")
            act = str(tx.get("type") or tx.get("event_type") or tx.get("action") or tx.get("side") or "").strip().lower()
            if act in ("sell", "sale", "dispose") or (not act and tx.get("date_sold")):
                raw_sales.append(tx)
            elif act in ("buy", "purchase", "acquire", "rsu_vest", "vest"):
                raw_buys.append(tx)
            else:
                raise ValueError(f"transactions[{idx}] could not be classified as buy or sell (action={act!r}).")
    if sales is not None:
        raw_sales.extend(list(sales))
    if purchases is not None:
        raw_buys.extend(list(purchases))

    norm_buys: List[Dict[str, Any]] = []
    for idx, b in enumerate(raw_buys):
        if not isinstance(b, dict):
            raise ValueError(f"purchases[{idx}] must be a dict.")
        sym = str(b.get("symbol") or b.get("cusip") or "").strip().upper()
        if not sym:
            raise ValueError(f"purchases[{idx}] requires 'symbol' or 'cusip'.")
        b_date_str = _require_iso_date_str(
            b.get("date_acquired") or b.get("date") or b.get("txn_date"),
            f"purchases[{idx}].date_acquired",
        )
        b_date = datetime.date.fromisoformat(b_date_str)
        b_sold_str = str(b.get("date_sold") or "").strip()
        b_sold = _parse_iso_date(b_sold_str) if b_sold_str else None
        b_qty = _strict_dec(b.get("qty") if b.get("qty") is not None else b.get("shares"), f"purchases[{idx}].qty")
        if b_qty <= Decimal("0"):
            raise ValueError(f"purchases[{idx}].qty must be > 0.")
        b_basis_c = _coerce_money_cents(
            b.get("cost_basis"),
            b.get("cost_basis_cents"),
            field_name=f"purchases[{idx}].cost_basis",
            default=0,
        )
        norm_buys.append(
            {
                "lot_id": str(b.get("lot_id") or f"buy-{idx + 1:04d}"),
                "seq": idx,
                "account": str(b.get("account") or "default").strip(),
                "is_ira": _is_ira_replacement_account(b),
                "symbol": sym,
                "is_digital_asset": _is_spot_digital_asset_item(b, sym),
                "acq_date": b_date,
                "acq_date_str": b_date_str,
                "date_sold": b_sold,
                "original_qty": b_qty,
                "available_qty": b_qty,
                "original_basis_cents": b_basis_c,
                "basis_added_cents": 0,
                "tacked_matches": [],
            }
        )

    norm_buys.sort(key=lambda x: (x["acq_date"], x["seq"]))

    norm_sales: List[Dict[str, Any]] = []
    for idx, s in enumerate(raw_sales):
        if not isinstance(s, dict):
            raise ValueError(f"sales[{idx}] must be a dict.")
        sym = str(s.get("symbol") or s.get("cusip") or "").strip().upper()
        if not sym:
            raise ValueError(f"sales[{idx}] requires 'symbol' or 'cusip'.")
        s_date_str = _require_iso_date_str(
            s.get("date_sold") or s.get("date") or s.get("txn_date"),
            f"sales[{idx}].date_sold",
        )
        s_date = datetime.date.fromisoformat(s_date_str)
        s_acq_raw = str(s.get("date_acquired") or "").strip()
        s_acq = _parse_iso_date(s_acq_raw) if s_acq_raw else None
        s_qty = _strict_dec(s.get("qty") if s.get("qty") is not None else s.get("shares"), f"sales[{idx}].qty")
        if s_qty <= Decimal("0"):
            raise ValueError(f"sales[{idx}].qty must be > 0.")
        proc_c = _coerce_money_cents(s.get("proceeds"), s.get("proceeds_cents"), field_name=f"sales[{idx}].proceeds")
        basis_c = _coerce_money_cents(s.get("cost_basis"), s.get("cost_basis_cents"), field_name=f"sales[{idx}].cost_basis")
        norm_sales.append(
            {
                "lot_id": str(s.get("lot_id") or f"sale-{idx + 1:04d}"),
                "seq": idx,
                "account": str(s.get("account") or "default").strip(),
                "symbol": sym,
                "is_digital_asset": _is_spot_digital_asset_item(s, sym),
                "acq_date": s_acq,
                "acq_date_str": s_acq.isoformat() if s_acq else s_acq_raw,
                "date_sold": s_date,
                "date_sold_str": s_date_str,
                "qty": s_qty,
                "proceeds_cents": proc_c,
                "cost_basis_cents": basis_c,
                "raw_gain_loss_cents": proc_c - basis_c,
            }
        )

    norm_sales.sort(key=lambda x: (x["date_sold"], x["seq"]))

    sale_results: List[Dict[str, Any]] = []
    wash_sale_matches: List[Dict[str, Any]] = []
    excluded_digital_assets: List[Dict[str, Any]] = []

    tot_disallowed_c = 0
    tot_ira_permanent_c = 0
    tot_deferred_taxable_c = 0

    for s in norm_sales:
        if tax_year is not None and s["date_sold"].year != int(tax_year):
            continue

        raw_gl_c = int(s["raw_gain_loss_cents"])
        if raw_gl_c >= 0:
            sale_results.append(
                {
                    "lot_id": s["lot_id"],
                    "account": s["account"],
                    "symbol": s["symbol"],
                    "date_acquired": s["acq_date_str"],
                    "date_sold": s["date_sold_str"],
                    "qty": s["qty"],
                    "proceeds_cents": s["proceeds_cents"],
                    "cost_basis_cents": s["cost_basis_cents"],
                    "raw_gain_loss_cents": raw_gl_c,
                    "is_wash_sale": False,
                    "wash_sale_disallowed_cents": 0,
                    "wash_sale_disallowed": Decimal("0.00"),
                    "permanently_disallowed_ira_cents": 0,
                    "allowed_gain_loss_cents": raw_gl_c,
                    "allowed_gain_loss": _cents_to_dec(raw_gl_c),
                    "adjustment_code": "",
                    "replacement_matches": [],
                }
            )
            continue

        if s["is_digital_asset"]:
            excl_rec = {
                "lot_id": s["lot_id"],
                "account": s["account"],
                "symbol": s["symbol"],
                "date_acquired": s["acq_date_str"],
                "date_sold": s["date_sold_str"],
                "qty": s["qty"],
                "raw_gain_loss_cents": raw_gl_c,
                "wash_sale_disallowed_cents": 0,
                "allowed_gain_loss_cents": raw_gl_c,
                "reason": "Spot digital assets are property, not stock or securities; IRC § 1091 wash-sale rules do not apply (IRS Notice 2014-21).",
            }
            excluded_digital_assets.append(excl_rec)
            sale_results.append(
                {
                    **excl_rec,
                    "proceeds_cents": s["proceeds_cents"],
                    "cost_basis_cents": s["cost_basis_cents"],
                    "is_wash_sale": False,
                    "wash_sale_disallowed": Decimal("0.00"),
                    "permanently_disallowed_ira_cents": 0,
                    "allowed_gain_loss": _cents_to_dec(raw_gl_c),
                    "adjustment_code": "",
                    "excluded_spot_digital_asset": True,
                    "replacement_matches": [],
                }
            )
            continue

        loss_mag_c = abs(raw_gl_c)
        rem_loss_qty = s["qty"]
        matched_qty_total = Decimal("0")
        sale_disallowed_c = 0
        sale_ira_perm_c = 0
        matches_for_sale: List[Dict[str, Any]] = []

        for b in norm_buys:
            if rem_loss_qty <= Decimal("0"):
                break
            if b["symbol"] != s["symbol"] or b["is_digital_asset"]:
                continue
            if b["lot_id"] == s["lot_id"]:
                continue
            if b["available_qty"] <= Decimal("0"):
                continue
            # A lot already liquidated on or before the loss sale date is not a replacement position
            if b["date_sold"] is not None and b["date_sold"] <= s["date_sold"]:
                continue
            days_delta = (b["acq_date"] - s["date_sold"]).days
            if abs(days_delta) > window_days:
                continue

            take_qty = min(rem_loss_qty, b["available_qty"])
            b["available_qty"] -= take_qty
            rem_loss_qty -= take_qty
            matched_qty_total += take_qty

            if matched_qty_total == s["qty"]:
                slice_dis_c = loss_mag_c - sale_disallowed_c
            else:
                slice_dis_c = int(
                    ((Decimal(loss_mag_c) * take_qty) / s["qty"]).quantize(
                        Decimal("1"), rounding=ROUND_HALF_UP
                    )
                )
                slice_dis_c = min(slice_dis_c, loss_mag_c - sale_disallowed_c)

            sale_disallowed_c += slice_dis_c
            is_cross_year = b["acq_date"].year != s["date_sold"].year
            is_cross_acct = b["account"] != s["account"]

            tacked_days = 0
            eff_acq_str = b["acq_date_str"]
            if b["is_ira"]:
                sale_ira_perm_c += slice_dis_c
                tot_ira_permanent_c += slice_dis_c
                basis_added_c = 0
                hp_tacked = False
            else:
                tot_deferred_taxable_c += slice_dis_c
                basis_added_c = slice_dis_c
                b["basis_added_cents"] += slice_dis_c
                hp_tacked = True
                if s["acq_date"] is not None and s["acq_date"] <= s["date_sold"]:
                    tacked_days = (s["date_sold"] - s["acq_date"]).days
                    eff_acq_str = (b["acq_date"] - datetime.timedelta(days=tacked_days)).isoformat()

            m_rec = {
                "loss_sale_lot_id": s["lot_id"],
                "loss_sale_account": s["account"],
                "loss_sale_date": s["date_sold_str"],
                "replacement_lot_id": b["lot_id"],
                "replacement_account": b["account"],
                "replacement_date": b["acq_date_str"],
                "days_from_sale": days_delta,
                "cross_account": is_cross_acct,
                "cross_year": is_cross_year,
                "matched_qty": take_qty,
                "disallowed_loss_cents": slice_dis_c,
                "disallowed_loss": _cents_to_dec(slice_dis_c),
                "is_ira_permanent_disallowance": b["is_ira"],
                "basis_added_to_replacement_cents": basis_added_c,
                "holding_period_tacked": hp_tacked,
                "tacked_holding_days": tacked_days,
                "effective_tacked_acq_date": eff_acq_str,
                "authority": (
                    "IRC § 1091 & Rev. Rul. 2008-5 (Permanent wash-sale disallowance on IRA/Roth IRA replacement)"
                    if b["is_ira"]
                    else "IRC § 1091(a), (d) & IRC § 1223(3) (Basis step-up & holding-period tacking)"
                ),
            }
            b["tacked_matches"].append(m_rec)
            matches_for_sale.append(m_rec)
            wash_sale_matches.append(m_rec)

        tot_disallowed_c += sale_disallowed_c
        allowed_gl_c = raw_gl_c + sale_disallowed_c
        sale_results.append(
            {
                "lot_id": s["lot_id"],
                "account": s["account"],
                "symbol": s["symbol"],
                "date_acquired": s["acq_date_str"],
                "date_sold": s["date_sold_str"],
                "qty": s["qty"],
                "matched_replacement_qty": matched_qty_total,
                "proceeds_cents": s["proceeds_cents"],
                "cost_basis_cents": s["cost_basis_cents"],
                "raw_gain_loss_cents": raw_gl_c,
                "is_wash_sale": sale_disallowed_c > 0,
                "wash_sale_disallowed_cents": sale_disallowed_c,
                "wash_sale_disallowed": _cents_to_dec(sale_disallowed_c),
                "permanently_disallowed_ira_cents": sale_ira_perm_c,
                "allowed_gain_loss_cents": allowed_gl_c,
                "allowed_gain_loss": _cents_to_dec(allowed_gl_c),
                "adjustment_code": "W" if sale_disallowed_c > 0 else "",
                "replacement_matches": matches_for_sale,
            }
        )

    replacement_lots_out: List[Dict[str, Any]] = []
    for b in norm_buys:
        adj_basis_c = int(b["original_basis_cents"]) + int(b["basis_added_cents"])
        tacked_list = b["tacked_matches"]
        eff_acq = (
            min(m["effective_tacked_acq_date"] for m in tacked_list)
            if (tacked_list and not b["is_ira"])
            else b["acq_date_str"]
        )
        replacement_lots_out.append(
            {
                "lot_id": b["lot_id"],
                "account": b["account"],
                "is_ira": b["is_ira"],
                "symbol": b["symbol"],
                "date_acquired": b["acq_date_str"],
                "effective_tacked_acq_date": eff_acq,
                "holding_period_tacked": bool(tacked_list and not b["is_ira"]),
                "original_qty": b["original_qty"],
                "unmatched_qty": b["available_qty"],
                "original_cost_basis_cents": b["original_basis_cents"],
                "wash_sale_basis_added_cents": b["basis_added_cents"],
                "adjusted_cost_basis_cents": adj_basis_c,
                "adjusted_cost_basis": _cents_to_dec(adj_basis_c),
                "tacked_matches": tacked_list,
            }
        )

    return {
        "standard": "IRC § 1091, Treas. Reg. § 1.1091-1, IRC § 1223(3), Rev. Rul. 2008-5",
        "window_days": window_days,
        "tax_year": tax_year,
        "wash_sale_count": sum(1 for r in sale_results if r["is_wash_sale"]),
        "total_wash_sale_disallowed_cents": tot_disallowed_c,
        "total_wash_sale_disallowed": _cents_to_dec(tot_disallowed_c),
        "deferred_into_taxable_basis_cents": tot_deferred_taxable_c,
        "deferred_into_taxable_basis": _cents_to_dec(tot_deferred_taxable_c),
        "permanently_disallowed_ira_cents": tot_ira_permanent_c,
        "permanently_disallowed_ira": _cents_to_dec(tot_ira_permanent_c),
        "sales": sale_results,
        "matches": wash_sale_matches,
        "replacement_lots": replacement_lots_out,
        "excluded_spot_digital_assets": excluded_digital_assets,
    }


def calc_section_1256_summary(
    realized_gain_loss: Any = None,
    unrealized_year_end_mtm: Any = None,
    *,
    realized_gain_loss_cents: Optional[int] = None,
    unrealized_year_end_mtm_cents: Optional[int] = None,
    prior_year_mtm_gain_recognized: Any = None,
    prior_year_mtm_gain_recognized_cents: Optional[int] = None,
    sec_1256a2_signed_adjustment: Any = None,
    sec_1256a2_signed_adjustment_cents: Optional[int] = None,
    contracts: Optional[Sequence[Dict[str, Any]]] = None,
    loss_carryback_election_1212c: bool = False,
) -> Dict[str, Any]:
    """
    Form 6781 Part I — Section 1256 Contracts Marked to Market (`IRC § 1256(a)(1)-(3)`).

    - Applies `IRC § 1256(a)(2)` proper adjustment for gain/loss previously recognized on
      prior-year Dec 31 mark-to-market (`prior_year_mtm_gain_recognized` subtracted from
      gross closed gain, or `sec_1256a2_signed_adjustment` added directly as Form 6781 Line 4).
    - Splits net Section 1256 gain/loss into **40% Short-Term** (Form 6781 Line 8 -> Schedule D
      Line 4) and **60% Long-Term** (Form 6781 Line 9 -> Schedule D Line 11) with exact `$0.00`
      penny conservation (`st_40_cents + lt_60_cents == net_1256_cents`).
    """
    realized_c = _coerce_money_cents(
        realized_gain_loss, realized_gain_loss_cents, field_name="realized_gain_loss", default=0
    )
    unrealized_c = _coerce_money_cents(
        unrealized_year_end_mtm,
        unrealized_year_end_mtm_cents,
        field_name="unrealized_year_end_mtm",
        default=0,
    )

    # Signed Line 4 adjustment: negative if prior year already recognized MTM gain, positive if prior year recognized MTM loss
    line4_adj_c = 0
    if prior_year_mtm_gain_recognized is not None or prior_year_mtm_gain_recognized_cents is not None:
        py_rec_c = _coerce_money_cents(
            prior_year_mtm_gain_recognized,
            prior_year_mtm_gain_recognized_cents,
            field_name="prior_year_mtm_gain_recognized",
        )
        line4_adj_c -= py_rec_c
    if sec_1256a2_signed_adjustment is not None or sec_1256a2_signed_adjustment_cents is not None:
        line4_adj_c += _coerce_money_cents(
            sec_1256a2_signed_adjustment,
            sec_1256a2_signed_adjustment_cents,
            field_name="sec_1256a2_signed_adjustment",
        )

    contract_rows: List[Dict[str, Any]] = []
    if contracts:
        for idx, c in enumerate(contracts):
            if not isinstance(c, dict):
                raise ValueError(f"contracts[{idx}] must be a dict.")
            if any(k in c for k in ("proceeds", "proceeds_cents", "year_end_fmv", "year_end_fmv_cents")):
                val_c = _coerce_money_cents(
                    c.get("proceeds") if c.get("proceeds") is not None else c.get("year_end_fmv"),
                    c.get("proceeds_cents") if c.get("proceeds_cents") is not None else c.get("year_end_fmv_cents"),
                    field_name=f"contracts[{idx}].proceeds_or_fmv",
                )
                cost_c = _coerce_money_cents(
                    c.get("cost_basis"),
                    c.get("cost_basis_cents"),
                    field_name=f"contracts[{idx}].cost_basis",
                )
                comm_c = _coerce_money_cents(
                    c.get("commissions"),
                    c.get("commissions_cents"),
                    field_name=f"contracts[{idx}].commissions",
                    default=0,
                )
                raw_c_gl = val_c - cost_c - comm_c
                is_open = c.get("proceeds") is None and c.get("proceeds_cents") is None
                if is_open:
                    unrealized_c += raw_c_gl
                else:
                    realized_c += raw_c_gl

                c_adj_c = 0
                if c.get("prior_year_dec31_mtm_value") is not None or c.get("prior_year_dec31_mtm_value_cents") is not None:
                    py_val_c = _coerce_money_cents(
                        c.get("prior_year_dec31_mtm_value"),
                        c.get("prior_year_dec31_mtm_value_cents"),
                        field_name=f"contracts[{idx}].prior_year_dec31_mtm_value",
                    )
                    # Prior Dec 31 MTM recognized (py_val_c - cost_c); § 1256(a)(2) adjusts by -(py_val_c - cost_c)
                    c_adj_c = -(py_val_c - cost_c)
                elif c.get("prior_year_mtm_gain_recognized") is not None or c.get("prior_year_mtm_gain_recognized_cents") is not None:
                    c_adj_c = -_coerce_money_cents(
                        c.get("prior_year_mtm_gain_recognized"),
                        c.get("prior_year_mtm_gain_recognized_cents"),
                        field_name=f"contracts[{idx}].prior_year_mtm_gain_recognized",
                    )
                line4_adj_c += c_adj_c
                contract_rows.append(
                    {
                        "description": str(c.get("description") or f"Contract #{idx + 1}"),
                        "raw_gain_loss_cents": raw_c_gl,
                        "sec_1256a2_adjustment_cents": c_adj_c,
                        "adjusted_gain_loss_cents": raw_c_gl + c_adj_c,
                    }
                )
            else:
                r_c = _coerce_money_cents(
                    c.get("realized_gain_loss"),
                    c.get("realized_gain_loss_cents"),
                    field_name=f"contracts[{idx}].realized_gain_loss",
                    default=0,
                )
                u_c = _coerce_money_cents(
                    c.get("unrealized_year_end_mtm"),
                    c.get("unrealized_year_end_mtm_cents"),
                    field_name=f"contracts[{idx}].unrealized_year_end_mtm",
                    default=0,
                )
                py_c = _coerce_money_cents(
                    c.get("prior_year_mtm_gain_recognized"),
                    c.get("prior_year_mtm_gain_recognized_cents"),
                    field_name=f"contracts[{idx}].prior_year_mtm_gain_recognized",
                    default=0,
                )
                realized_c += r_c
                unrealized_c += u_c
                line4_adj_c -= py_c
                contract_rows.append(
                    {
                        "description": str(c.get("description") or f"Contract #{idx + 1}"),
                        "raw_gain_loss_cents": r_c + u_c,
                        "sec_1256a2_adjustment_cents": -py_c,
                        "adjusted_gain_loss_cents": r_c + u_c - py_c,
                    }
                )

    unadjusted_total_c = realized_c + unrealized_c
    net_1256_c = unadjusted_total_c + line4_adj_c

    st_40_c = int((Decimal(net_1256_c) * Decimal("0.40")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    lt_60_c = int((Decimal(net_1256_c) * Decimal("0.60")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    assert st_40_c + lt_60_c == net_1256_c

    return {
        "standard": "IRC § 1256(a)(1)-(3) (Form 6781 Part I — 40% Short-Term / 60% Long-Term Mark-to-Market)",
        "realized_gain_loss_cents": realized_c,
        "realized_gain_loss": _cents_to_dec(realized_c),
        "unrealized_year_end_mtm_cents": unrealized_c,
        "unrealized_year_end_mtm": _cents_to_dec(unrealized_c),
        "unadjusted_gain_loss_cents": unadjusted_total_c,
        "sec_1256a2_prior_mtm_adjustment_cents": line4_adj_c,
        "sec_1256a2_prior_mtm_adjustment": _cents_to_dec(line4_adj_c),
        "net_section_1256_cents": net_1256_c,
        "net_section_1256": _cents_to_dec(net_1256_c),
        "net_section_1256_formatted": _fmt_cents(net_1256_c),
        "short_term_40pct_cents": st_40_c,
        "short_term_40pct": _cents_to_dec(st_40_c),
        "short_term_40pct_formatted": _fmt_cents(st_40_c),
        "long_term_60pct_cents": lt_60_c,
        "long_term_60pct": _cents_to_dec(lt_60_c),
        "long_term_60pct_formatted": _fmt_cents(lt_60_c),
        "schedule_d_line_4_st_cents": st_40_c,
        "schedule_d_line_11_lt_cents": lt_60_c,
        "loss_carryback_election_1212c": bool(loss_carryback_election_1212c),
        "contracts": contract_rows,
    }


def calc_capital_loss_carryover_1212b(
    net_short_term: Any = None,
    net_long_term: Any = None,
    *,
    net_short_term_cents: Optional[int] = None,
    net_long_term_cents: Optional[int] = None,
    prior_short_term_carryover: Any = None,
    prior_short_term_carryover_cents: Optional[int] = None,
    prior_long_term_carryover: Any = None,
    prior_long_term_carryover_cents: Optional[int] = None,
    filing_status: str = "single",
    taxable_income_before_cap_loss: Any = None,
    taxable_income_before_cap_loss_cents: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Schedule D & Capital Loss Carryover Worksheet (`IRC §§ 1211(b), 1212(b)(1)-(2)`).

    - Enforces the `$3,000.00` (`$1,500.00` MFS) annual capital loss deduction limit against
      ordinary income (`IRC § 1211(b)`).
    - Absorbs **net short-term capital loss BEFORE net long-term capital loss** (`IRC § 1212(b)(1)`),
      preserving remaining short-term and long-term character indefinitely into the next tax year.
    - Optionally applies the `IRC § 1212(b)(2)` adjusted-taxable-income absorption cap when
      `taxable_income_before_cap_loss` is supplied and `< $3,000` (`$1,500` MFS).
    """
    st_raw_c = _coerce_money_cents(
        net_short_term, net_short_term_cents, field_name="net_short_term", default=0
    )
    lt_raw_c = _coerce_money_cents(
        net_long_term, net_long_term_cents, field_name="net_long_term", default=0
    )
    prior_st_c = abs(
        _coerce_money_cents(
            prior_short_term_carryover,
            prior_short_term_carryover_cents,
            field_name="prior_short_term_carryover",
            default=0,
        )
    )
    prior_lt_c = abs(
        _coerce_money_cents(
            prior_long_term_carryover,
            prior_long_term_carryover_cents,
            field_name="prior_long_term_carryover",
            default=0,
        )
    )

    status = str(filing_status or "single").strip().lower()
    if status not in ("single", "mfj", "hoh", "qw", "mfs"):
        raise ValueError(
            f"Unsupported filing_status {filing_status!r}. Choose from: ['single', 'mfj', 'hoh', 'qw', 'mfs']"
        )

    st_c = st_raw_c - prior_st_c
    lt_c = lt_raw_c - prior_lt_c
    combined_c = st_c + lt_c
    statutory_limit_c = 150_000 if status == "mfs" else 300_000

    ti_cap_c: Optional[int] = None
    if taxable_income_before_cap_loss is not None or taxable_income_before_cap_loss_cents is not None:
        ti_cap_c = _coerce_money_cents(
            taxable_income_before_cap_loss,
            taxable_income_before_cap_loss_cents,
            field_name="taxable_income_before_cap_loss",
        )

    if combined_c >= 0:
        ded_allowed_c = 0
        absorbed_total_c = 0
        st_absorbed_c = 0
        lt_absorbed_c = 0
        st_carry_c = 0
        lt_carry_c = 0
        form_1040_line_7_c = combined_c
    else:
        total_net_loss_c = abs(combined_c)
        ded_allowed_c = min(total_net_loss_c, statutory_limit_c)
        form_1040_line_7_c = -ded_allowed_c
        absorbed_cap_c = (
            ded_allowed_c if ti_cap_c is None else min(ded_allowed_c, max(0, ti_cap_c))
        )

        if st_c < 0 and lt_c < 0:
            st_loss_c = abs(st_c)
            lt_loss_c = abs(lt_c)
            st_absorbed_c = min(st_loss_c, absorbed_cap_c)
            lt_absorbed_c = min(lt_loss_c, absorbed_cap_c - st_absorbed_c)
            st_carry_c = st_loss_c - st_absorbed_c
            lt_carry_c = lt_loss_c - lt_absorbed_c
        elif st_c < 0 and lt_c >= 0:
            net_st_loss_c = abs(st_c) - lt_c
            st_absorbed_c = min(net_st_loss_c, absorbed_cap_c)
            lt_absorbed_c = 0
            st_carry_c = net_st_loss_c - st_absorbed_c
            lt_carry_c = 0
        else:
            net_lt_loss_c = abs(lt_c) - st_c
            st_absorbed_c = 0
            lt_absorbed_c = min(net_lt_loss_c, absorbed_cap_c)
            st_carry_c = 0
            lt_carry_c = net_lt_loss_c - lt_absorbed_c

        absorbed_total_c = st_absorbed_c + lt_absorbed_c

    tot_carry_c = st_carry_c + lt_carry_c
    return {
        "standard": "IRC §§ 1211(b) & 1212(b)(1)-(2) (Schedule D Capital Loss Limit & Carryover Worksheet)",
        "filing_status": status,
        "statutory_deduction_limit_cents": statutory_limit_c,
        "statutory_deduction_limit": _cents_to_dec(statutory_limit_c),
        "net_short_term_cents": st_c,
        "net_short_term": _cents_to_dec(st_c),
        "net_long_term_cents": lt_c,
        "net_long_term": _cents_to_dec(lt_c),
        "combined_net_gain_or_loss_cents": combined_c,
        "combined_net_gain_or_loss": _cents_to_dec(combined_c),
        "form_1040_line_7_signed_cents": form_1040_line_7_c,
        "form_1040_line_7_signed": _cents_to_dec(form_1040_line_7_c),
        "capital_loss_deduction_allowed_cents": ded_allowed_c,
        "capital_loss_deduction_allowed": _cents_to_dec(ded_allowed_c),
        "total_loss_absorbed_cents": absorbed_total_c,
        "short_term_loss_absorbed_cents": st_absorbed_c,
        "short_term_loss_absorbed": _cents_to_dec(st_absorbed_c),
        "long_term_loss_absorbed_cents": lt_absorbed_c,
        "long_term_loss_absorbed": _cents_to_dec(lt_absorbed_c),
        "short_term_carryover_cents": st_carry_c,
        "short_term_carryover": _cents_to_dec(st_carry_c),
        "short_term_carryover_formatted": _fmt_cents(st_carry_c),
        "long_term_carryover_cents": lt_carry_c,
        "long_term_carryover": _cents_to_dec(lt_carry_c),
        "long_term_carryover_formatted": _fmt_cents(lt_carry_c),
        "total_carryover_cents": tot_carry_c,
        "total_carryover": _cents_to_dec(tot_carry_c),
        "total_carryover_formatted": _fmt_cents(tot_carry_c),
    }
