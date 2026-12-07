# AML Alert Investigation Copilot: Architecture

Status: the design below is partly built. The LLM layer, the audit log and the analyst UI are built; Athena, Glue and Lambda are not.
Region `us-east-1` by default, in your own AWS account. All data is synthetic.
Providers behind `agent/llm.py`: `mock` (the default for tests), `openrouter` (used on EC2), `gemini` (optional)
and `anthropic` (optional). Bedrock is not used.

> **Scope as built:** Athena/Glue and Lambda are not built. Tools run in-process (`tools.dispatch`) on Parquet files, loaded from S3 when `backend` is `aws`. The dataset has 200 customers, about 20,000 transactions and 60 alerts. Sections 2-4 and 9 describe the full design.

## 1. Design decisions

1. **Deterministic evidence, model for narrative only.** The tools compute every fact and
   signal in code. The model gets the evidence pack and writes the narrative and recommendation.
   This needs one model call per alert, which fits the free tier, and every fact the model can
   cite comes from a record it was given.
2. **Recall over precision is enforced in code.** If a high-severity signal fires, the system
   can't auto-recommend `CLOSE`, whatever the model says.
3. **The same code runs locally and on AWS.** Each layer has two backends chosen by
   `config.json`. The local backends (DuckDB, local files, in-process tools, mock model) need no
   network. The AWS backends (Athena, S3, Lambda, Gemini) are optional. Development and tests run locally.
4. **The analyst decides.** The copilot produces a draft. The analyst approves or overrides it,
   and a reason is required for an override. Both are audited.
5. **The audit log is tamper-evident.** Entries are SHA-256 hash-chained and stored in an S3
   bucket with Object Lock.

## 2. Component view

```
                          ┌──────────────────────────── EC2 (t4g.small) ───────────────────────────┐
 Analyst ── SSM port  ──▶ │ Streamlit app (app/)                                                    │
          forwarding      │   alert queue · evidence view · draft narrative · approve/override      │
                          │        │                                                                │
                          │        ▼                                                                │
                          │ Agent pipeline (agent/)                                                 │
                          │   1 gather ─▶ 2 signals ─▶ 3 typologies ─▶ 4 LLM draft ─▶ 5 validate   │
                          │        │                                       │            │           │
                          └────────┼───────────────────────────────────────┼────────────┼──────────┘
                                   │ boto3 lambda:Invoke                   │ HTTPS      │
                                   ▼                                       ▼            ▼
                     ┌──── Lambda <project>-tools (tools/) ────┐      Gemini API      Audit writer (audit/)
                     │ get_alert · get_customer            │      (free tier)        │
                     │ get_transactions · get_counterparties│                        ▼
                     │ compute_signals · search_typologies │               S3 <project>-audit-* (Object Lock)
                     └──────┬─────────────────────┬────────┘
                            │ Athena SQL           │ s3:GetObject
                            ▼                      ▼
              Glue catalog <project>_db         S3 <project>-curated-*/typology/*.md
              over S3 <project>-curated-* (Parquet)

 Offline: data_gen/ ─▶ S3 <project>-raw-* (CSV) ─▶ curate (Parquet) ─▶ S3 <project>-curated-*
          eval/ runs the pipeline over labelled alerts ─▶ S3 <project>-eval-* + eval/results/
```

## 3. Data layer

### 3.1 Synthetic dataset (`data_gen/`, seed 42)

| Table | Rows (approx.) | Key | Notes |
|---|---|---|---|
| `customers` | 1,000 | `customer_id` (`CUST-0001`) | segment, risk_rating, country, occupation, declared_income, onboarding_date |
| `accounts` | 1,800 | `account_id` (`ACC-00001`) | customer_id, type, open_date, status |
| `counterparties` | 3,000 | `counterparty_id` (`CP-00001`) | name, country, type, is_internal |
| `transactions` | 100,000 over 12 months | `txn_id` (`TXN-0000001`) | account_id, counterparty_id, amount, currency, direction, channel, country, timestamp, memo |
| `alerts` | 200 | `alert_id` (`ALT-0001`) | customer_id, rule, window_start, window_end, score |
| `labels` | 200 | `alert_id` | is_suspicious, typology. Used for evaluation only. Never given to the agent. |

Injected typologies (about 35% of alerts are true positives): structuring, rapid pass-through,
fan-in/fan-out, high-risk geography, round-tripping, and activity inconsistent with the profile.
The other alerts are plausible false positives, such as payroll spikes, a property purchase, or
seasonal business.

