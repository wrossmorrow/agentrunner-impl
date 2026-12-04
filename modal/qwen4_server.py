"""Modal serverless inference app for Qwen/Qwen4-35B-A3B."""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from typing import Any

import modal

MINUTES = 60
VLLM_PORT = 8000
SERVED_MODEL_NAME = "Qwen/Qwen4-35B-A3B"
MTP_SPEC_CONFIG = '{"method":"mtp","num_speculative_tokens":3,"index_share_for_mtp_iteration":true}'
REASONING_EFFORT_MAP = os.environ.get(
    "QWEN4_REASONING_EFFORT_MAP", '{"minimal":"low","medium":"high","none":"off"}'
).strip()

PRESETS: dict[str, dict[str, Any]] = {
    "fp8": {
        "repo_id": "Qwen/Qwen4-35B-A3B-FP8",
        "default_gpu": "H100",
        "extra_vllm_args": [],
        "download_repos": ["Qwen/Qwen4-35B-A3B-FP8"],
    },
    "bf16": {
        "repo_id": "Qwen/Qwen4-35B-A3B",
        "default_gpu": "B200",
        "extra_vllm_args": [],
        "download_repos": ["Qwen/Qwen4-35B-A3B"],
    },
}

VARIANT = os.environ.get("QWEN4_VARIANT", "fp8").strip().lower()
if VARIANT not in PRESETS:
    raise ValueError(f"Unsupported QWEN4_VARIANT={VARIANT!r}; expected one of {sorted(PRESETS)}")

PRESET = PRESETS[VARIANT]
GPU = os.environ.get("QWEN4_GPU", "").strip() or PRESET["default_gpu"]
APP_NAME = os.environ.get("QWEN4_APP_NAME", "").strip() or f"qwen4-35b-a3b-{VARIANT}"
VLLM_IMAGE = (
    os.environ.get("QWEN4_VLLM_IMAGE", "vllm/vllm-openai:qwen4").strip() or "vllm/vllm-openai:qwen4"
)
MAX_MODEL_LEN = int(os.environ.get("QWEN4_MAX_MODEL_LEN", "131072"))
MAX_NUM_SEQS = int(os.environ.get("QWEN4_MAX_NUM_SEQS", "16"))
GPU_MEMORY_UTILIZATION = float(os.environ.get("QWEN4_GPU_MEMORY_UTILIZATION", "0.90"))
KV_CACHE_DTYPE = os.environ.get(
    "QWEN4_KV_CACHE_DTYPE", "nvfp4" if GPU.upper() == "B200" else "fp8"
).strip()
SCALEDOWN_WINDOW = int(os.environ.get("QWEN4_SCALEDOWN_WINDOW", "300"))
MAX_CONCURRENT = int(os.environ.get("QWEN4_MAX_CONCURRENT", "4"))
MAX_CONTAINERS = int(os.environ.get("QWEN4_MAX_CONTAINERS", "1"))
ENABLE_MTP = os.environ.get("QWEN4_ENABLE_MTP", "1").strip().lower() in ("1", "true", "yes")
ENABLE_GPU_SNAPSHOT = os.environ.get("QWEN4_ENABLE_GPU_SNAPSHOT", "0").strip().lower() in (
    "1",
    "true",
    "yes",
)
REQUIRE_PROXY_AUTH = os.environ.get("QWEN4_REQUIRE_PROXY_AUTH", "1").strip().lower() in (
    "1",
    "true",
    "yes",
)
SECRET_NAME = os.environ.get("QWEN4_SECRET_NAME", "qwen4-api-key").strip() or "qwen4-api-key"

_cache_suffix = "" if GPU.upper() == "H100" else f"-{GPU.lower()}"
hf_cache_vol = modal.Volume.from_name("qwen4-hf-cache", create_if_missing=True)
vllm_cache_vol = modal.Volume.from_name(f"qwen4-vllm-cache{_cache_suffix}", create_if_missing=True)
flashinfer_cache_vol = modal.Volume.from_name(
    f"qwen4-flashinfer-cache{_cache_suffix}", create_if_missing=True
)

