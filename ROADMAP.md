# Vigilant AI — Roadmap

Phase 1 (production-hardening for solo deployment + resume-quality codebase) is **complete on this branch**:

- Centralized env-driven config (`services/config.py`)
- Structured logging (`services/logger.py`) replacing 90+ `print()` calls
- Optional API-key auth + per-IP rate limiting (`api/deps.py`)
- Health probes (`/api/health/live`, `/api/health/ready`)
- Deadline wrappers on external SDKs (`services/timeouts.py`)
- OpenTelemetry tracing scaffolding (`services/tracing.py`)
- Backend Dockerfile + `.dockerignore`
- pytest test suite (76 tests, hypothesis property tests)
- vitest frontend tests
- GitHub Actions CI (ruff + mypy + pytest + npm)
- ARCHITECTURE.md + DEPLOYMENT.md docs

Below is what's intentionally **out of scope for Phase 1** and the reasoning. Each item has rough size + value notes so the next pull is grounded.

---

## Phase 2 — Multi-tenant SaaS (~4-6 weeks)

Goal: deploy this as a paid product to a single SOC, hospital, school, or small retail chain.

| Item | Why deferred | Effort | Impact |
|---|---|---|---|
| **Postgres + multi-tenant RLS** | SQLite is single-writer; per-tenant isolation needs a real RDBMS. pgvector replaces Cortex for v1 to halve infra footprint. | M-L | High |
| **OAuth + RBAC (Clerk or WorkOS)** | Hand-rolling SSO/SCIM is a multi-week sink. Clerk gives SAML on day 1; we add an `org_id` everywhere. | M | High |
| **S3 + presigned uploads** | Frontend posts directly to S3, backend never proxies 5 GB through Python. Fixes upload timeouts. | M | High |
| **Redis + RQ/Arq durable job queue** | Replace the in-memory `_jobs` dict so restarts don't lose work and we can scale beyond a single uvicorn process. | M | High |
| **Audit log table** | Required for HIPAA / CJIS / SOC 2. Append-only `audit_events` row on every view/export/rule-change. | S | High |
| **Per-tenant retention policies** | Nightly worker that deletes raw video after N days, retains events forever. Maps to GDPR Art. 5(1)(e). | M | High |
| **Alert workflow (ack / assign / SLA)** | Daily UI workhorse for an operator. States: new → ack → dispatched → resolved. | M | High |

---

## Phase 3 — Real-time ingest & rule engine (~6-10 weeks)

| Item | Why deferred | Effort | Impact |
|---|---|---|---|
| **RTSP/ONVIF camera ingest via MediaMTX** | MediaMTX gateway → 10s HLS segments → S3 → existing Modal pipeline. Avoids rewriting ingest. | L | High |
| **Lightweight on-prem agent for camera discovery** | Go binary that auto-discovers cameras via ONVIF and uplinks to our backend. | L | Med |
| **Edge motion gating (CPU YOLO-N)** | Pre-filter empty frames before uplink. Cuts Modal spend ~80 % for typical cams. | M | High |
| **Rule engine (CEL or JSON Logic)** | Customer rules like "alert C if person + after-hours + zone=vault". Per-event evaluation. | M | High |
| **Notification fan-out (Twilio/SendGrid/PagerDuty/Slack/webhooks)** | One alert → many channels with retry + dedup. Knock.app is a good buy-vs-build. | S-M | High |
| **Face + license-plate redaction** | RetinaFace + paddleOCR plate detection; gaussian-blur baked into share-safe MP4. | L | High |
| **Stripe metered billing** | $X/camera/month base + $Y/GPU-second overage from Modal usage records. | M | High |

---

## Phase 4 — ML depth & evaluation (~4-8 weeks, mostly research)

These pay off on a resume more than on a P&L. They are research-grade improvements that demonstrate ML systems chops.