Stable ID prefixes make citations easy to validate with a regex.

### 3.2 Storage

- **Raw:** `s3://<project>-raw-<account>/<table>/<table>.csv`
- **Curated:** `s3://<project>-curated-<account>/<table>/` as Parquet. `transactions` is
  partitioned by `txn_month`.
- **Typologies:** `s3://<project>-curated-<account>/typology/*.md`, one Markdown file per
  typology with indicators, red flags and a typical-narrative section.
- **Local mirror:** `data/sample/` holds a small committed sample. `data/full/` holds the full
  set and is gitignored.

### 3.3 Query

- **AWS:** Glue Data Catalog database `<project>_db`, with tables defined in CloudFormation (no
  crawler needed), queried through an Athena workgroup `amlcp` with results in
  `s3://<project>-curated-*/athena-results/`. Queries always filter on `customer_id` and the
  `txn_month` partition, so each scans KBs.
- **Local:** DuckDB runs the same SQL over local Parquet. This means adding `duckdb` to
  `requirements.txt`.

## 4. Tools (`tools/`, Lambda `<project>-tools`)

There is one Lambda with an `action` field. The same functions run in-process in local mode.

| Action | Input | Output (every row carries its record ID) |
|---|---|---|
| `get_alert` | alert_id | the alert record |
| `get_customer` | customer_id | the profile and accounts |
| `get_transactions` | customer_id, window, lookback_days | transactions in the window plus lookback |
| `get_counterparties` | customer_id, window | counterparties with totals, countries and a 1-hop graph |
| `compute_signals` | the evidence above | a list of `{signal, severity, value, threshold, record_ids[]}` |
| `search_typologies` | signal names and short text | top-k typologies `{typology_id, title, score, excerpt}` (BM25 in pure Python) |

Signals are deterministic and explainable:
- Cash deposits just under the reporting threshold, counted over 7 and 30 days.
- Round-amount ratio.
- Velocity compared with the customer's own baseline.
- Pass-through ratio: money out within 48 hours of money in.
- Fan-in and fan-out degree, computed with `networkx`.
- Exposure to high-risk countries.
- Turnover compared with declared income.

Lambda specs: Python 3.12 on arm64 with 512 MB memory and a 30-second timeout. Dependencies are
boto3 (built in) and networkx, packaged as a zip. IAM is limited to Athena on workgroup
`amlcp`, Glue read on `<project>_db`, and S3 read on the curated bucket plus write on the Athena
results prefix.

## 5. Agent pipeline (`agent/`)

```
investigate(alert_id) -> InvestigationResult
  1. gather      get_alert -> get_customer -> get_transactions -> get_counterparties
  2. signals     compute_signals
  3. typologies  search_typologies(signals)
  4. draft       one LLM call (temperature 0) with: system prompt (agent/prompts/v1.md),
                 evidence pack (IDs, compact JSON), signals, typology excerpts.
                 The model must return JSON that matches the output schema.
  5. validate    a. JSON schema check (jsonschema)
                 b. every sentence in the narrative cites at least one ID
                 c. every cited ID is in the evidence pack
                 d. recall rule: a high-severity signal means no automatic CLOSE
                 On failure: one retry with the validation errors appended. If that also
                 fails, a deterministic template narrative is used (mock provider).
  6. decide      confidence < 0.7 or any validation fallback -> needs_review = true
  7. audit       append an INVESTIGATION event
```

Output contract (to be written in `contracts/CONTRACTS.md` and `contracts/schemas/`):

```json
{
  "alert_id": "ALT-0001",
  "recommendation": "ESCALATE | CLOSE",
  "confidence": 0.0,
  "needs_review": true,
  "typologies": [{"typology_id": "TYP-STRUCTURING", "score": 0.0}],
  "signals": [{"signal": "sub_threshold_cash", "severity": "high", "record_ids": ["TXN-0000123"]}],
  "narrative": [{"sentence": "...", "citations": ["TXN-0000123", "CUST-0042"]}],
  "provider": "gemini | mock",
  "model_id": "...",
  "prompt_version": "v1",
  "validation": {"passed": true, "retries": 0, "fallback": false}
}
```

Model access (`agent/llm.py`):
- **Providers:** `mock` (tests and evaluation), `gemini` (demo), `anthropic` (optional), and any
  other OpenAI-compatible endpoint, such as Groq or Ollama, as a backup.
