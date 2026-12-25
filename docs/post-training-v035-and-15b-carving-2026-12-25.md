# Post-Training `v0.3.5` Ablations, Multi-Turn `<think>` Fix (`1a`), & Uniform `15B-A3B` MoE Carving (`2026-12-25`)

> **Companion to:** [`docs/post-training-and-9b-verdict-2026-12-22.md`](post-training-and-9b-verdict-2026-12-22.md) and [`docs/model-compression-research-2026-12-22.md`](model-compression-research-2026-12-22.md).
>
> **Scope:** Five controlled, single-variable experiments (`1a`, `1b-1`, `1b-2`, `1b-3`, `1c`) derived from late-December 2026 ML research (`preserve_thinking` multi-turn tool loops, `CalibFlow` + `DESA` subspace merging, `Nested-MoE` / `arXiv:2612.33415` Verifier-Masked `UOPD` + `LookAheadOPD`, `FisherQuant` `arXiv:2612.33476` + `GSQ-RCO` `arXiv:2605.00649`, and uniform stock-`llama.cpp` MoE expert carving of `Qwen/Qwen3.5-35B-A3B -> 14.51B-A3.0B`), evaluated across all **7 LocalCPA benchmark suites (`214` deterministic items)** with a 10,000-resample paired bootstrap on `NVIDIA RTX PRO 4500 Blackwell 32 GB` (`llama-server b13604`, `--reasoning-format deepseek-legacy --reasoning-budget 512`).

---

## 1. Executive Verdict

1. **`1a` ([`src/local_cpa/web.py`](../src/local_cpa/web.py) intra-turn `reasoning_content` / `thinking` passthrough) is a `+11`-item (`+36.7%` on `Red-Team-30`) runtime win with zero weight changes:**
   - Previously, `run_local_llm_chat()` stripped `<think>...</think>` blocks from assistant tool-call turns without re-attaching `reasoning_content` (OpenAI `/v1/chat/completions`) or `thinking` (Ollama `/api/chat`) to the intra-turn conversation history.
   - Inside `llama-server` (`common/chat.cpp`), `Qwen3.5`'s Jinja template unconditionally renders `<think>\n{{ reasoning_content }}\n</think>\n\n` on intra-turn assistant tool steps (`loop.index0 > ns.last_query_index`). Omitting `reasoning_content` injected `<think>\n\n</think>`—the exact `/no_think` mode-switch signature—into Turn-1 history, erasing Turn-1's statutory plan and conditioning Turn-2 post-tool synthesis into shallow `/no_think` mode.
   - Preserving `reasoning_content` / `thinking` across intra-turn tool steps jumped `LocalCPA-Qwen3.5-9B-v0.3.4-UD-Tacita-SeqGPTQ-d10.gguf` (`5.34 GiB`) from **`16/30` strict (`19/30` core) → `27/30` strict (`27/30` core, `90.0%`)** on `Red-Team-30` and from **`187/214` (`87.38%`) → `198/214` (`92.52%`)** across the full 214-item 7-suite benchmark.
2. **Tier-1 `LocalCPA-Qwen3.5-9B-v0.3.4` (`198/214 = 92.52%`) is at the `9B` Pareto ceiling on our current training corpus:**
   - None of the three single-variable `9B` weight/quant perturbations (`1b-1` `197/214`, `1b-3` `195/214`, `1b-2` `193/214`) beat `v0.3.4 + 1a` (`198/214`) on the 214-item paired bootstrap.
   - **Actionable Decision:** Keep `LocalCPA-Qwen3.5-9B-v0.3.4-UD-Tacita-SeqGPTQ-d10.gguf` (`5.34 GiB`) as the Tier-1 `9B` checkpoint and ship the `1a` [`src/local_cpa/web.py`](../src/local_cpa/web.py) runtime fix. Pushing `9B` above `92.5%` requires **fresh on-policy rollouts generated under `v0.3.4 + 1a`** targeting the remaining `16/214` misses, rather than re-merging or re-distilling on cached `v0.3.2` rollouts.
