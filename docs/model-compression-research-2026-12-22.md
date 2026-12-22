# Local Model Carving & Quantization Research Notes (2026-12-22)

> **Audience:** Future agents and maintainers working on the LocalCPA companion model suite (`LocalCPA-8B`, `LocalCPA-14B`, `LocalCPA-35B-A3B`, `Tacita-SeqGPTQ` quantization, and [`benchmarks/`](../benchmarks/README.md)).
>
> **Mandatory Gate ([`AGENTS.md`](../AGENTS.md) §2.8):** Nothing in this document authorizes auto-shipping or auto-promoting a new model tier. Any candidate checkpoint produced from these experiments **must** pause for heavy interactive manual testing with the maintainer across real CPA workflows before promotion in [`src/local_cpa/local_llm_runtime.py`](../src/local_cpa/local_llm_runtime.py).

---

## 1. Context & Audited Source

- **Trigger:** `@shonuudle` X thread (2026-12-22, [`status/2135200646123209096`](https://x.com/shonuudle/status/2135200646123209096) / [`status/2135204316608876884`](https://x.com/shonuudle/status/2135204316608876884)) and open-source code in [`ParkingSoman/Cale_Experimentation` (`feat/qwen4-35b-bookmark-core`, commit `fd44f82b` / `56716673`)](https://github.com/ParkingSoman/Cale_Experimentation/tree/feat/qwen4-35b-bookmark-core).
- **Why It Matters to LocalCPA:**
  - In [`benchmarks/README.md`](../benchmarks/README.md), **`Qwen4-35B-A3B` (`UD-Q4_K_XL`) + LocalCPA Tools** scores **`29/30` (`96.7%`)** on `Red-Team-30` (`218.6s`), compared to `14–19/30` for dense `8B`/`14B` models.
  - Despite activating only `~3B` parameters per token, full `Qwen4-35B-A3B` requires `~20 GB` in 4-bit GGUF — too large for LocalCPA's primary 16 GB CPA laptop tier (`tier1_laptop_8b`, `~4.9–5.7 GB` in [`src/local_cpa/local_llm_runtime.py`](../src/local_cpa/local_llm_runtime.py)).
  - `Cale_Experimentation` investigates zero-SGD MoE carving on the **exact `Qwen4-35B-A3B` architecture** (`40` layers: `30` Gated DeltaNet + `10` Full Attention, `D = 2048`, `256` routed SwiGLU experts × `512` channels + `shared_expert` + HyperConnections `HC = 4`).

---

## 2. Red-Team Audit: Do NOT Replicate the `<3B` Zero-SGD Recipe

Auditing the raw transcripts (`research/qwen4_35b_lab/decomposition/avengers_results/transcripts/caveman_*.md`), cold-eval receipts (`m5_cold_u17d_1_raw32k_sub3b.json`), and MILP spectral audit (`math_derivation_core/out/spectral_theorem_40l.json`) revealed four disqualifying flaws in the headline `<3B` (`96–97%` MoE cut, zero-SGD, pure-BF16) operating point:

1. **Multi-turn tool & copy fidelity collapses (`1/12` to `4/12` vs. `10/11` parent):**
   - Across all 14 committed builds (`av1`–`av12b`), end-to-end scores on their 12-task suite (`V1–V12`) stayed between `1/12` and `4/12`, with **13 of 14 builds scoring `0/4` on the `agentic` group** (calculator fidelity chains, CSV joins, unit-test bugfixes, TSV timeline gaps).
   - Their top standalone M5 checkpoint (`U17D_1_Raw32K`, `2.961B`) scored `1/8` on basic arithmetic, `0/6` on entity copying, and `1/5` on Socratic reasoning, and their formal feasibility audit returned `"feasibility_gate_sub3b_pass": false` (`mean_layer_rel_H = 0.5997`, `max_layer_rel_H = 0.9715`).
2. **CPA-fatal failure modes at `mean_rel_chol ≈ 0.64–0.75` (~65% layer residual error):**
   - **Self-Prior Hijack (`Cat_C_IgnoredOrCorruptedOutput`):** The `<3B` model calls `calc('42 - 15 + 80 - 29 + 35 - 11') -> 102`, reads `102`, and *argues with the calculator* in favor of its wrong Turn-1 `<think>` sum (`77`).
   - **Exact-cent / digit / minus-sign corruption:** Drops negative terms (`-29`) when reading CSVs or mutates 8-digit numbers (`48291486 -> 4829486`) — fatal for `$0.00` bank tie-outs.
   - **Lexical amnesia:** Excising 97% of MoE neurons deletes enough domain nouns that unfamiliar entities cause the model to dismiss valid prompts as *"fictional / garbled nonsense"* instead of calling tools (`av4–av9`). An accounting assistant must still recognize terms like `Form 1099-NEC`, `ASC 842`, `IRC § 199A SSTB`, `Gusto Net Pay`, and `Stripe Payout` to pick the right tool or trigger `NEEDS_FACTS`.
3. **Unquantized BF16 wastes RAM (`6.04 GB` > 4-bit 8B/9B):**
   - A `2.96B` unquantized BF16 checkpoint consumes **`6.04 GB` RSS**, which is *larger* than `LocalCPA-Qwen3.5-9B-v0.3.4-UD-Tacita-SeqGPTQ-d10.gguf` (`5.66 GB`) and `LocalCPA-Qwen3-8B-v0.1-UD-Q4_K_XL.gguf` (`4.9 GB`).
4. **Ragged per-expert channel buckets break stock `llama.cpp`:**
   - Their `hyper_moe.py` packs uneven expert widths (`64`, `192`, `512` channels) into 3 custom MLX `gather_qmm` width buckets. LocalCPA ships **unmodified, SHA-256-pinned `ggml-org/llama.cpp` (`b13604`)** across macOS Metal, Windows Vulkan/CPU, and Linux ([`src/local_cpa/local_llm_runtime.py`](../src/local_cpa/local_llm_runtime.py)), which requires uniform expert tensor shapes `(n_experts, n_ff_exp, n_embd)`.

---

## 3. Three Worthwhile Experiments for Future Agents (Ranked by ROI)

### Experiment 1 [High ROI — New MoE Tier]: Stock-`llama.cpp`-Compatible Uniform Carving of `Qwen4-35B-A3B` (`11B–15B`, `A2.2B–A2.6B`) + Recovery KD + 4-Bit GGUF

**Thesis:** Dropping the artificial "zero-quant + zero-SGD + `<3B`" constraint turns their selection & refit math into a practical weapon. In `spectral_theorem_40l.json`, relaxing the MoE budget from `<3B` (`~3%` MoE) to **`8B–12B` (`~25%–35%` MoE)** slashes 36-layer predicted KL divergence by **6.7×–13.5×** (`0.0756 -> 0.0113 -> 0.0056 nats`) *before* any recovery distillation:

| Carved Target | Uniform Shape (`40L` Intact Backbone `~2.8B`) | Total / Active Params | Est. 4-Bit GGUF Size | Target Hardware Tier |
|---|---|---:|---:|---|
| **`LocalCPA-Qwen4-12B-A2.2B`** | `num_experts=96`, `moe_intermediate_size=384` (or `E=128, C=256`) | `~11.8B` / `~2.2B` | **`~6.2 GB`** | 16 GB Mac / 8 GB+ VRAM Windows PC (`2–3×` faster tok/s than dense 9B) |
| **`LocalCPA-Qwen4-15B-A2.6B`** | `num_experts=128`, `moe_intermediate_size=384` | `~14.9B` / `~2.6B` | **`~8.0 GB`** | 24–32 GB Office Box (smaller & `3–4×` faster tok/s than dense 14B `9.2 GB`) |

**4-Step Pipeline (Zero `llama.cpp` C++ Patches Required):**
1. **Keep backbone 100% untouched:** Preserve all 40 layers, `FullAttn`, `DeltaNet`, `HyperConnections (HC)`, `shared_expert`, and full `248K` vocabulary (`config.json` only changes `num_experts` and `moe_intermediate_size`, plus sliced `gate.weight` `(E_keep, D)` — converts cleanly with stock `convert_hf_to_gguf.py`). If `Qwen4` includes a separate `20.5B` `PLE` table, drop/omit `PLE` so closed-book facts defer to tools.
2. **Downstream Critical-Token Pullback-Fisher Scoring (`G_pull` / `H_40_crit`):**
   - Adapted from `metric_pullback_audit.py` and `hyper_select.py`: compute terminal logit Fisher $F_{\text{lm}}(h) = W_{\text{lm}}^\top (\operatorname{diag}(p) - p p^\top) W_{\text{lm}}$ blended with a **CPA Critical-Token Fisher Subspace** (`0–9`, `+ - * / = . , ( ) $ %`, `True/False/Yes/No`, `<tool_call>`, `</tool_call>`, `</think>`, `<|im_end|>`, `NEEDS_FACTS`, `IRC`, `ASC`, `GASB`), pulled back analytically layer-by-layer (`L = 39 -> 0`).
   - Rank experts (`E -> E_keep`) and uniform top channels (`512 -> C_keep`) by pullback-weighted activation energy $\text{score}_{e,c} = \sqrt{\mathbb{E}[a_{e,c}^2] \cdot (d_{e,c}^\top G_{\text{pull},L}\, d_{e,c})}$ over a **balanced** calibration mix (~50% general logic/prose, ~50% multi-turn CPA tool & abstention traces — never 100% tool traces, which caused `<tool_call>` over-triggering in `av10`).
3. **Closed-Form Matrix-Free Block-Jacobi PCG `W_down` Refit:**
   - Adapted from `hyper_solver.py`: before any SGD, solve the exact split-half ridge refit $\min_W \|H_A W - R_A\|_F^2 + \sum_j \lambda_j(m)\|W_j\|_2^2$ for `[W_down_kept; W_shared_down]` per layer (`mult_grid = (0.5, 2.5, 10.0, 50.0)`) using per-expert `(C_keep × C_keep)` Cholesky Block-Jacobi preconditioned CG.
4. **Short Recovery Distillation + `Tacita-SeqGPTQ` / `UD-Q4_K_XL` Export:**
   - Run a brief teacher-logit KD / LoRA recovery pass against full `Qwen4-35B-A3B` on zero-benchmark-leakage reasoning + accounting tool trajectories to heal residual router/expert boundary drift, then quantize to 4-bit GGUF using the Gated-DeltaNet protection laws in Experiment 2.

---

### Experiment 2 [Medium Effort — Immediate Quantization Upgrade]: Gated-DeltaNet Anatomical Protection Laws for `Tacita-SeqGPTQ`

Causal parent-patching (`FIELD_LOG.md` Open-Hood Microscope) and layer skip-KL X-rays (`depth_xray.json`) on Qwen3.5 / Qwen4 Gated-DeltaNet hybrids established three non-obvious sensitivity laws that apply directly to LocalCPA's `Tacita-SeqGPTQ` / GGUF quantization recipes (including `LocalCPA-Qwen3.5-9B`):

1. **Pin `DeltaNet.out_proj` (`ssm_out`) and `FullAttn.o_proj` (`attn_output`) to `Q6_K` / `Q8_0` (Never Aggressively Compress):**
   - Compressing `DN.out_proj` (`av7`) injected `20.8%–37.0%` layer error and immediately corrupted exact multi-digit numbers (`48291486 -> 4829486`) and file paths (`inventory/stock.csv -> inventory/stock`).
   - Compressing `DN.in_proj_z` (`DN_z_r192`, `av4–av9`) caused spurious *"your question seems garbled"* refusals (`0` occurrences whenever `DN.in_proj_z` was left raw in `av1–av3` and `av10–av11`).
   - Never regress `DN.out_proj` or `FullAttn.o_proj` weights onto MLP/MoE quantization drift (`beta_attn > 0` halved open-book copy accuracy `0.892 -> 0.400` in `U17B`).
2. **Allocate Higher Bit Budgets (`Q5_K` / `Q6_K`) to the `30%–50%` Depth "Write-Side Prefill Heart" + Super-Critical Layers:**
   - Write-vs-read causal patching proved that Turn-2 `<tool>` reading failures originate during **prefill state writing in `L12–19` (specifically `L14–19` in a 40L stack)**, *not* late-layer decoding.
   - In `depth_xray.json`, single-layer DeltaNet skip-KL varies by **>13×** across depth:
     - **Super-critical (protect at higher bits):** `L14 (KL = 2.078)`, `L25 (1.324)`, `L37 (1.067)`, `L18 (0.945)`, `L33 (0.814)`, `L22 (0.720)`.
     - **Lowest sensitivity (safe for `Q4` / aggressive compression):** `L32 (0.154)`, `L28 (0.176)`, `L34 (0.192)`, `L30 (0.218)`, `L20 (0.277)`, `L08 (0.325)`.
3. **Balanced Critical-Token Hessian Weighting (`1.5×–1.8×`):**
   - During `SeqGPTQ` Hessian accumulation $H = X D_w X^\top$, apply a `1.5×–1.8×` token weight to `<tool_call>`, `</tool_call>`, `</think>`, `<|im_end|>`, digits, and monetary/operator tokens on a balanced general + accounting calibration set so low-bit rounding preserves clean tool-call emission and `EOS` stopping.

---

### Experiment 3 [Low Effort — Immediate Eval & Prompt/SFT Diagnostic]: Audit the `fast` vs. `think` Tool-Accuracy Gap for `Self-Prior Hijack`

- **Observed LocalCPA Anomaly ([`benchmarks/README.md`](../benchmarks/README.md) §5):**
  - `LocalCPA-Qwen3-8B-v0.1` (`--with-tools`) scores **`94/100` in `fast` (`think=false`) mode** vs. **`82/100` in `think` mode** (`-12` points despite having identical deterministic tools).
  - Stock `Qwen3-8B` (`Q8_0`, `--with-tools`) shows the same drop: **`94/100` (`fast`) vs. `79/100` (`think`)**.
- **Hypothesis from `Cale_Experimentation` (`P1A_SelfPrior_Conflict` & `P1C_LongNum_8Digit`):**
  - When an 8B/quantized model performs rough mental arithmetic inside Turn-1 `<think>` *before* calling a tool (or after receiving a `<tool>` result), its self-generated number creates an induction/prior conflict that either skips tool invocation, overrides the Turn-2 `<tool>` return value, or transposes digits during final formatting.
- **Concrete Next Steps:**
  1. Inspect the 12 `think`-mode failures vs. `fast`-mode passes in `benchmarks/results/` on `calc_ab_100.py` and categorize them into: (a) `NeverCalledTool`, (b) `SelfPriorOverride` (tool returned right number, final prose reported `<think>` guess), or (c) `DigitCopyCorruption`.
  2. Add a fast deterministic 2×2 micro-gate (`SelfPrior_Conflict` + `ExactCent_10Digit_Copy`, zero LLM judge) to [`benchmarks/`](../benchmarks/README.md) before promoting any quantized GGUF checkpoint:
     - Inject a synthetic Turn-1 assistant `<think>` containing a plausible wrong mental estimate (`$14,250.00`) followed by a `<tool>` response returning the authoritative exact-cent value (`$18,742.63`), and assert 100% exact adoption of the `<tool>` figure.
  3. In companion-model SFT data and tool-enabled system prompts, train/instruct `<think>` blocks to plan *which* deterministic tool and parameters to call (and check `NEEDS_FACTS` thresholds) **without estimating numeric answers in-head first**.

---

## 4. Architectural & Release Guardrails Checklist

Every experiment above lives strictly in external model-training / quantization tooling or [`benchmarks/`](../benchmarks/README.md) — **never** inside `src/local_cpa/` core runtime dependencies:

- [ ] **Zero third-party core deps ([`AGENTS.md`](../AGENTS.md) §2.1):** Keep `pyproject.toml` pure Python stdlib; never add `torch`, `mlx`, `numpy`, or `scipy` to LocalCPA core.
- [ ] **100% stock `llama-server` compatibility:** Every exported `.gguf` must load and pass tool-calling smoke tests on LocalCPA's pinned `ggml-org/llama.cpp` binaries across macOS Apple Silicon (`Metal`), Windows x64 (`Vulkan` & `CPU`), and Linux.
- [ ] **Zero benchmark leakage:** Calibration, PCG refit, and recovery KD corpora must remain 100% disjoint from `red_team_30.py`, `calc_ab_100.py`, `smb_writeup_bench.py`, `accountant_life_30.py`, and blind `tax_bench.py`.
- [ ] **Joint manual review gate ([`AGENTS.md`](../AGENTS.md) §2.8):** After automated benchmark receipts pass, **stop and review interactively with the maintainer** across `$0.00` bank tie-outs, split-payee drafting, zero-jargon client chasers, `NEEDS_FACTS` abstentions, and sycophancy refusal before updating `MODEL_TIERS` in [`src/local_cpa/local_llm_runtime.py`](../src/local_cpa/local_llm_runtime.py).