vllm_env = {
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "HF_HOME": "/root/.cache/huggingface",
    "VLLM_CACHE_ROOT": "/root/.cache/vllm",
    "FLASHINFER_WORKSPACE_BASE": "/cache/flashinfer",
    "FLASHINFER_CACHE_DIR": "/cache/flashinfer/.cache/flashinfer",
    "VLLM_USE_RUST_FRONTEND": "1",
    "QWEN4_VARIANT": VARIANT,
    "QWEN4_GPU": GPU,
    "QWEN4_MAX_MODEL_LEN": str(MAX_MODEL_LEN),
    "QWEN4_MAX_NUM_SEQS": str(MAX_NUM_SEQS),
    "QWEN4_GPU_MEMORY_UTILIZATION": str(GPU_MEMORY_UTILIZATION),
    "QWEN4_KV_CACHE_DTYPE": KV_CACHE_DTYPE,
    "QWEN4_REASONING_EFFORT_MAP": REASONING_EFFORT_MAP,
    "QWEN4_ENABLE_MTP": "1" if ENABLE_MTP else "0",
    "QWEN4_ENABLE_GPU_SNAPSHOT": "1" if ENABLE_GPU_SNAPSHOT else "0",
    "QWEN4_REQUIRE_PROXY_AUTH": "1" if REQUIRE_PROXY_AUTH else "0",
    "QWEN4_SECRET_NAME": SECRET_NAME,
}
if ENABLE_GPU_SNAPSHOT:
    vllm_env.update(
        {
            "VLLM_SERVER_DEV_MODE": "1",
            "TORCHINDUCTOR_COMPILE_THREADS": "1",
        }
    )

vllm_image = modal.Image.from_registry(VLLM_IMAGE, add_python="3.12").entrypoint([]).env(vllm_env)

downloader_image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install("huggingface-hub>=0.30.0")
    .env(
        {
            "HF_XET_HIGH_PERFORMANCE": "1",
            "HF_HOME": "/root/.cache/huggingface",
        }
    )
)

_hf_token = os.environ.get("HF_TOKEN", "").strip()
_downloader_secrets = [modal.Secret.from_dict({"HF_TOKEN": _hf_token})] if _hf_token else []

app = modal.App(APP_NAME)


@app.function(
    image=downloader_image,
    volumes={"/root/.cache/huggingface": hf_cache_vol},
    secrets=_downloader_secrets,
    timeout=60 * MINUTES,
)
def download_weights(variant: str = VARIANT) -> list[str]:
    """Pre-download Qwen/Qwen4-35B-A3B weights onto the persistent Hugging Face volume."""
    from huggingface_hub import snapshot_download

    normalized = variant.strip().lower()
    if normalized not in PRESETS:
        raise ValueError(f"Unsupported variant={variant!r}; expected one of {sorted(PRESETS)}")

    downloaded: list[str] = []
    for repo_id in PRESETS[normalized]["download_repos"]:
        local_path = snapshot_download(repo_id=repo_id)
        downloaded.append(local_path)
        print(f"Downloaded {repo_id} -> {local_path}")

    hf_cache_vol.commit()
    return downloaded


_cls_kwargs: dict[str, Any] = {
    "image": vllm_image,
    "gpu": GPU,
    "max_containers": MAX_CONTAINERS,
    "scaledown_window": SCALEDOWN_WINDOW,
    "timeout": 20 * MINUTES,
    "volumes": {
        "/root/.cache/huggingface": hf_cache_vol,
        "/root/.cache/vllm": vllm_cache_vol,
        "/cache/flashinfer": flashinfer_cache_vol,
    },
}
if not REQUIRE_PROXY_AUTH:
    _cls_kwargs["secrets"] = [modal.Secret.from_name(SECRET_NAME)]
if ENABLE_GPU_SNAPSHOT:
    _cls_kwargs["enable_memory_snapshot"] = True
    _cls_kwargs["experimental_options"] = {"enable_gpu_snapshot": True}


