# Model Cost Calibration Methodology

This document describes how we derive effective per-1M-token rates (`input`, `output`, `cache_read`) for `session-hub` (`#settings` → **Cost Rates**) from actual billing invoices and Envoy AI Gateway token telemetry.

Pay-per-token APIs (Vertex AI, Modal Model APIs) have list prices, while **self-deployed GPU endpoints on Modal** bill by GPU-second — including cold starts and keep-warm idle windows. Converting GPU-second spend into effective per-token rates lets `session-hub` attribute real dollar costs to tasks, PRs, and releases without a live billing API integration.

---

## 1. Data Sources

1. **Actual Spend (Modal billing export):** Daily per-app cost CSV covering the target window (`Object ID, Description, Environment, Interval Start, Cost`).
2. **Token Telemetry (MotherDuck `k8s_agent_usage.main.token_usage`):** Populated by `usage-sink` from Envoy AI Gateway Access Log Service (ALS) with `model`, `upstream_host`, `prompt_tokens`, `completion_tokens`, and `cached_tokens`.

### Window & Route Alignment Rules
- **Match overlapping dates only:** Exclude billing days before `usage-sink` was deployed (e.g., `2026-11-25`–`2026-11-26` predated logging start on `2026-11-27 20:05 UTC`).
- **Disambiguate `modelNameOverride` routes:** When two backends share an upstream model name in `platform/agent-router/manifests/routes.yaml` (for example, `modal/Qwen4-35B-A3B` rewrites to `Qwen/Qwen4-35B-A3B`), split them in MotherDuck by `upstream_host` (or date/region) before matching against Modal app spend.

---

## 2. Token Accounting & the `cached_tokens = 0` Pitfall

In Envoy AI Gateway / OpenAI-compatible responses from vLLM/SGLang:

```text
prompt_tokens + completion_tokens == total_tokens
uncached_input = prompt_tokens - cached_tokens
```

**Critical calibration rule:** Always solve rates against the **actually logged** `(uncached_input, completion_tokens, cached_tokens)` stored in `session-hub` and MotherDuck — *not* an assumed cache-hit rate.

- Agent workloads typically hit **88%–96% prompt cache**.
- If an older model deployment did not report `cached_tokens` (`cached_tokens = 0`), `session-hub` stores 100% of its prompt tokens in `input`.
- Pricing a `cached_tokens = 0` model with an uncached-only rate (computed assuming 90%+ cache hits) overstates its historical cost by **4×–5×**.
- **Fix:** Calibrate legacy uncached-reporting model IDs (e.g., `thinkingmachines/Inkling-2-Mini`, early `Qwen/Qwen3.8-27B`, `RecursiveSI/flint`) separately from cache-reporting model IDs (e.g., `harness-hub/*-pi-adapted`).

---

## 3. Solving `(input, output, cache_read)` from a Single Dollar Total

GPU-second billing gives one scalar cost $C$ per backend over the window, whereas `#settings` takes three rates: $(r_{\text{in}}, r_{\text{out}}, r_{\text{cache}})$ in USD per 1M tokens.

To preserve realistic relative cost weighting across sessions (decode-heavy vs. cache-heavy) while guaranteeing that aggregate estimated cost equals actual spend $C$, we fix a vLLM/SGLang compute-weight prior:

- $w_{\text{in}} = 1.0$ (uncached prefill)
- $w_{\text{out}} = 4.0$ (autoregressive decode)
- $w_{\text{cache}} = 0.1$ (KV-cache hit)

Define input-equivalent token volume (in millions):

$$U = \frac{T_{\text{uncached}} + 4\,T_{\text{out}} + 0.1\,T_{\text{cached}}}{10^6}$$

Then solve for the base input rate and derive the other two:

$$r_{\text{in}} = \frac{C}{U}, \qquad r_{\text{out}} = 4\,r_{\text{in}}, \qquad r_{\text{cache}} = 0.1\,r_{\text{in}}$$

By construction, plugging $(r_{\text{in}}, r_{\text{out}}, r_{\text{cache}})$ into `session-hub` reproduces the exact invoice total $C$ over the calibration window (absorbing cold-start and keep-warm idle overhead proportionally into the effective token rates).

---

## 4. MotherDuck Queries

### Per-Model Token Summary
```sql
SELECT
  model,
  COUNT(*) AS reqs,
  MIN(timestamp) AS first_ts,
  MAX(timestamp) AS last_ts,
  SUM(COALESCE(prompt_tokens, 0)) AS prompt_tokens,
  SUM(COALESCE(completion_tokens, 0)) AS completion_tokens,
  SUM(COALESCE(cached_tokens, 0)) AS cached_tokens,
  SUM(COALESCE(total_tokens, 0)) AS total_tokens,
  COUNT(*) FILTER (WHERE COALESCE(cached_tokens, 0) > 0) AS reqs_with_cache,
  ROUND(
    100.0 * SUM(COALESCE(cached_tokens, 0))
    / NULLIF(SUM(COALESCE(prompt_tokens, 0)) FILTER (WHERE COALESCE(cached_tokens, 0) > 0), 0),
    1
  ) AS observed_cache_pct
FROM k8s_agent_usage.main.token_usage
WHERE timestamp >= TIMESTAMP '2026-11-25 00:00:00'
  AND timestamp < TIMESTAMP '2026-12-25 00:00:00'
GROUP BY model
ORDER BY prompt_tokens DESC;
```