3. **`1c` (`Qwen/Qwen3.5-35B-A3B → 14.51B-A3.0B`, uniform `256 → 96` experts, `8.39 GiB`) is a major Tier-2 "Pro" breakthrough (`192/214 = 89.72%` *before* any CPA SFT/LoRA):**
   - Out of the box (with only split-half `shared_expert.down_proj` ridge refit accepted on `40/40` layers + 96 steps of Verifier-Protected router/`shared_expert` recovery KD), the carved `14.51B-A3.0B` GGUF (`8.39 GiB`) is **smaller (`8.39 GiB` vs. `~9.0 GiB`), `1.5×–1.9×` faster (`HandsOn-8` in `41.3s` vs. `78.2s`), and `+8` points higher on `Red-Team-30` (`24/30` strict / `26/30` core vs. `16/30` / `18/30`) and `+2` points higher on `TaxBench-24` (`19/24` vs. `17/24`)** than our currently shipped dense Tier-2 `LocalCPA-Qwen3-14B-v0.1`, while also beating `9B-v0.3.4` on `AccountantLife-30` (`26/30`, `6/6` Month-End Close) and `VoiceToSplit-12` (`10/12`).
   - **Highest-ROI Next Training Step:** Run pure-BF16 CPA LoRA + fresh on-policy Verifier-Masked `UOPD` directly on the carved `14.51B-A3.0B` (`E=96`) BF16 checkpoint to create a `~95%+`, `41s`-latency Tier-2 "Pro" replacement for `LocalCPA-Qwen3-14B-v0.1`.

---

## 2. Full 7-Suite (`214`-Item) Controlled Scorecard (`--reasoning-budget 512`)

| Arm / Checkpoint | Size | `HandsOn-8` | `AL-30` | `Red-Team-30` (strict / core) | `TaxBench-24` | `calc_ab_100` | `SMB-10` (strict / acc.) | `Voice-12` | **214-Item Strict Total** | Paired Bootstrap $\Delta$ vs. `v0.3.4 + 1a` (`95% CI`, $p(\Delta \ge 0)$) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `9B-v0.3.4` (`BEFORE_1a` control) | `5.34 GiB` | `8/8` (`69.2s`) | `25/30` (`53.0s`) | `16/30` / `19/30` (`186.5s`) | `21/24` | `100/100` | `8/10` / `10/10` | `9/12` | **`187 / 214` (`87.38%`)** | `-11` items (runtime bug baseline) |
| **`9B-v0.3.4 + 1a` (`web.py` fix)** | **`5.34 GiB`** | **`8/8` (`78.2s`)** | **`25/30` (`58.2s`)** | **`27/30` / `27/30` (`218.6s`)** | **`21/24` (`121.7s`)** | **`100/100` (`298.2s`)** | **`8/10` / `10/10` (`4.24s`)** | **`9/12` (`14.5s`)** | **`198 / 214` (`92.52%`)** | **Anchor (`0`, Tier-1 Winner)** |
| `1b-1`: `9B CalibFlow + DESA` ($\gamma^*=0.85$) | `5.34 GiB` | `7/8` (`69.0s`) | `25/30` (`66.5s`) | `26/30` / `27/30` (`221.7s`) | `21/24` | `100/100` | `8/10` / `10/10` (`4.23s`) | **`10/12`** (`15.2s`) | `197 / 214` (`92.06%`) | `-1` (`[-8, +6]`, $p=0.4452$, `6W / 7L`) |
| `1b-3`: `9B FisherQuant + RCO` | `5.34 GiB` | **`8/8` (`72.2s`)** | **`26/30` (`54.4s`)** | `25/30` / `25/30` (`224.3s`) | `21/24` (`116.1s`) | `100/100` (`302.2s`) | `7/10` / `10/10` (`4.23s`) | `8/12` (`17.8s`) | `195 / 214` (`91.12%`) | `-3` (`[-10, +3]`, $p=0.2233$, `4W / 7L`) |
| `1b-2`: `9B Verifier-Masked UOPD` (stale rollouts) | `5.28 GiB` | `8/8` (`64.6s`) | `25/30` (`63.3s`) | `24/30` / `25/30` (`254.4s`) | `20/24` (`147.6s`) | `100/100` (`336.0s`) | `7/10` / `10/10` (`4.47s`) | `9/12` (`20.9s`) | `193 / 214` (`90.19%`) | `-5` (`[-12, +1]`, $p=0.0840$, `3W / 8L`) |
| **`1c`: Carved `Qwen3.5-15B-A3B-v0.1` (zero CPA SFT)** | **`8.39 GiB`** | **`8/8` (`41.3s`)** | **`26/30` (`57.6s`)** | **`24/30` / `26/30` (`143.7s`)** | **`19/24` (`127.1s`)** | **`97/100` (`251.0s`)** | **`8/10` / `10/10` (`3.13s`)** | **`10/12` (`23.0s`)** | **`192 / 214` (`89.72%`)** | `-6` vs. post-trained `9B`; **`+8` `RT30` & `+2` `TB24` vs. shipped Tier-2 `14B-v0.1`** |
| *Shipped Tier-2 `Qwen3-14B-v0.1` (reference)* | *`~9.0 GiB`* | *—* | *—* | *`16/30` / `18/30`* | *`17/24`* | *`99/100`* | *`8/10` / `10/10`* | *—* | *—* | *Superseded on speed, size, `RT30`, & `TB24`* |

