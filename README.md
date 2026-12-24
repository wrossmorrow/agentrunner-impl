# github-agent-runner implementation

Scale-to-zero cloud deployment of [`github-agent-runner`](https://github.com/wrossmorrow/github-agent-runner) and [`interactive-coding-kubernetes` (`k8s-agents`)](https://github.com/wrossmorrow/interactive-coding-kubernetes) on **GKE Autopilot** (CPU-only) backed by serverless **Modal** GPUs, **Modal Model APIs** (`modal/Qwen4-35B-A3B`, `modal/inkling-2-small`, `modal/Qwen3.8-2.4T-A95B`), and **GCP Vertex AI** (`^gemini-.*`, including `gemini-3.8-flash` and `gemini-4-neon`), fronted by **Envoy Gateway + Agent Router (Envoy AI Gateway)**, **CloudNativePG Postgres**, **EGR-01 `egress-gate` + `egress-proctor`**, **`agentrunner-mcp-gateway`**, **`bazel-remote` + NFSv4 build caches**, **cert-manager + GitHub OAuth (`oauth2-proxy`)**, and **Infisical**.

Basically dogfooding for [`github-agent-runner`](https://github.com/wrossmorrow/github-agent-runner) and `k8s-agents`: automated PR review, issue authoring, release notes drafting, Slack-driven planning (`/plan`, `/audit`, `!submit`, `!solve`, `!fix`, `!close`), interactive browser-accessible coding sessions, GitOps CD for `k8s-agents`, and isolated self-hosted CI runners.

See [docs/inference-and-scaling.md](docs/inference-and-scaling.md) for measured cold-start / GPU snapshot benchmarks, failover trade-offs, and a personal vs. N-person engineering team cost & architecture comparison.

```text
Browser (https://sessions.wrossmorrow.org) & Slack (#ick via Socket Mode)
  └──> public-ingress: Envoy Gateway (LoadBalancer + cert-manager TLS + /internal,/mcp 403 deny)
         └──> oauth2-proxy (GitHub OAuth) ──> session-system:
                ├── session-hub (2× --role=web, :8787 UI/WS/SSE, :8788 /internal/*, /mcp, /healthz)
                ├── session-hub-ingestor (1× --role=ingestor, GitHub webhooks, board cache, Slack bot + LLM Slackifier)
                ├── session-hub-db-1 (CloudNativePG Postgres: sessions, tasks, board cache, hub_events, deployments)
                └── interactive-sessions: ephemeral pi sandbox pods (egress-gated + gh-broker)

GitHub Actions (PR / Issue / Release / CI / CD) ──(outbound poll)──> GKE Autopilot (CPU-only, scale-to-zero)
  ├── arc-systems: ARC v2 controller + 50m/64Mi listeners
  ├── agentrunner-system: agentrunner-controller (Helm OCI + RBAC delegator + AgenticRunnerGitHubApp verifier)
  ├── agentrunner-egress: agentrunner-egress-proctor (dynamic EgressGrant RPC approvals)
  ├── egress-gate: EGR-01 mTLS egress gateway + cert-manager CA
  ├── mcp-gateway: agentrunner-mcp-gateway (projectedToken ToolGrant auth) ──> config-validator-mcp
  ├── build-cache: bazel-remote (30Gi RWO SSD, GOCACHEPROG HTTP CAS/AC) + NFSv4 VM (GOMODCACHE)
  ├── test-proof: agentrunner-test-proof (DSSE test-execution claims & GitHub OIDC notary)
  ├── usage-sink: Agent Router ALS usage sink
  ├── infisical-operator-system: Infisical Secrets Operator
  ├── ai-gateway: Envoy Gateway v1.10 + Agent Router v1.3 (ClusterIP)
  │     ├──> Modal Serverless GPUs (B200: flint, Inkling-2-Mini; H100: Qwen3.8-27B, Qwen4-35B-A3B)
  │     ├──> Modal Model APIs (pay-per-token: modal/Qwen4-35B-A3B, modal/inkling-2-small, modal/Qwen3.8-2.4T-A95B)
  │     └──> GCP Vertex AI (Workload Identity ADC: ^gemini-.*)
  ├── actions-runners: 18 AgenticRunnerDeployments across 6 repos (review / author / release)
  ├── ci-runners: isolated self-hosted CI runners (ick-ci, bazel-remote + NFS GOMODCACHE)
  └── deploy-runners: least-privilege GitOps deploy runner (agentrunner-impl-deploy-k8s-agents)
```

---

## Repository Layout

```text
.
├── .github/workflows/
│   ├── ci.yaml                                 # Runs modal, terraform, platform, and runner manifest checks
│   ├── bump-k8s-agents.yaml                    # repository_dispatch -> auto-opens k8s-agents version bump PRs
│   └── deploy-k8s-agents.yaml                  # CD on main -> helm upgrade, /healthz verify, /internal/deployments ingest
├── README.md
├── docs/
│   └── inference-and-scaling.md                # Cold-start data, failover trade-offs, personal vs. 100-person scale
├── justfile                                    # modal, terraform, platform, runners, bump/upgrade-{agentrunner,k8s-agents}
├── modal/
│   ├── justfile                                # sync, check, auth, flint/inkling/qwen download/deploy/smoke-test/logs/stop
│   ├── pyproject.toml                          # uv project + ruff/mypy config
│   ├── flint_server.py                         # Configurable BF16/NVFP4 vLLM server on Modal (B200)
│   ├── inkling_server.py                       # ThinkingMachines Inkling-2-Mini + DSpark + pi-adapted LoRA vLLM server (B200)
│   ├── qwen_server.py                          # Qwen/Qwen3.8-27B (FP8/BF16 + MTP + pi-adapted LoRA) vLLM server (H100)
│   └── smoke_test.py                           # Auth, cold-start, tool-calling, and warm latency check
├── terraform/
│   ├── justfile                                # fmt, validate, check, init, plan, apply, destroy, kubeconfig
│   ├── backend.tf / backend.hcl.example        # GCS remote state
│   ├── variables.tf / terraform.tfvars.example # Cluster, CIDRs, optional authorized_networks & billing budget
│   ├── main.tf                                 # VPC, Cloud Router + Cloud NAT, GKE Autopilot, static public ingress IP
│   ├── nfs.tf                                  # Internal NFSv4 VM for shared GOMODCACHE (TCP 2049 only)
│   ├── iam.tf                                  # Least-privilege node SA, Agent Router Vertex IAM, session-hub GCS IAM, budget
│   └── outputs.tf                              # Cluster info, sessions bucket, NFS IP, public_ingress_ip, gcloud get-credentials
├── platform/
│   ├── justfile                                # check, infisical-*, arc-install, agentrunner-install, proctor-install, egress-gate-install, mcp-gateway-install, build-cache-install, ci-runners-install, deploy-runner-install, k8s-agents-{install,upgrade}, gateway-*, cnpg-install, cert-manager-install, ingress-apply, sync, status
│   ├── arc/values.yaml                         # ARC v2 gha-runner-scale-set-controller values
│   ├── agentrunner/values.yaml                 # agentrunner-controller values (ghcr.io/wrossmorrow/agentrunner-github-auth:0.16.0, ghBroker, egress-gate, proctor)
│   ├── envoyegress-proctor/values.yaml         # agentrunner-egress-proctor Helm values (EgressGrant RPC server)
│   ├── egress-gate/values.yaml                 # EGR-01 mTLS egress gateway Helm values
│   ├── mcp-gateway/                            # agentrunner-mcp-gateway (projectedToken ToolGrant routing)
│   ├── test-proof/                             # agentrunner-test-proof (DSSE test-execution claims & GitHub OIDC notary)
│   ├── config-validator-mcp/                   # Read-only config validator MCP server (gatewayIngress -> mcp-gateway)
│   ├── usage-sink/values.yaml                  # Agent Router ALS usage-sink Helm values
│   ├── cnpg/values.yaml                        # CloudNativePG operator values
│   ├── build-cache/manifests/
│   │   ├── namespace.yaml                      # build-cache namespace
│   │   └── bazel-remote.yaml                   # bazel-remote StatefulSet (30Gi RWO, unauth reads + Basic auth writes, air-gapped NetworkPolicy)
│   ├── ci-runners/manifests/                   # Isolated ARC v2 CI pool (ick-ci: agentrunner-golang + bazel-remote + NFS GOMODCACHE)
│   ├── deploy-runner/manifests/                # Scoped ARC v2 GitOps deploy runner (deploy-runners, zero cluster RBAC)
│   ├── infisical/
│   │   ├── values.yaml                         # infisical-helm-charts/secrets-operator values
│   │   └── manifests/                          # InfisicalConnection, InfisicalAuth, and InfisicalStaticSecrets for ai-gateway, build-cache, config-validator-mcp, session-hub (webhook, signing-key, slack-bot, deployment-ingest, mcp, sink, oauth), interactive-sessions, usage-sink
│   ├── ingress/
│   │   ├── cert-manager-values.yaml            # cert-manager Helm values (Gateway API + GKE Autopilot leaderElection namespace)
│   │   └── manifests/                          # public-ingress namespace, Let's Encrypt ClusterIssuer, Envoy Gateway, oauth2-proxy
│   ├── k8s-agents/
│   │   ├── values.yaml                         # k8s-agents Helm values (split web+ingestor, Postgres, Slack bot + gemini-3.8-flash Slackifier, auto-resume, autoRerun, deployWatch, gh-broker, idlePauseSeconds: 300)
│   │   └── manifests/
│   │       ├── namespaces.yaml                 # session-system + interactive-sessions namespaces
│   │       ├── postgres.yaml                   # CloudNativePG Cluster (session-hub-db) + TCP 5432 NetworkPolicy (web + ingestor)
│   │       └── sandbox-egress.yaml             # Sandbox egress NetworkPolicy (session-hub :8788 + ai-gateway + egress-gate)
│   └── agent-router/
│       ├── envoy-gateway-values.yaml           # Extension manager hook (:1063) + GatewayNamespace deploy mode
│       ├── ai-gateway-values.yaml              # Agent Router controller resources
│       └── manifests/                          # Gateway, {flint,inkling,qwen,qwen4,modal-api,vertex} backends, routes, SecurityPolicy
└── runners/
    ├── justfile                                # check, apply-{secrets,policy,toolchains,mcps,caches,apps,deployments}, apply, status
    ├── namespace.yaml                          # actions-runners namespace
    ├── secrets.yaml                            # InfisicalStaticSecrets for ARC, review/release/author bot apps, run-auth-token, and per-repo gateway tokens
    ├── apps/github-apps.yaml                   # AgenticRunnerGitHubApp CRs (review/release/author) with daily live permission verification
    ├── caches/build-cache.yaml                 # NFSv4 PV/PVC + AgenticRunnerBuildCache (bazel-remote GOCACHEPROG)
    ├── mcps/
    │   ├── session-history.yaml                # Per-repo AgenticRunnerMCPServer definitions -> session-hub:8788/mcp
    │   └── config-validator.yaml               # projectedToken MCPServer -> agentrunner-mcp-gateway
    ├── policy/
    │   ├── org-review-policy.yaml              # ConfigMap (00-base.md): review/JSON verdict rules, anti-NFS-grep, warning discipline
    │   ├── org-author-policy.yaml              # ConfigMap (05-org-policy.md): write-branch rules, sibling propagation, safe fixtures
    │   └── release-notes-policy.yaml           # ConfigMap (00-base.md): read-only release-notes drafting
    ├── toolchains/
    │   ├── go-1.26.yaml                        # AgenticRunnerToolchain (agentrunner-golang:1.26-0.16.0)
    │   ├── java-17.yaml                        # AgenticRunnerToolchain (agentrunner-java:17-0.13.0)
    │   └── rust-1.99.yaml                      # AgenticRunnerToolchain (agentrunner-rust:1.99-0.13.0)
    └── deployments/
        ├── agentrunner-envoyegress.yaml        # review, release, author for wrossmorrow/agentrunner-envoyegress
        ├── envoy-extproc-sdk-go.yaml           # review, release, author for wrossmorrow/envoy-extproc-sdk-go
        ├── envoy-extproc-sdk-java.yaml         # review, release, author for wrossmorrow/envoy-extproc-sdk-java
        ├── envoy-extproc-sdk-rust.yaml         # review, release, author for wrossmorrow/envoy-extproc-sdk-rust
        ├── github-agent-runner.yaml            # review, release, author for wrossmorrow/github-agent-runner
        └── interactive-coding-kubernetes.yaml  # review, release, author for wrossmorrow/interactive-coding-kubernetes
```

---

## Prerequisites

Install local tools:
- `just`, `uv`, `terraform` (`>= 1.9`), `helm`, `kubectl`
- `gcloud` + `gke-gcloud-auth-plugin`

Local ignored env files (never committed):
- **`modal/.env`**: `HF_TOKEN`, `FLINT_API_KEY`, `FLINT_VLLM_URL`, `INKLING_API_KEY`, `INKLING_VLLM_URL`, `QWEN_API_KEY`, `QWEN_VLLM_URL`
- **`.env`** (repo root): `INFISICAL_CLIENT_ID`, `INFISICAL_CLIENT_SECRET`
- **`terraform/backend.hcl`** & **`terraform/terraform.tfvars`**: copied from `*.example`

### Infisical Secret Layout (`prod` environment)

Create a Machine Identity (Universal Auth, read-only `Viewer` role on your Infisical project) and populate these folders in `prod`:

| Infisical Path | Keys | Synced K8s Secret |
| :--- | :--- | :--- |
| `/ai-gateway` | `FLINT_API_KEY`, `INKLING_API_KEY`, `QWEN_API_KEY`, `QWEN4_API_KEY`, `MODAL_API_KEY` | `ai-gateway/*-modal-api-key`, `ai-gateway/modal-api-proxy-token` |
| `/actions-runners/arc-github-auth` | `github_app_id`, `github_app_installation_id`, `github_app_private_key` | `actions-runners/arc-github-auth`, `ci-runners/arc-github-auth`, `deploy-runners/arc-github-auth` |
| `/actions-runners/review-bot-app-key` | `github_app_id`, `github_app_installation_id`, `private-key.pem` | `actions-runners/review-bot-app-key` |
| `/actions-runners/release-bot-app` | `github_app_id`, `github_app_installation_id`, `private-key.pem` | `actions-runners/release-bot-app` |
| `/actions-runners/author-bot-app` | `github_app_id`, `github_app_installation_id`, `private-key.pem` | `actions-runners/author-bot-app` |
| `/actions-runners/agent-gateway-token` | `token`, `interactive_sessions`, per-repo keys (`github_agent_runner`, `interactive_coding_kubernetes`, `envoy_extproc_sdk_{go,java,rust}`, `agentrunner_envoyegress`) | `actions-runners/agent-gateway-token*`, `interactive-sessions/agent-gateway-token`, `session-system/agent-gateway-token`, `ai-gateway/agent-router-clients` |
| `/actions-runners/run-auth-token` | `token` | `actions-runners/agentrunner-run-auth-token` |
| `/actions-runners/build-cache` | `htpasswd`, `token` | `build-cache/bazel-remote-htpasswd`, `actions-runners/build-cache-write-token` |
| `/config-validator-mcp` | `token` | `mcp-gateway/config-validator-mcp-token`, `config-validator-mcp/config-validator-mcp-token` |
| `/session-sink` | `token` | `session-system/session-sink-token`, `actions-runners/session-sink-token` |
| `/session-hub/session-history-mcp` | per-repo MCP bearer tokens | `session-system/session-history-mcp-tokens` (`mcp-tokens.json`), `actions-runners/session-history-mcp-*` |
| `/session-hub/oauth` | `client_id`, `client_secret`, `cookie_secret` | `public-ingress/oauth2-proxy-github` |
| `/session-hub/github-webhook` | `secret` | `session-system/session-hub-github-webhook` |
| `/session-hub/signing-key` | `signing-key` | `session-system/session-hub-token-signing-key` |
| `/session-hub/slack-bot` | `bot-token`, `app-token` | `session-system/session-hub-slack-bot` |
| `/session-hub/internal-dispatch` | `token` | `session-system/session-hub-internal-dispatch` |
| `/session-hub/deployment-ingest` | `token` | `session-system/deployment-ingest-token`, `deploy-runners/deployment-ingest-token` |
| `/interactive-github-app` | `private-key.pem` | `interactive-sessions/interactive-github-app`, `session-system/interactive-github-app` |
| `/test-proof` | `signing_key` | `test-proof/test-proof-signing-key` (`signing-key`, base64 Ed25519 seed) |
| `/usage-sink` | `token` | `ai-gateway/usage-sink-token`, `usage-sink/usage-sink-token` |

---

## Deployment Walkthrough

### 1. Phase 1: Serverless Models on Modal

```sh
just modal sync
just modal auth

# RecursiveSI/flint (B200)
just modal flint-secret
just modal flint-download bf16
just modal flint-deploy bf16
just modal flint-smoke-test

# thinkingmachines/Inkling-2-Mini + DSpark (B200)
just modal inkling-secret
just modal inkling-download
just modal inkling-deploy B200 1
just modal inkling-smoke-test

# Qwen/Qwen3.8-27B + MTP (H100, fp8 default)
just modal qwen-secret
just modal qwen-download
just modal qwen-deploy fp8 H100 1
just modal qwen-smoke-test
```

Local code checks:
```sh
just modal check
```

### 2. Phase 2: GKE Autopilot & NFSv4 Cache VM via Terraform

```sh
gcloud auth login
gcloud auth application-default login
gcloud config set project <PROJECT_ID>
gcloud auth application-default set-quota-project <PROJECT_ID>
gcloud services enable cloudresourcemanager.googleapis.com --project <PROJECT_ID>

cp terraform/backend.hcl.example terraform/backend.hcl
cp terraform/terraform.tfvars.example terraform/terraform.tfvars

just terraform check
just terraform init -backend-config=backend.hcl
just terraform plan
just terraform apply
just terraform kubeconfig
```

### 3. Phase 3: Platform Controllers, Security Stack, Build Cache & Agent Router

```sh
just platform check
just platform infisical-install
just platform infisical-auth
just platform infisical-apply
just platform sync
just platform proctor-install
just platform egress-gate-install
just platform mcp-gateway-install
just platform test-proof-install
just platform config-validator-install
just platform usage-sink-install
just platform build-cache-install
just platform ci-runners-install
just platform deploy-runner-install
just platform status
```

### 4. Phase 4: Runner Toolchains, GitHub Apps, Build Cache & Deployments

```sh
just runners check
just runners apply
just runners status
```

To bump `agentrunner` or `k8s-agents` chart + image versions and roll out an upgrade:

```sh
just bump-agentrunner 0.13.0       # update files and run platform/runners checks only
just upgrade-agentrunner 0.13.0    # bump, helm upgrade controller + add-ons + ci-runners, apply toolchains

just bump-k8s-agents 0.0.98        # update platform/justfile + platform/k8s-agents/values.yaml and check
just upgrade-k8s-agents 0.0.98     # bump and helm upgrade session-hub (or let deploy-k8s-agents.yaml CD handle it)
```

### 5. Phase 5: Interactive Sessions (`k8s-agents`), Postgres & Public Ingress

`session-hub` runs in split-role mode (`2× --role=web` + `1× --role=ingestor`) backed by CloudNativePG Postgres (`session-hub-db`), served publicly at `https://sessions.wrossmorrow.org` via Envoy `Gateway` + `cert-manager` (Let's Encrypt HTTP-01) + GitHub OAuth (`oauth2-proxy`), with internal endpoints (`/internal/*`, `/mcp`, `/healthz`, `/readyz`) split onto port `8788`:

1. **DNS & Static IP**: Point an `A` record (`sessions.wrossmorrow.org`) at `just terraform outputs` → `public_ingress_ip`, and ensure `platform/ingress/manifests/gateway.yaml` sets `envoyService.loadBalancerIP` to that IP.
2. **GitHub OAuth App**: Register an OAuth App with Homepage `https://sessions.wrossmorrow.org` and Callback URI `https://sessions.wrossmorrow.org/oauth2/callback`. Store `client_id`, `client_secret`, and a 32-byte base64url `cookie_secret` in Infisical under `/session-hub/oauth`.
3. **Install & Apply**:

```sh
just platform cert-manager-install
just platform cnpg-install
just platform infisical-apply
just platform ingress-apply
just platform k8s-agents-install

kubectl get gateway,certificate,svc,pods -n public-ingress
kubectl get pods,cluster -n session-system
```

To tail Agent Router telemetry (`client_id`, `github_repo`, `github_pr`, `github_run_id`, `upstream_protocol`, token counts, and TTFT/ITL) during a run:

```sh
kubectl get pods -n ai-gateway -l gateway.envoyproxy.io/owning-gateway-name=agent-router -o name | xargs -I{} kubectl logs -n ai-gateway {} -c envoy -f
```

---

## Operational Notes & Gotchas

- **Build caching (`bazel-remote` + NFSv4)**:
  - Go build artifacts (`GOCACHEPROG`) go to in-cluster `bazel-remote` (`30Gi` RWO SSD, `--allow_unauthenticated_reads`, Basic-auth writes via Envoy `:10001` on `-author` pods), keeping `GOCACHE` and `GOLANGCI_LINT_CACHE` pod-local to avoid NFSv4 small-file lock storms.
  - Shared `GOMODCACHE` lives on the internal NFSv4 VM (`nocto,actimeo=300`), mounted into both `actions-runners` and `ci-runners` (`ick-ci`, running as UID `1000` to match `agentrunner-golang`).
- **`AgenticRunnerGitHubApp` & RBAC delegation**:
  - `runners/apps/github-apps.yaml` declares the `review`, `release`, and `author` GitHub Apps with `verify.enabled: true` (daily ephemeral `/usr/local/bin/github-app-check` Jobs verifying live GitHub permissions against each intent's least-privilege matrix).
  - `agentrunner-controller` (`>= 0.12.3`) holds zero `secrets: [get, list]` on its own `ClusterRole` and impersonates a namespace-scoped `*-rbac-delegator` SA exclusively when reconciling `*-arc-manager` Roles.
- **`session-hub` split-role topology & Slack integration**:
  - `session-hub` (`2× --role=web`) serves UI/WS/SSE, spawns interactive sandboxes, and handles `/internal/*` + `/mcp`. `session-hub-ingestor` (`1× --role=ingestor`) owns GitHub webhooks, PR board sweeps, Slack Bot Token threading, Socket Mode commands (`/plan`, `/audit`, `!submit`, `!solve`, `!fix`, `!close`), auto-resume (`SESSION_SLACK_AUTO_RESUME=true`), and the `gemini-3.8-flash` Slackifier (`SLACK_LLM_*`).
  - `platform/k8s-agents/manifests/postgres.yaml` explicitly admits both `session-hub` and `session-hub-ingestor` on TCP `5432`.
- **Automated GitOps CD for `k8s-agents`**:
  - Releases on `interactive-coding-kubernetes` trigger `.github/workflows/bump-k8s-agents.yaml` (`repository_dispatch`), which opens a bump PR; merging to `main` runs `.github/workflows/deploy-k8s-agents.yaml` on the scoped `deploy-runners` pool (zero cluster-scoped RBAC), upgrades Helm, verifies `/healthz` with retries, and posts deployment status to `POST /internal/deployments`.
- **GKE Autopilot & Gateway API CRDs**:
  - Autopilot pre-manages Standard-channel Gateway API CRDs (`kube-addon-manager`) and rejects experimental routes. `platform/justfile` installs Envoy Gateway CRDs with `crds.gatewayAPI.enabled=false` via server-side apply and installs `gateway-helm` with `--skip-crds`.
  - `cert-manager` sets `global.leaderElection.namespace: cert-manager` (Autopilot blocks non-system `Lease` objects in `kube-system`).
  - ARC v2 listeners are pinned to `50m` CPU / `64Mi` RAM (`minRunners: 0`) for minimal idle footprint.
- **Envoy `ext_proc`, HTTP/2, keepalives & inbound auth**:
  - `ext_proc` buffers request JSON bodies (`32Mi`) to prevent `413` / `504` on large multi-turn prompts; route timeouts are `180s` with upstream HTTP/2 PING keepalives (`15s`) and retries on `reset`, `connect-failure`, `502`, `503`.
  - Vertex AI (`^gemini-.*`) authenticates via GKE Workload Identity ADC (`roles/aiplatform.user`), requiring zero static GCP keys.
- **Modal GPU tiers & cold-start snapshots**:
  - `flint` and `Inkling-2-Mini` require Blackwell (`B200` / `sm100`); `Qwen/Qwen3.8-27B` runs on `H100` with `--max-num-seqs 16` for hybrid Mamba state blocks.
  - With `enable_gpu_snapshot`, `Inkling-2-Mini` (`~24 GiB`) drops from `~350s` uncached to **`13.7s`–`24s`** on snapshot restore. Pay-per-token **Modal Model APIs** (`modal/Qwen4-35B-A3B`, etc.) eliminate cold-start wait entirely for default planner/author workloads.