### Splitting Shared `modelNameOverride` Backends
```sql
SELECT
  upstream_host,
  MIN(timestamp) AS first_ts,
  MAX(timestamp) AS last_ts,
  COUNT(*) AS reqs,
  SUM(COALESCE(prompt_tokens, 0)) AS prompt_tokens,
  SUM(COALESCE(completion_tokens, 0)) AS completion_tokens,
  SUM(COALESCE(cached_tokens, 0)) AS cached_tokens
FROM k8s_agent_usage.main.token_usage
WHERE model = 'Qwen/Qwen4-35B-A3B'
  AND timestamp >= TIMESTAMP '2026-12-04 00:00:00'
  AND timestamp < TIMESTAMP '2026-12-25 00:00:00'
GROUP BY upstream_host
ORDER BY first_ts;
```

---

## 5. Calibrated Snapshot (`2026-11-27` – `2026-12-24`)

All rates are USD per 1M tokens (`4×` output / `0.1×` cache-read prior for Modal backends; Vertex AI Global list rates for Gemini).

| Model ID | Backend Kind | Window Spend | Cache Logged | Input | Output | Cache Read | Blended / 1M |
|---|---|---:|---:|---:|---:|---:|---:|
| `thinkingmachines/Inkling-2-Mini` | Self-deployed GPU | $192.67 | 0% | $0.39 | $1.54 | $0.039 | $0.40 |
| `harness-hub/Inkling-2-Mini-pi-adapted` | Self-deployed GPU | $288.85 | 86% | $2.50 | $10.00 | $0.25 | $0.70 |
| `Qwen/Qwen4-35B-A3B` | Self-deployed GPU | $150.38 | 94% | $2.87 | $11.50 | $0.29 | $0.65 |
| `Qwen/Qwen3.8-27B` | Self-deployed GPU | $39.54 | 18% | $1.15 | $4.58 | $0.11 | $1.02 |
| `harness-hub/Qwen3.8-27B-pi-adapted` | Self-deployed GPU | $63.08 | 88% | $3.18 | $12.72 | $0.32 | $1.03 |
| `RecursiveSI/flint` *(137 reqs)* | Self-deployed GPU | $3.67 | 0% | $0.93 | $3.72 | $0.093 | $1.07 |
| `modal/inkling-2-small` | Modal API | $113.29 | 96% | $0.29 | $1.14 | $0.029 | $0.053 |
| `modal/Qwen4-35B-A3B` | Modal API | $20.20 | 93% | $0.055 | $0.22 | $0.0055 | $0.012 |
| `modal/Qwen3.8-2.4T-A95B` | Modal API | $0.49 | 91% | $2.00 | $8.00 | $0.20 | $0.54 |
| `gemini-4-neon` | Vertex AI Global | — | — | $3.00 | $15.00 | $0.15 | — |
| `gemini-3.8-flash` *(thru Dec 31, 2026)* | Vertex AI Global | — | — | $0.75 | $3.75 | $0.075 | — |
| `gemini-3.8-flash` *(Jan 1, 2027+)* | Vertex AI Global | — | — | $1.50 | $7.50 | $0.15 | — |

**Key takeaway:** Moving bursty agent traffic from self-deployed Modal GPUs to pay-per-token Modal APIs reduced effective blended token cost by **~10×** on Inkling (`$0.54` → `$0.053`/1M) and **~54×** on Qwen4-35B-A3B (`$0.65` → `$0.012`/1M), largely by eliminating keep-warm idle GPU billing.

---

## 6. Known Gaps vs. Total Cloud Bill

Even with calibrated LLM rates, `session-hub` estimates only cover **marginal per-session tokens and measured pod CPU/memory**. Remaining differences vs. GCP/Modal billing pages come from:

1. **GKE Autopilot requests vs. measured CPU:** Autopilot bills requested `vCPU`/`GiB` over pod wall time (including LLM-wait and `idlePauseSeconds`), whereas the hub prices measured CPU-seconds and peak memory.
2. **Always-on KTLO platform floor:** Persistent control-plane pods (`session-hub`, Postgres, `agent-router`, `egress-gate`/`proctor`, `mcp-gateway`, `test-proof`, `usage-sink`, `bazel-remote`, ARC, Infisical), Load Balancers, Cloud NAT, persistent disks, and the NFS cache VM.
3. **Non-session traffic:** Self-hosted CI runners (`ick-ci`, `gar-ci`) and non-session LLM calls (e.g., Slackifier summaries).