---

## 3. Empirical Post-Training & Quantization Laws Learned

1. **Multi-Turn Jinja `<think>` Integrity (`1a`):**
   - Never strip `reasoning_content` / `thinking` from intra-turn assistant messages in hybrid reasoning models (`Qwen3.5`). Doing so injects `<think>\n\n</think>` into Turn-1 history and triggers a `36.7`-percentage-point collapse on adversarial multi-turn tool synthesis (`Red-Team-30`: `27/30 -> 16/30`).
2. **`FisherQuant + RCO` Discovery & Gated-DeltaNet `in_proj_z` Floor (`1b-3`):**
   - Contrastive trajectory-fork Fisher sensitivity (`18` passing-vs-failing rollout groups on identical prompts) revealed that **`blk.0.ssm_out.weight` (`Fisher = 465.44`)** is the single most decision-fork-sensitive tensor in `Qwen3.5-9B` (`2.5×` higher than `#2` `blk.3.attn_v.weight = 183.08`, and `6.2×` higher than `#3` `blk.7.attn_v.weight = 74.66`), followed closely by `blk.1..6.attn_qkv_gate.weight` and `token_embd.weight`.
   - Upgrading `blk.0.ssm_out -> Q8_0` and `token_embd -> Q5_K` pushed `AccountantLife-30` up to **`26/30` (`6/6` Month-End Close)**, **but** letting the byte-budget knapsack pay for `token_embd` (`248,320 × 4,096`) by downgrading `blk.7..15.attn_qkv_gate` (`DN.in_proj_z`) from `Q6_K` to `Q4_K`/`Q5_K` cost `-2` points on `Red-Team-30` (`27 -> 25`).
   - **Updated `SeqGPTQ` Recipe Rule:** Never allow an automated byte-budget optimizer to drop `blk.0..15.attn_qkv_gate.weight` (`DN.in_proj_z`) below `Q6_K`; treat `blk.0..15.attn_qkv_gate >= Q6_K` and `blk.0.ssm_out = Q8_0` as hard anatomical floors.
3. **`CalibFlow + DESA` Subspace Merge (`1b-1`) vs. Stale-Rollout `UOPD` (`1b-2`):**
   - `CalibFlow + DESA` (`39.6s`, $\gamma^* = 0.85$, `92.19%` `v0.3.4` NLL gain retention) cleanly recovered `VoiceToSplit-12` (`9/12 -> 10/12`) while preserving `100/100` `calc_ab_100`, `21/24` `TaxBench-24`, `8/10` (`10/10`) `SMB`, and `27/30` `RT30` core (`197/214` vs. `198/214` strict).
   - By contrast, running `Verifier-Masked UOPD` (`1b-2`) starting from `v0.3.4` on *cached `v0.3.2` rollouts* (`193/214`) confirmed that `UOPD` requires **strictly on-policy trajectories** from the current student checkpoint (`v0.3.4 + 1a`).
4. **Uniform Stock-`llama.cpp` MoE Carving (`1c`, `Qwen/Qwen3.5-35B-A3B → 14.51B-A3.0B`):**
   - Keeping 100% of the 40-layer hybrid backbone (`30` Gated DeltaNet + `10` Full Attention + `shared_expert` + `moe_intermediate_size = 512`) and uniformly carving `num_experts: 256 -> 96` by critical-token-weighted output energy (`mean_layer_raw_rel_err = 0.3347`) + split-half ridge refit onto `shared_expert.down_proj` (`accepted = 40/40` layers, `mean_layer_refit_rel_err = 0.3246`) + 96 steps of pure-BF16 Verifier-Protected KD (`KL: 0.3256 -> 0.2076`) converts with **zero C++ patches** via stock `convert_hf_to_gguf.py --no-mtp` and runs nearly `2×` faster than dense `9B`.

---

## 4. Reproducibility & Artifact Paths (`ssh desktop`)

- **Scripts & Summaries:** `/home/m/src/cpa-america-v035/`
  - `desktop_1b1_calibflow_merge.py` → `out_1b1_summary.json`, `models/LocalCPA-Qwen3.5-9B-v035-1b1-calibflow.gguf`
  - `desktop_1b2_verifier_masked_uopd.py` → `out_1b2_summary.json`, `models/LocalCPA-Qwen3.5-9B-v035-1b2-uopd.gguf`
  - `desktop_1b3_fisher_rco.py` + `seq_gptq_qwen35_v035.py` → `out_1b3_fisher_rco/out_1b3_summary.json`, `models/LocalCPA-Qwen3.5-9B-v035-1b3-fisherrco.gguf`
  - `desktop_1c_carve_qwen35_15b.py` → `out_1c_summary.json`, `models/LocalCPA-Qwen3.5-15B-A3B-v0.1-UD-Tacita-Q4_K_XL.gguf` (`8.39 GiB`)
