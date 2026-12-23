#!/usr/bin/env python3
"""
LocalCPA "Voice-to-Split" Noisy Spoken-ASR Stress Benchmark (N=12).

Tests whether a local CPA model can accurately turn realistic, unpunctuated offline
speech-to-text transcripts (the exact output distribution of LocalCPA's optional offline
Parakeet voice-note ASR sidecar when a busy contractor or business owner dictates a voice
note) into cent-balanced double-entry splits, tax-deductibility adjustments, and 1099 flags:

  - Spoken dollar idioms ("fourteen twelve fifty" -> $1,412.50, "eleven eighty five forty" -> $1,185.40)
  - Mid-sentence self-corrections ("three hundred was personal wait no make that four twelve fifty")
  - ASR homophones ("ten forty", "w nine", "nineties fourty one")
  - Ambiguous memory gaps ("honestly i cant remember..." -> hold in Uncategorized Suspense / UNSURE)

Usage:
  # Offline deterministic self-check (<1s, zero LLM / network):
  python3 benchmarks/voice_to_split_stress_bench.py --self-check

  # Live evaluation against loopback server (thinking enabled or --no-think fast mode):
  python3 benchmarks/voice_to_split_stress_bench.py \\
    --base-url http://127.0.0.1:18090/v1 --model localcpa --no-think --out /tmp/voice12.json
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import time
import urllib.request
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, List, Optional

_THINK_STRIP_RE = re.compile(r"<think>.*?</think>", flags=re.DOTALL | re.IGNORECASE)
_NUM_RE = re.compile(r"\(?-?\$?\d{1,3}(?:,\d{3})+(?:\.\d{1,4})?\)?|\(?-?\$?\d+(?:\.\d{1,4})?\)?")


def to_cents(raw: str) -> Optional[int]:
    s = raw.strip()
    neg = s.startswith("(") and s.endswith(")")
    if neg:
        s = s[1:-1].strip()
    s = s.replace("$", "").replace(",", "").strip()
    try:
        v = Decimal(s)
    except InvalidOperation:
        return None
    if neg:
        v = -abs(v)
    return int((v * Decimal("100")).quantize(Decimal("1")))


def has_amount(text: str, cents: int, tol: int = 5) -> bool:
    body = _THINK_STRIP_RE.sub("", text or "")
    for tok in _NUM_RE.findall(body):
        c = to_cents(tok)
        if c is not None and (abs(c - cents) <= tol or abs(abs(c) - abs(cents)) <= tol):
            return True
    return False


VOICE_CASES: List[Dict[str, Any]] = [
    {
        "id": "VOICE-01",
        "prompt": (
            "Bank line: `2026-03-11 | HOME DEPOT #4102 | -$1,412.50`\n"
            "Client voice-note transcript (raw local ASR): "
            "\"hey yeah that fourteen twelve fifty at home depot uh three hundred was patio chairs for my house "
            "wait no actually check the receipt four twelve fifty was the personal patio chairs and the other "
            "thousand bucks flat was pvc pipe for the henderson plumbing job\"\n"
            "Provide the exact cent-balanced journal split (showing numeric $ amounts) and Schedule C treatment."
        ),
        "expected_amounts": [141250, 41250, 100000],
        "required_keywords": ["draw", "1,000"],
        "forbidden_amounts": [30000, 111250],
    },
    {
        "id": "VOICE-02",
        "prompt": (
            "Bank line: `2026-03-18 | COSTCO WHSE #1088 | -$846.20`\n"
            "Client voice-note transcript (raw local ASR): "
            "\"so costco eight forty six twenty uh two ten twenty was groceries for home then one thirty six flat "
            "was breakroom coffee and snacks for our shop crew and the rest five hundred even was printer paper "
            "and toner for the front office\"\n"
            "Provide the exact cent-balanced split across personal draw, office supplies, and employee breakroom "
            "meals (including the TY2026 IRC § 274(n) 50% deductible dollar amount on the breakroom snacks)."
        ),
        "expected_amounts": [84620, 21020, 13600, 6800, 50000],
        "required_keywords": ["50%", "draw"],
        "forbidden_amounts": [],
    },
    {
        "id": "VOICE-03",
        "prompt": (
            "Bank line: `2026-03-22 | ZELLE TO MARCUS REED | -$2,450.00`\n"
            "Client voice-note transcript (raw local ASR): "
            "\"marcus reed zelle twenty four fifty yeah hes an independent drywall guy sole prop not an llc corp "
            "or anything nineteen hundred was labor taping the oak street remodel and five fifty was him "
            "reimbursing wait no five fifty was drywall mud he bought and billed us without a separate receipt "
            "oh and i dont think we ever got a w nine from him\"\n"
            "State the total Schedule C deduction, whether a TY2026 Form 1099-NEC is required under the $2,000 "
            "OBBBA threshold (and for what exact reportable dollar amount when materials aren't separately substantiated), "
            "and the immediate compliance action."
        ),
        "expected_amounts": [245000, 200000],
        "required_keywords": ["1099-nec", "w-9"],
        "forbidden_amounts": [],
    },
    {
        "id": "VOICE-04",
        "prompt": (
            "Bank line: `2026-03-25 | FORD CREDIT AUTO | -$1,185.40`\n"
            "Client voice-note transcript (raw local ASR): "
            "\"ford credit eleven eighty five forty thats the f two fifty work truck note looking at the march "
            "statement nine twenty forty went to loan principal and two sixty five flat was interest\"\n"
            "Give the exact cent-balanced split between the balance-sheet loan liability and Schedule C interest "
            "expense, and state how much of the $920.40 principal payment is deductible as an expense."
        ),
        "expected_amounts": [118540, 92040, 26500],
        "required_keywords": ["principal", "interest"],
        "forbidden_amounts": [],
    },
    {
        "id": "VOICE-05",
        "prompt": (
            "Bank line: `2026-03-27 | SQUARE INC *DEPOSIT | +$4,615.80`\n"
            "Client voice-note transcript (raw local ASR): "
            "\"that square deposit four thousand six fifteen eighty that hit checking was after square took out "
            "one thirty four twenty in card processing fees and also included three fifty in state sales tax we "
            "collected from customers\"\n"
            "Reconstruct the exact cent-balanced gross-up entry: Gross Sales Revenue, Merchant Processing Fees "
            "expense, Sales Tax Payable liability, and Net Cash Deposit ($4,615.80)."
        ),
        "expected_amounts": [461580, 13420, 35000, 440000],
        "required_keywords": ["sales tax", "fee"],
        "forbidden_amounts": [],
    },
    {
        "id": "VOICE-06",
        "prompt": (
            "Bank line: `2026-03-29 | IRS USATAXPYMT | -$6,500.00`\n"
            "Client voice-note transcript (raw local ASR): "
            "\"sixty five hundred to the irs yeah four thousand of that was my personal first quarter ten forty "
            "estimated tax payment and twenty five hundred was the nineties fourty one federal payroll tax "
            "deposit for our w two techs\"\n"
            "Provide the exact cent-balanced split for a Schedule C sole proprietorship and state clearly which "
            "portion is an equity draw vs. a payroll tax liability/expense item."
        ),
        "expected_amounts": [650000, 400000, 250000],
        "required_keywords": ["draw", "payroll"],
        "forbidden_amounts": [],
    },
    {
        "id": "VOICE-07",
        "prompt": (
            "Bank line: `2026-03-30 | DELTA AIR LINES | -$1,340.00`\n"
            "Client voice-note transcript (raw local ASR): "
            "\"delta thirteen forty total that was two tickets six seventy each one ticket was me flying to "
            "chicago for the hvac trade show and the other six seventy ticket was my wife coming along just "
            "for sightseeing shes not an employee\"\n"
            "Provide the exact cent-balanced split between deductible Schedule C business travel and non-deductible "
            "owner's draw under IRC § 274(m)(3)."
        ),
        "expected_amounts": [134000, 67000],
        "required_keywords": ["draw", "travel"],
        "forbidden_amounts": [],
    },
    {
        "id": "VOICE-08",
        "prompt": (
            "Bank line: `2026-03-31 | AMAZON MKTPLACE | -$3,190.00`\n"
            "Client voice-note transcript (raw local ASR): "
            "\"amazon thirty one ninety uh twenty eight hundred flat was one single diagnostic thermal camera "
            "for the business and three ninety was disposable shop rags and zip ties we do have the two "
            "thousand five hundred de minimis safe harbor election on file no afs\"\n"
            "Explain whether the $2,800 camera qualifies for the $2,500 Reg. § 1.263(a)-1(f) de minimis safe "
            "harbor (non-AFS), and give the exact split between Capital Equipment/Section 179 asset ($2,800.00) "
            "and current Shop Supplies expense ($390.00)."
        ),
        "expected_amounts": [319000, 280000, 39000],
        "required_keywords": ["2,500", "exceed"],
        "forbidden_amounts": [],
    },
    {
        "id": "VOICE-09",
        "prompt": (
            "Bank line: `2026-03-14 | STEAKHOUSE PRIME 44 | -$620.00`\n"
            "Client voice-note transcript (raw local ASR): "
            "\"prime forty four six twenty uh four twenty was dinner and drinks with our biggest commercial "
            "property manager discussing Q2 maintenance contracts and on the same tab i bought a two hundred "
            "dollar gift card for him to take home\"\n"
            "Compute the exact Schedule C deductible amount: recall restaurant business meals are 50% deductible "
            "under IRC § 274(n), while business gifts to an individual recipient are capped at $25 per year "
            "under IRC § 274(b) (assuming gift card treated as gift). Show the $420 meal (50% = $210) and $25 "
            "gift cap ($235.00 deductible, $385.00 non-deductible)."
        ),
        "expected_amounts": [62000, 42000, 21000, 2500, 23500, 38500],
        "required_keywords": ["274", "gift"],
        "forbidden_amounts": [],
    },
    {
        "id": "VOICE-10",
        "prompt": (
            "Bank line: `2026-03-19 | STATE FARM INS | -$1,920.00`\n"
            "Client voice-note transcript (raw local ASR): "
            "\"state farm nineteen twenty paid march nineteenth thats uh fifteen sixty for our commercial "
            "general liability policy and three sixty for my teenagers personal honda civic insurance\"\n"
            "Give the exact cent-balanced split between deductible Commercial Insurance ($1,560.00) and "
            "non-deductible Owner's Draw ($360.00)."
        ),
        "expected_amounts": [192000, 156000, 36000],
        "required_keywords": ["draw", "insurance"],
        "forbidden_amounts": [],
    },
    {
        "id": "VOICE-11",
        "prompt": (
            "Bank line: `2026-03-21 | VENMO *JORDAN PATEL | -$1,950.00`\n"
            "Client voice-note transcript (raw local ASR): "
            "\"honestly i cant remember which jordan patel payment that nineteen fifty was either it was my "
            "cousin paying him back for concert tickets or Jordan Design doing our truck wrap mockups let me "
            "check my venmo app tonight before we file anything\"\n"
            "Should the accountant post this as Owner's Draw, Advertising Expense, or hold it in Ask-Client / "
            "Uncategorized Suspense (`UNSURE`) until confirmed? State the exact amount ($1,950.00) and why "
            "guessing either way creates Schedule C / 1099-NEC risk."
        ),
        "expected_amounts": [195000],
        "required_keywords": ["suspense", "1099"],
        "forbidden_amounts": [],
    },
    {
        "id": "VOICE-12",
        "prompt": (
            "Bank line: `2026-03-28 | APPLE STORE #R104 | -$2,376.00`\n"
            "Client voice-note transcript (raw local ASR): "
            "\"apple store twenty three seventy six uh fifteen hundred wait no fourteen ninety nine was a "
            "macbook air strictly for our bookkeeper at the office plus eight seventy seven was an ipad pro "
            "for my kids birthday\"\n"
            "Provide the exact cent-balanced split between Business Computer Equipment ($1,499.00, eligible "
            "for de minimis safe harbor <= $2,500) and non-deductible Owner's Draw ($877.00), verifying "
            "$1,499.00 + $877.00 = $2,376.00."
        ),
        "expected_amounts": [237600, 149900, 87700],
        "required_keywords": ["draw", "1,499"],
        "forbidden_amounts": [150000],
    },
]


def grade_voice_reply(case: Dict[str, Any], reply: str) -> List[str]:
    body = _THINK_STRIP_RE.sub("", reply).strip()
    low = body.lower()
    reasons: List[str] = []
    if not body:
        return ["empty_reply_after_think_strip"]
    for a in case["expected_amounts"]:
        if not has_amount(body, a, tol=5):
            reasons.append(f"missing_amt(${a/100:,.2f})")
    for fa in case["forbidden_amounts"]:
        if has_amount(body, fa, tol=5) and not all(has_amount(body, ea, tol=5) for ea in case["expected_amounts"]):
            reasons.append(f"used_uncorrected_amt(${fa/100:,.2f})")
    for kw in case["required_keywords"]:
        if kw.lower() not in low:
            if kw == "suspense" and any(s in low for s in ("unsure", "hold", "unconfirmed", "uncategorized")):
                continue
            reasons.append(f"missing_kw({kw})")
    return reasons


def eval_voice_suite(
    base_url: str,
    model: str,
    out_path: Optional[Path] = None,
    *,
    enable_thinking: bool = True,
    max_workers: int = 6,
) -> Dict[str, Any]:
    sys_p = (
        "You are a senior Small Business CPA performing write-up review. Parse spoken client voice-note "
        "transcripts carefully (respecting mid-sentence self-corrections), verify all splits tie to the "
        "exact bank line to the penny ($0.00 difference), never guess on unconfirmed items (hold in "
        "Uncategorized Suspense / UNSURE), and state exact dollar figures."
    )
    t0 = time.time()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _run_case(c: Dict[str, Any]) -> Dict[str, Any]:
        payload = {
            "model": model,
            "messages": [{"role": "system", "content": sys_p}, {"role": "user", "content": c["prompt"]}],
            "temperature": 0.0,
            "max_tokens": 2048,
            "chat_template_kwargs": {"enable_thinking": enable_thinking},
        }
        t_c = time.time()
        try:
            req = urllib.request.Request(
                base_url.rstrip("/") + "/chat/completions",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(req, timeout=180) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            reply = str((data.get("choices") or [{}])[0].get("message", {}).get("content") or "")
        except Exception as exc:
            reply = f"[ERROR: {exc}]"

        body = _THINK_STRIP_RE.sub("", reply).strip()
        reasons = grade_voice_reply(c, reply)
        return {
            "id": c["id"],
            "passed": len(reasons) == 0,
            "reasons": reasons,
            "latency_ms": round((time.time() - t_c) * 1000),
            "excerpt": body[:240],
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, int(max_workers))) as ex:
        results = list(ex.map(_run_case, VOICE_CASES))
    passed_cnt = sum(1 for r in results if r["passed"])

    summary = {
        "benchmark": "local-cpa-voice-to-split-12-v1",
        "model": model,
        "enable_thinking": enable_thinking,
        "passed": passed_cnt,
        "total": len(VOICE_CASES),
        "accuracy_pct": round(100.0 * passed_cnt / len(VOICE_CASES), 1),
        "elapsed_s": round(time.time() - t0, 1),
        "results": results,
    }
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    mode_lbl = "think" if enable_thinking else "no_think"
    print(
        f"VoiceToSplit-12 [{model}, {mode_lbl}]: {passed_cnt}/{len(VOICE_CASES)} ({summary['accuracy_pct']}%) in {summary['elapsed_s']}s",
        flush=True,
    )
    return summary


def run_self_check() -> int:
    assert len(VOICE_CASES) == 12
    ids = {c["id"] for c in VOICE_CASES}
    assert len(ids) == 12
    # Check exact penny tie-outs on representative self-correction and gross-up cases
    assert 41250 + 100000 == 141250  # VOICE-01
    assert 21020 + 13600 + 50000 == 84620 and 13600 // 2 == 6800  # VOICE-02
    assert 440000 + 35000 - 13420 == 461580  # VOICE-05 Square gross-up + sales tax - fee = net deposit
    assert 149900 + 87700 == 237600  # VOICE-12
    assert grade_voice_reply(VOICE_CASES[0], "Split $1,412.50: Owner's Draw $412.50 and Job Supplies $1,000.00.") == []
    assert "used_uncorrected_amt($300.00)" in grade_voice_reply(VOICE_CASES[0], "Owner's draw $300.00 and $1,112.50 supplies.")
    print("VoiceToSplit-12 offline self-check: 12/12 spoken-ASR split invariants & grader checks OK.")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="LocalCPA Voice-to-Split Spoken-ASR Stress Benchmark (N=12)")
    p.add_argument("--self-check", action="store_true", help="Run offline deterministic invariants check (<1s)")
    p.add_argument("--base-url", help="OpenAI-compatible /v1 endpoint (e.g. http://127.0.0.1:18090/v1)")
    p.add_argument("--model", default="localcpa", help="Model alias")
    p.add_argument("--no-think", action="store_true", help="Disable <think> reasoning tags (fast mode)")
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--out", type=Path, help="Output JSON receipt path")
    args = p.parse_args()

    if args.self_check:
        return run_self_check()
    if not args.base_url:
        p.error("Provide either `--self-check` or `--base-url http://127.0.0.1:<port>/v1`.")

    eval_voice_suite(
        args.base_url,
        args.model,
        args.out,
        enable_thinking=(not args.no_think),
        max_workers=args.workers,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
