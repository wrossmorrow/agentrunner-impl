# Future Modal Inference Ideas

## Pi-Adapted Harness LoRA Adapters

Two rank-32 PEFT LoRA adapters from `harness-hub` are trained via AsyncGRPO specifically for the `pi` coding agent harness (the harness used by our ARC runners and interactive sessions):

- **Inkling-2-Mini:** https://huggingface.co/harness-hub/Inkling-2-Mini-pi-adapted
  - Base model: `thinkingmachines/Inkling-2-Mini`
  - Trained for `reasoning_effort: high` (sibling `-preview` targets `none`).
  - Reported gains: ~22–33% fewer tool calls and ~38–40% fewer output tokens per task.
- **Qwen3.8-27B:** https://huggingface.co/harness-hub/Qwen3.8-27B-pi-adapted
  - Base model: `Qwen/Qwen3.8-27B`
  - Trained with `enable_thinking: false` (~4.5x fewer tokens vs. max-effort base); sibling `harness-hub/Qwen3.8-27B-think-pi-adapted` keeps thinking enabled.

### Serving Approach (Shared Container, No Extra GPUs)

Because both are small LoRA adapters (`r=32`), vLLM can serve the base model and its `-pi-adapted` alias from the **same** Modal container using `--enable-lora --max-lora-rank 32 --lora-modules ...`.

1. **Modal (`modal/inkling_server.py`, `modal/qwen_server.py`):**
   - Pre-download the adapter onto `hf_cache_vol` in `download_weights()` (required because the serving containers run with `HF_HUB_OFFLINE=1`).
   - For `Inkling-2-Mini-pi-adapted`, the vLLM-compatible files live under the `vllm/` subdirectory in the HF repo (`snapshot_download(..., allow_patterns="vllm/*")` and pass `<local_dir>/vllm` to `--lora-modules`).
   - Add an env toggle (e.g. `INKLING_ENABLE_PI_LORA=1`, `QWEN_ENABLE_PI_LORA=1`) that passes:
     ```text
     --enable-lora
     --max-lora-rank 32
     --lora-modules harness-hub/Inkling-2-Mini-pi-adapted=<local_path>/vllm
     ```
2. **Envoy AI Gateway (`platform/agent-router/manifests/routes.yaml`):**
   - Add `x-ai-eg-model` match rules routing `harness-hub/Inkling-2-Mini-pi-adapted` → `inkling-modal` and `harness-hub/Qwen3.8-27B-pi-adapted` → `qwen-modal`.
   - No new Modal apps, secrets, or backends required; allows per-deployment A/B testing in `runners/deployments/*.yaml` and `session-model-catalog`.

### Open Compatibility Checks Before Enabling

- **LoRA + Speculative Decoding:** Verify whether vLLM supports `--enable-lora` alongside `--speculative-config` (`dspark` in `inkling_server.py`, `mtp` in `qwen_server.py`) on our current vLLM images. If not, gate or disable `ENABLE_DSPARK` / `ENABLE_MTP` when LoRA is enabled and compare end-to-end task wall time (fewer turns/tokens vs. spec-decode tok/s).
- **Inkling reasoning effort:** Model card sets `--default-chat-template-kwargs '{"reasoning_effort": "high"}'`; confirm how that interacts with requests targeting the base model on the same container.
- **Qwen FP8 vs. BF16:** Model card serves `Qwen/Qwen3.8-27B` (BF16) with `--language-model-only --mamba-cache-mode align --tool-call-parser qwen3_xml --default-chat-template-kwargs '{"enable_thinking": false}'`. Test whether vLLM loads the BF16 LoRA cleanly on `QWEN_VARIANT=fp8` (`Qwen/Qwen3.8-27B-FP8`) and whether `harness-hub/Qwen3.8-27B-think-pi-adapted` is a better fit if we want thinking enabled server-wide.