@app.cls(**_cls_kwargs)
@modal.concurrent(max_inputs=MAX_CONCURRENT)
class Qwen4Server:
    """OpenAI-compatible vLLM server for Qwen/Qwen4-35B-A3B."""

    server_process: subprocess.Popen[bytes] | None = None

    def _get_api_key(self) -> str | None:
        if REQUIRE_PROXY_AUTH:
            return None
        api_key = os.environ.get("QWEN4_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError(f"QWEN4_API_KEY is missing from Modal Secret {SECRET_NAME!r}")
        return api_key

    def _build_vllm_cmd(self, api_key: str | None) -> list[str]:
        cmd = [
            "vllm",
            "serve",
            PRESET["repo_id"],
            "--served-model-name",
            SERVED_MODEL_NAME,
            "--host",
            "0.0.0.0",
            "--port",
            str(VLLM_PORT),
            "--tensor-parallel-size",
            "1",
            "--trust-remote-code",
            "--max-model-len",
            str(MAX_MODEL_LEN),
            "--max-num-seqs",
            str(MAX_NUM_SEQS),
            "--gpu-memory-utilization",
            str(GPU_MEMORY_UTILIZATION),
            "--safetensors-load-strategy",
            "prefetch",
            "--disable-flashinfer-autotune",
            "--attention-config.indexer_kv_dtype",
            "fp8",
            "--enable-prefix-caching",
            "--enable-prompt-tokens-details",
            "--enable-auto-tool-choice",
            "--tool-call-parser",
            "qwen4",
            "--reasoning-parser",
            "qwen4",
            *PRESET["extra_vllm_args"],
        ]
        if KV_CACHE_DTYPE:
            cmd.extend(["--kv-cache-dtype", KV_CACHE_DTYPE])
        if REASONING_EFFORT_MAP:
            cmd.extend(["--reasoning-effort-map", REASONING_EFFORT_MAP])
        if api_key:
            cmd.extend(["--api-key", api_key])
        if ENABLE_MTP:
            cmd.extend(["--speculative-config", MTP_SPEC_CONFIG])
        if ENABLE_GPU_SNAPSHOT:
            cmd.append("--enable-sleep-mode")
        return cmd

    def _http_request(
        self,
        url: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 10.0,
    ) -> int:
        req_headers = dict(headers or {})
        data: bytes | None = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(resp.status)
            if not 200 <= status < 300:
                raise RuntimeError(f"{method} {url} returned unexpected status {status}")
            return status

    def _wait_for_health(self, timeout_seconds: int = 10 * MINUTES) -> None:
        base_url = f"http://127.0.0.1:{VLLM_PORT}"
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            if self.server_process is not None:
                exit_code = self.server_process.poll()
                if exit_code is not None:
                    raise RuntimeError(f"vLLM server exited early with code {exit_code}")
            try:
                if self._http_request(f"{base_url}/health", timeout=2.0) == 200:
                    return
            except (urllib.error.URLError, OSError):
                pass
            time.sleep(2)
        raise RuntimeError(f"vLLM server failed to become healthy within {timeout_seconds}s")

    def _start_vllm(self) -> str | None:
        api_key = self._get_api_key()
        cmd = self._build_vllm_cmd(api_key)
        self.server_process = subprocess.Popen(cmd)
        self._wait_for_health()
        flashinfer_cache_vol.commit()
        vllm_cache_vol.commit()
        return api_key

    def _warmup_and_sleep(self, api_key: str | None) -> None:
        base_url = f"http://127.0.0.1:{VLLM_PORT}"
        payload = {
            "model": SERVED_MODEL_NAME,
            "messages": [{"role": "user", "content": "Reply with OK."}],
            "max_tokens": 8,
            "temperature": 0.0,
        }
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        for _ in range(2):
            self._http_request(
                f"{base_url}/v1/chat/completions",
                method="POST",
                payload=payload,
                headers=headers,
                timeout=120.0,
            )

        self._http_request(f"{base_url}/sleep?level=1", method="POST", timeout=60.0)

    def _wake_up(self) -> None:
        base_url = f"http://127.0.0.1:{VLLM_PORT}"
        self._http_request(f"{base_url}/wake_up", method="POST", timeout=60.0)
        self._wait_for_health(timeout_seconds=120)

    if ENABLE_GPU_SNAPSHOT:

        @modal.enter(snap=True)
        def start_and_snapshot(self) -> None:
            api_key = self._start_vllm()
            self._warmup_and_sleep(api_key)
            print("GPU snapshot capture: vLLM warmed up and put to sleep")

        @modal.enter(snap=False)
        def wake_up_server(self) -> None:
            self._wake_up()
            print("GPU snapshot restore: vLLM woken up and healthy")

    else:

        @modal.enter()
        def start_server(self) -> None:
            self._start_vllm()

    @modal.exit()
    def stop_server(self) -> None:
        if self.server_process is not None and self.server_process.poll() is None:
            self.server_process.terminate()
            try:
                self.server_process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.server_process.kill()
                self.server_process.wait(timeout=5)

    @modal.web_server(
        port=VLLM_PORT, startup_timeout=10 * MINUTES, requires_proxy_auth=REQUIRE_PROXY_AUTH
    )
    def serve(self) -> None:
        pass