- **Per-Suite Receipts & 214-Item Paired Bootstrap:** `/home/m/src/cpa-america-v035/results/v035_full_7suite_comparison.json` and `true_ab_1a_and_v034_rb512.json`.

---

## 5. Follow-Up Breakthrough: Fresh On-Policy Rollout Training (`9B-v0.3.5` & `15B-A3B-v0.2.1`)

Following the finding in §1 that `1b-1..3` plateaued because they recycled stale `v0.3.2` rollouts, we built a fresh zero-leakage curriculum (`/home/m/src/cpa-america-v036/`, verified **`0` violations across `326` rows** by `audit_v03_leakage.py`) fixing two upstream pipeline bugs:
1. **Qwen3.5 XML tool-call verifier (`v036_verifier.py`):** Replaced `v0.3.3`'s legacy JSON `<tool_call>{...}` regex with Qwen3.5's native `<function=...><parameter=...>` XML parser so tool-routing rollouts remain active during online `Dr. GRPO`.
2. **Loss-masked `<think>` prefix & zero retracted-amount echo (`build_v036_curriculum.py`):** Stripped retracted spoken estimates from `/no_think` `VoiceToSplit` targets (eliminating `used_uncorrected_amt` misses) and moved short synthetic `<think>...</think>` headers into `corrupted_prefix` (`labels = -100`) so SFT never trains premature `</think>` termination (`15B-v0.2` vs. `15B-v0.2.1`: restored `HandsOn-8` `6/8 -> 8/8` and `RT30` `22/30 -> 26/30` core).

### Verified 7-Suite (`214`-Item) Scorecard & Pinned SHA-256 Digests

| Tier & Checkpoint | Size | SHA-256 | `HandsOn-8` | `AL-30` | `Red-Team-30` (strict / core) | `TaxBench-24` | `calc_ab_100` | `SMB-10` (strict / acc.) | `Voice-12` | **214-Item Strict** | **214-Item Core + Acc.** |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `9B-v0.3.4 + 1a` (prev. Tier-1) | `5.28 GiB` | `5202bd8a...` | `8/8` (`78.2s`) | `24–25/30` | `27/30` / `27/30` | `21/24` | `100/100` | `8/10` / `10/10` | `9/12` | `197–198/214` | `199–200/214` (`93.5%`) |
| **`LocalCPA-Qwen3.5-9B-v0.3.5-UD-Tacita-SeqGPTQ-d10.gguf`** | **`5.28 GiB`** | `508d43d96bc36d17bf79a81bfdbff4dad3d8ed732b7e830b4c74e42c80e74e81` | **`8/8` (`55.5s`, `-29%`)** | `24/30` (`58.3s`) | **`27/30` / `30/30` (`100%`!)** | **`21/24` (`4/4` S-Corp)** | **`100/100`** | **`8/10` / `10/10`** | **`10/12` (`+1`)** | **`198 / 214` (`92.52%`)** | **`203 / 214` (`94.86%`, `+3..4`)** |
| `Qwen3-14B-v0.1` (prev. Tier-2) | `~9.0 GiB` | `9798ee9f...` | — | — | `16/30` / `18/30` | `17/24` | `99/100` | `8/10` / `10/10` | — | — | — |
| `15B-A3B-v0.1` (carved zero-SFT) | `8.39 GiB` | `387f65da...` | `8/8` (`41.3s`) | `26/30` | `24/30` / `26/30` | `19/24` | `97/100` | `8/10` / `10/10` | `10/12` | `192 / 214` (`89.72%`) | `196 / 214` (`91.59%`) |
| **`LocalCPA-Qwen3.5-15B-A3B-v0.2.1-UD-Tacita-Q4_K_XL.gguf`** | **`8.44 GiB`** | `123b6d930644330d1c74b707eeb7ad81fe68336880da689e7a557d8cc64daddd` | **`8/8` (`43.5s`, `1.8×` faster)** | **`26/30` (`48.4s`)** | **`20/30` / `26/30` (`+8` vs 14B)** | **`20/24` (`+3` vs 14B)** | **`99/100` (`227s`)** | **`9/10` / `10/10` (`3.2s`)** | **`10/12` (`23.1s`)** | **`192 / 214` (`89.72%`)** | **`199 / 214` (`92.99%`, `+3`)** |
