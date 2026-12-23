# LocalCPA Post-Training, Quantization & `8B` vs. `Qwen3.5-9B` Verdict (2026-12-22)

> **Audience:** Maintainers and future agents picking up LocalCPA companion-model work, runtime tuning (`src/local_cpa/local_llm_runtime.py`), or interactive manual verification.
>
> **Mandatory Gate ([`AGENTS.md`](../AGENTS.md) §2.8):** Never auto-promote a new checkpoint or change user-facing model behavior as "done" from automated benchmarks alone — always walk through interactive manual testing with the maintainer across real CPA workflows before shipping.

---

## 1. Executive Summary & Product Offering Verdict (`8B` vs. `Qwen3.5-9B`)

Across `442+` zero-overlap evaluation items — plus an 8-workflow CPA partner product audit ([`benchmarks/hands_on_cpa_eval.py`](../benchmarks/hands_on_cpa_eval.py)) and a 12-case spoken contractor voice-note stress test ([`benchmarks/voice_to_split_stress_bench.py`](../benchmarks/voice_to_split_stress_bench.py)) — we answered two core product questions:

### 1.1 Should LocalCPA offer `Qwen3-8B` (`5.09 GB`) alongside `Qwen3.5-9B` (`5.28–5.89 GB`)?
**Verdict: NO — drop `8B` completely and ship ONLY `Qwen3.5-9B` for the 16 GB laptop tier (`tier1_laptop_8b`).**

1. **Nearly identical laptop RAM/disk footprint:** `LocalCPA-Qwen3-8B-v0.2-UD-Q4_K_XL-IntraGPTQ-d10.gguf` is **`5.09 GB`**, whereas `LocalCPA-Qwen3.5-9B-v0.3.4-UD-Tacita-SeqGPTQ-d10.gguf` is **`5.28 GiB`** (`5.67 GB` decimal) and `v0.3.2-UD-Q4_K_XL-IntraGPTQ-d10.gguf` is **`5.89 GB`**. All fit comfortably on a 16 GB Apple Silicon Mac or 8 GB+ GPU / 16 GB+ RAM Windows PC.
2. **`8B` failed real CPA partner checks (`5 / 8` = `62.5%` in `92.1s` on `HandsOn-8`):**
   - Missed the 50% `IRC § 274(n)` breakroom meal deduction math (`$150.00`) on a commingled Costco split (`WF2`).
   - Botched the `IRC § 199A` SSTB phase-out ceiling explanation on `$310,000` taxable income (`WF4`).
   - Dropped Rico Tile's missing W-9 / `$2,450.00` `1099-NEC` compliance action when contrasting Zelle vs. Amex `§ 6050W` (`WF6`).
   - Scored only **`13 / 24` (`54.2%`, `1 / 4` on `Form 7203` S-Corp shareholder basis)** on patched blind `TaxBench-24`.