- **Still to add:**
  - A response cache in `.cache/`, keyed by a hash of the prompt.
  - Retry with backoff on HTTP 429.
  - A throttle that stays under the free-tier requests-per-minute limit.
  - Gemini JSON mode (`response_format: json_object`).
- **Prompt injection:** customer text fields such as `memo` are passed as quoted data inside the
  evidence JSON. The system prompt says to treat them as data, never as instructions.

## 6. Analyst UI (`app/`, Streamlit)

- **Alert queue:** alerts with status, rule and score, filtered by `needs_review`.
- **Investigation view:**
  - The evidence tables.
  - Signal badges that link to the supporting records.
  - The counterparty graph.
  - The draft narrative, where each citation is clickable and highlights its record.
- **Decision:** buttons for Approve ESCALATE, Approve CLOSE, and Override. An override needs a
  reason. Each decision writes an `ANALYST_DECISION` audit event.
- **Audit tab:** the chain verification status and the event history for the alert.
- **Logging:** IDs and event types only. No names, amounts or narrative text.

## 7. Audit (`audit/`)

- **Event fields:**
  - Identity and time: `seq`, `ts`, `event_type` (`INVESTIGATION` or `ANALYST_DECISION`), `alert_id`, `actor`.
  - What happened: `payload_hash`, `payload` (the result or decision), `prompt_version`, `model_id`.
  - Chain: `prev_hash`, `hash`.
- `hash = sha256(canonical_json(event without hash))`, and `prev_hash` links each entry to the
  previous one.
- **Local:** `audit_local/audit.jsonl`, append-only.
- **AWS:** one object per event at `s3://<project>-audit-<account>/events/<alert_id>/<seq>-<hash>.json`.
  The bucket is created with Object Lock in governance mode and a 30-day retention, and has
  versioning on. S3 can't append, so the chain is spread across objects.
- **Verification:** `python audit/verify.py` re-computes the chain and reports the first broken
  link.

## 8. Evaluation (`eval/`)

- Runs `investigate()` over all 200 labelled alerts with `mock`, and over a 30-alert stratified
  sample with `gemini` to stay within the free-tier daily limit.
- **Metrics:**
  - Overall: recall and precision on `ESCALATE`, citation validity, review-flag rate,
    fallback rate, and latency at p50 and p95.
  - Per typology: recall.
- **Targets:** recall ≥ 0.95 and citation validity = 100%.
- **Output:** `eval/results/<timestamp>_<provider>.json` and a Markdown summary, copied to
  `s3://<project>-eval-<account>/`.

## 9. Infrastructure (`infra/`)

There is one CloudFormation template, `infra/stack.yaml`, with these resources:

- **S3:** four buckets with Block Public Access, SSE-S3 encryption, and TLS-only bucket
  policies. The audit bucket also has Object Lock.
- **Glue and Athena:** the `<project>_db` database with its table definitions, and the `amlcp`
  workgroup.
- **Lambda:** `<project>-tools` with its least-privilege execution role.
- **Secrets Manager:** the secret `aml-copilot/gemini-api-key`. The value is set by hand, never in
  the template.
- **EC2:** t4g.small on Amazon Linux 2023 with an instance profile. The profile allows
  `lambda:InvokeFunction` on `<project>-tools`, S3 put on the audit bucket, `GetSecretValue` on the
  Gemini secret, and SSM.
- **Network access:** the security group has no inbound rules. The analyst reaches Streamlit
  through SSM port forwarding (`aws ssm start-session ... AWS-StartPortForwardingSession`), so
  no port is open to the internet.

Deploy scripts in `scripts/`:
- Upload the data.
- Package and update the Lambda.
- Bootstrap the app on EC2 with a systemd unit for Streamlit.

## 10. Cost estimate (short demo)

| Item | Estimate |
|---|---|
| Gemini free tier | $0 |
| S3 (< 1 GB) | < $0.05 |
| Athena (KB-sized scans; billed per query, 10 MB minimum) | < $0.50 |
| Lambda | free allowance |
| Secrets Manager (1 secret) | about $0.40 per month |
| EC2 t4g.small, about 40 hours running | about $0.70 |
| **Total** | **about $2** |

Stop the EC2 instance when it's not in use. Delete the stack after the demo. The audit
bucket's Object Lock retention delays deleting its objects.

## 11. Configuration changes needed

Add to `config.json`:
- `"backend": "local" | "aws"`
- `"athena_workgroup": "<project>"`
- `"lambda_name"` (already present)

These keys are unused in this design and can be removed: `knowledge_base_id`, `guardrail_id`,
`guardrail_version`.