| Item | Why deferred | Effort | Impact |
|---|---|---|---|
| **LoRA fine-tune Qwen2.5-VL on surveillance captions** | Domain-adapted VLM. Publishable: before/after on hold-out. Needs curated dataset (UCF-Crime). | L | High (research) |
| **Contrastive CLIP fine-tune on security clips** | Triplet loss with hard negatives. Report Recall@10 lift. | L | High (research) |
| **BEIR-style RAG eval harness** | 200 hand-labeled (query, relevant_event_ids) pairs; track nDCG@10 across changes. | M | High (engineering rigor) |
| **ColBERT-style late-interaction re-ranker** | Token-level scoring on top-50 candidates. p@5 lift demo. | L | Med (research) |
| **Active learning loop** | User thumbs-up/down → labeled dataset → quarterly fine-tune of CLIP head per tenant. | L | High (product moat) |
| **Knowledge-distilled tiny detector (YOLO11-L → YOLO11-N)** | Edge ML; report mAP-vs-latency Pareto curve. | M | Med |
| **Hallucination detector via dual-VLM disagreement** | Train a small classifier on Qwen-vs-Gemini caption differences → flag low-confidence captions. | M | High (research) |
| **Published benchmark on UCF-Crime + AVA-Kinetics** | Numbers in README — credible PhD-adjacent signal. | M | High (research) |

---

## Phase 5 — Performance & infra deep dive (~4-6 weeks)

| Item | Why deferred | Effort | Impact |
|---|---|---|---|
| **TensorRT + FlashAttention-3 for CLIP/YOLO** | Compile both models; publish latency table (PyTorch vs TRT vs ONNX). | M | Med (research) |
| **Custom CUDA kernel** | Fused L2-norm + dot-product for CLIP search, or a custom NMS variant. Hand-written, benchmarked vs cuBLAS. | L | Med (research) |
| **Continuous batching GPU server (vLLM-style)** | Custom request batcher in front of Modal for VLM calls. Throughput-vs-latency curves. | L | Med (research) |
| **Sharded VectorAI cluster** | 3-node consistent-hash sharding by `video_id`, with failover demo. | L | Med |
| **Modal cold-start eliminator** | Container memory snapshot for the warmed CLIP encoder. Document p50/p99 startup before/after. | M | Med |
| **Redpanda + Flink streaming ingest** | Replace batch upload with a frame-stream topology; windowed aggregation for live alerts. | XL | High (quant/HFT signal) |

---

## Phase 6 — Connectors & enterprise (~ongoing)

| Item | Why deferred | Effort | Impact |
|---|---|---|---|
| **Milestone / Genetec / Avigilon VMS connectors** | Read-only adapter pulling their event bus → our pipeline. Avoids rip-and-replace objection. Unlocks 6-figure deals. | XL | High |
| **SIEM (Splunk/Sentinel) outbound** | Push our alerts into customer SIEMs. | M | High (enterprise) |
| **SOC 2 Type 2 audit** | 6-12 months of audit-log retention + controls evidence. Required for most enterprise sales. | XL | High |
| **Helm chart + Terraform modules** | For customer self-hosted deployments. Provider-specific (EKS / GKE / AKS). | M-L | Med |

---

## Deferred fixes (cleanup pass — do this between Phases)

- Tighten `ruff` to include `UP` (pyupgrade) rules. About 350 mechanical fixes in pre-existing code.
- Tighten `mypy` to `disallow_untyped_defs = true` per module.
- Migrate `os.environ` reads in `services/gemini_synthesis.py` to go through `services.config.settings` for consistency.
- Document `workers/pipeline.py` taxonomy + scoring weights in ARCHITECTURE.md.
- Add property tests against `_validate_synthesis` for boundary ratios (29.99 % vs 30 %).
- Pre-commit hooks (`.pre-commit-config.yaml`) — ruff + mypy + check-yaml + end-of-file-fixer.
- Add `frontend/src/api.ts` retry + abort logic for network flakiness.
- Frontend e2e with Playwright on the upload → chat happy path.