3. **`Qwen3.5-9B` (`v0.3.2` & `v0.3.4`) with `--reasoning-budget 512` aced `HandsOn-8` (`8 / 8` = `100.0%` in `69.4s–71.6s`)** — running **`20+` seconds faster** than `8B`, jumping **`+33.3` percentage points** on blind `TaxBench-24` (`13/24 -> 21/24`, **`87.5%`**), hitting **`100 / 100`** on `calc_ab_100` (`v0.3.4`), **`25–26 / 30` (`83.3%–86.7%`)** on [`benchmarks/accountant_life_30.py`](../benchmarks/accountant_life_30.py) (beating even the `31 GB` `Qwen4-35B-A3B` desktop model's `22 / 30`!), and retaining native `Qwen3.5` multimodal vision architecture for future receipt/W-9 OCR.

---

## 2. Runtime Reasoning Cap (`--reasoning-format deepseek-legacy --reasoning-budget 512` — Wired & Verified)

> [!NOTE]
> **Status (Wired & Interactively Verified 2026-12-23):**
> - [`src/local_cpa/local_llm_runtime.py`](../src/local_cpa/local_llm_runtime.py) (`ModelTierSpec`, `build_llama_server_command`, and `LocalAIRuntimeManager`) now launches `llama-server` (`b13604`) with `--reasoning-format deepseek-legacy --reasoning-budget 512`.
> - [`src/local_cpa/web.py`](../src/local_cpa/web.py) (`run_local_llm_chat`) streams OpenAI `/v1/chat/completions` SSE `delta.reasoning_content` / `delta.content` / `delta.tool_calls` events live to `/api/chat/stream` and deduplicates `deepseek-legacy` `reasoning_trace` blocks, while [`src/local_cpa/classifier.py`](../src/local_cpa/classifier.py) (`enable_thinking=False` + `json_schema` + `logprobs`) stays in `REASONING_BUDGET_IDLE` passthrough.
> - [`src/local_cpa/setup_wizard.py`](../src/local_cpa/setup_wizard.py) (`localcpa setup --client omp`) also generates a non-destructive `local-cpa-omp.yml` overlay (`tools.commands: false`, `mcp.startupTimeoutMs: 0`) so `omp v19+` exposes LocalCPA MCP schemas natively on Turn 1 without altering global coding defaults.

Look at the measured A/B difference on the **exact same `Qwen3.5-9B` GGUFs** (`v0.3.2` and `v0.3.4`) with and without `--reasoning-format deepseek-legacy --reasoning-budget 512`:

| Checkpoint | `llama-server` Reasoning Cap | `HandsOn-8` | `AccountantLife-30` | `VoiceToSplit-12` (`think=True`) | What Happened Without the Cap |
|---|---|---:|---:|---:|---|
| `9B-v0.3.2-IntraGPTQ-d10` (`5.89 GB`) | Uncapped (`default`) | `4 / 8` (`50.0%`, `109.0s`) | `22 / 30` (`73.3%`, `210.0s`) | `3 / 12` (`25.0%`) | 4 of 8 `HandsOn-8` replies returned blank `""` after `<think>` hit `max_tokens` |
| **`9B-v0.3.2-IntraGPTQ-d10` (`5.89 GB`)** | **`--reasoning-budget 512`** | **`8 / 8` (`100.0%`, `71.6s`)** | **`26 / 30` (`86.7%`, `100.2s`)** | **`9 / 12` (`75.0%`, `20.6s`)** *(11/12 `no_think`)* | **`2.1×` faster, zero blank cutoffs, `+4` pts on `AccountantLife-30`** |
| `9B-v0.3.4-Tacita-SeqGPTQ-d10` (`5.28 GiB`) | Uncapped (`default`) | — | `22 / 30` (`73.3%`, `204.4s`) | — | Verbose `<think>` on splits (`4/6`) & zero-jargon chasers (`3/6`) |
| **`9B-v0.3.4-Tacita-SeqGPTQ-d10` (`5.28 GiB`)** | **`--reasoning-budget 512`** | **`8 / 8` (`100.0%`, `69.4s`)** | **`25 / 30` (`83.3%`, `74.6s`)** | — *(9/12 `no_think` in `12.9s`)* | **`2.74×` faster (`204.4s -> 74.6s`), `6/6` Splits & `6/6` Schemas** |

### Safe Wiring Checklist for the Next Agent
1. Verify pinned `ggml-org/llama.cpp` release `b13604` (`PINNED_LLAMA_ENGINES` in `src/local_cpa/local_llm_runtime.py`) accepts `--reasoning-format deepseek-legacy --reasoning-budget 512` across macOS `arm64` Metal, Windows `x64`/`arm64`, and Linux.
2. Confirm `src/local_cpa/web.py` (line `801`: `msg.get("thinking") or msg.get("reasoning_content") or msg.get("reasoning")`) and streaming SSE reasoning progress in `src/local_cpa/static/app.js` render `reasoning_content` cleanly while `src/local_cpa/classifier.py` fast JSON payee classification (`enable_thinking=False`) stays unaffected.
3. Update `tests/test_local_llm_runtime.py` and run interactive manual CPA workflow testing with the maintainer per `AGENTS.md` §2.8.

---

## 3. Master Benchmark Lineage (`v0.1` $\rightarrow$ `v0.3.4`, Zero Benchmark Leakage)

All runs below used `0.0%` prompt/entity overlap with training data and `100%` exclusion of all 4 `TaxBench-24` tax calculators from post-training:

| Checkpoint | Size | `HandsOn-8` | `AccountantLife-30` | `calc100` (`think` / `fast`) | `Red-Team-30` (`strict / core`) | Blind `TaxBench-24` | `SMB Write-Up` (`strict / acc`) | `MMLU-100` | `VoiceToSplit-12` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Stock `Qwen3-8B` (`Q8_0`) | `8.2 GB` | — | `22/30` (`116s`) | `79` / `94` | `14 / 15` | `15/24` | `8 / 10` | `65.0%` | `7/12` (`367s`) |
| `LocalCPA-8B-v0.1` (`Q8_0` / `Q4_K_XL`) | `8.2 / 4.9 GB` | — | `22/30` (`101s`) | `82` / `94` | `15 / 17` | `14/24` (`12/24` Q4) | `8 / 10` | `71.0%` | `7/12` (`291s`) |
| `LocalCPA-8B-v0.2` (`UD-Q4_K_XL` `imatrix`) | `4.9 GB` | — | `23/30` (`49s`) | `92` / `93` | `15 / 19` | `14/24` | `8 / 10` | `71.0%` | `10/12` (`186s`) |
| `LocalCPA-8B-v0.2` (`IntraGPTQ-d10`) | `5.09 GB` | `5/8` (`92.1s`) | `23/30` (`137s`) | `88` / `94` | `17 / 20` | `14/24` (`13/24` patched) | `8 / 10` | `71.0%` | `10/12` (`83s`) |
| `LocalCPA-8B-v0.2.1` (`IntraGPTQ-d10`, 4-bit RL) | `5.09 GB` | — | `23/30` (`5/6` Close) | `81` / `94` | `13 / 15` | `15/24` | `8 / 10` | `62.0%` | `9/12` (`27s`) |
| `LocalCPA-9B-v0.3` (`Q4_K_M`, post-`calc.py` fix) | `5.29 GB` | — | `19/30` | — / `100` | `14 / 17` | `20/24` (`106s`) | `8 / 10` | — | `7/12` (`no_think`) |
| `LocalCPA-9B-v0.3.1` (`Q4_K_M`, Sparse `UOPD`) | `5.29 GB` | — | `22/30` | — / `100` | `15 / 18` | `20/24` (`3/3` `NEEDS_FACTS`) | `8 / 10` | — | `8/12` (`no_think`) |
| **`LocalCPA-9B-v0.3.2` (`Q4_K_M`, `rb=512`)** | **`5.29 GB`** | **`8/8` (`79.6s`)** | `22/30` *(uncapped)* | — / **`100`** | `14 / 19` | **`21/24` (`3/3` `NEEDS_FACTS`)** | **`8 / 10`** | — | `8/12` (`no_think`) |
| **`LocalCPA-9B-v0.3.2` (`IntraGPTQ-d10`, `rb=512`)** | **`5.89 GB`** | **`8/8` (`71.6s`)** | **`26/30` (`86.7%`, `100s`)** | — / `98` | **`16 / 21` (`70%` core)** | **`21/24` (`OBBBA 6/6`)** | `7 / 10` | — | **`11/12` (`no_think`, `18s`)** |
| **`LocalCPA-9B-v0.3.4` (`Tacita-SeqGPTQ-d10`, `rb=512`) [LIVE `v0.6.0`]** | **`5.28 GiB`** | **`8/8` (`69.4s`)** | **`25/30` (`83.3%`, `75s`)** | — / **`100`** | **`17 / 19`** | **`21/24` (`87.5%`)** | **`8 / 10`** | — | `9/12` (`no_think`, `13s`) |
| Reference: `Qwen4-35B-A3B` (`UD-Q4_K_XL` Desktop) | `~20–31 GB` | — | `22/30` | — / `100` | **`29 / 29`** | `20/24` | — | — | — |

---

## 4. Five Proven Engineering Laws (Do Not Re-Learn the Hard Way)

1. **Keep Every RL / `Dr. GRPO` / `UOPD` Stage in 100% Pure BF16 (Never 4-Bit NF4 QLoRA RL):**
   - `v0.2.1` proved that running on-policy RL (`Dr. GRPO`) atop a `4-bit NF4` QLoRA base and merging back into BF16 degraded general accounting knowledge (`MMLU` `71.0% -> 62.0%–66.0%`) and `Red-Team-30` (`17/20 -> 13/15`). All `v0.3.1–v0.3.4` runs stayed strictly **100% pure BF16**.
2. **Stage-2 Hindsight-Hint On-Policy Rescue Solves `0/K` Hard-Prompt Starvation (`7.9×` Pair Yield):**
   - When hard multi-field tool or `NEEDS_FACTS` prompts score `0/4` natural rollouts, re-sampling on-policy with brief directional hindsight hints (stripped before constructing the final training prompt) multiplied verified student-distribution pairs `7.9×` (`36 -> 285`) without off-policy SFT tool-format drift.
3. **3-Pass Offline Top-64 Sparse-Logit `UOPD` Distills `35B-A3B -> 9B` on a Single 32 GB GPU (`0` Cloud GPUs Needed):**
   - Because `Qwen/Qwen3.5-35B-A3B` and `Qwen/Qwen3.5-9B` share the exact `248,320` tokenizer, running (Pass 1) student rollout generation -> (Pass 2) teacher Top-64 sparse log-prob caching to disk -> (Pass 3) pure-BF16 student LoRA `UOPD` peaked at **`21.6 GB` VRAM** on `desktop`'s `RTX PRO 4500 Blackwell 32 GB`.
4. **`float64` Damped Cholesky GPTQ (`--damp 0.10`, `IntraGPTQ-d10` & `Tacita-SeqGPTQ-d10`) Cuts Layer MSE by `63%–67%` Over `imatrix`:**
   - Across four consecutive builds (`8B-v0.2`, `8B-v0.2.1`, `9B-v0.3.2`, `9B-v0.3.4`), exact `float64` upper-Cholesky $U^T U = (H + 0.10 \bar{d} I)^{-1}$ with assistant-token weighting (`1.5×–3.0×`), 2-pass `Q4_K` sub-block scale search, and Gated-DeltaNet V-head unpermutation / `ssm_out` higher-bit protection ([`docs/model-compression-research-2026-12-22.md`](./model-compression-research-2026-12-22.md)) consistently beat `ggml` `imatrix` and even `Q8_0` on OOD `Red-Team-30` and `VoiceToSplit-12` while staying 100% compatible with unmodified `llama.cpp`.
5. **Tool Schema & Parameter Normalization (`src/local_cpa/calc.py`) Unlocks Massive Latent Accuracy:**
   - Normalizing `agi`-first deduction thresholds and explicit `NEEDS_FACTS` statutory abstention prompts in `calc.py` lifted `Qwen3.5-9B` on unseen `TaxBench-24` from `15/24 -> 20–21/24` without changing a single core `Decimal` tax formula.

---

## 5. Remote `ssh desktop` Workspace Map & Compute Hygiene

All training pipelines, raw JSON benchmark receipts, and GGUF checkpoints reside on `ssh desktop` (`NVIDIA RTX PRO 4500 Blackwell 32 GB`, `60 GiB` DDR5 RAM):

- **`/home/m/src/cpa-america-v034/`** — Live `v0.6.0` shipped `LocalCPA-Qwen3.5-9B-v0.3.4-UD-Tacita-SeqGPTQ-d10.gguf` (`5.28 GiB`, Hugging Face [`mzeidan/LocalCPA-Qwen3.5-9B-v0.3.4-GGUF`](https://huggingface.co/mzeidan/LocalCPA-Qwen3.5-9B-v0.3.4-GGUF)), `seq_gptq_qwen35_v034.py`, `UD-Tacita-v2-Qwen35-9B.txt`, and `results/scorecard_*.json`.
- **`/home/m/src/cpa-america-v032/`** — Expanded Pure-BF16 Sparse-Logit `UOPD` + 112-layer Hybrid `IntraGPTQ-d10` (`models/LocalCPA-Qwen3.5-9B-v0.3.2-UD-Q4_K_XL-IntraGPTQ-d10.gguf`, `5.89 GB`, `26/30` `AccountantLife-30` & `11/12` `VoiceToSplit-12`).
- **`/home/m/src/cpa-america-v031/` & `/home/m/src/cpa-america-v03/`** — Initial `Qwen3.5-9B` SFT/RLVR (`v0.3`) and first 3-pass Sparse `UOPD` (`v0.3.1`).
- **`/home/m/src/cpa-america-v02/`** — `Qwen3-8B` `v0.2` & `v0.2.1` pipelines, custom CUDA `scripts/localcpa-gptq` (`--intra-gptq` 2-pass `Q4_K` nibble solver), and `results/verdict_*.json` (`8B` vs. `9B` hands-on comparison receipts).
- **Standing Desktop Service Invariant:** Whenever borrowing GPU VRAM on `ssh desktop`, stop `qwen4-35b-a3b-uncensored.service` cleanly beforehand and **always restore `systemctl --user start qwen4-35b-a3b-uncensored.service` (or system unit) to `active` when finished** (currently `active`; `0` Google Colab sessions running).
