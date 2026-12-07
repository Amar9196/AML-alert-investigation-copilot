# AML Alert Investigation Copilot

An assistant that investigates anti-money-laundering (AML) alerts: it gathers the evidence, computes
red-flag signals, drafts a cited narrative and recommends ESCALATE or CLOSE, while the analyst
decides and every step goes into a hash-chained audit log.

**This is a demonstration. All data is synthetic. It is not for production AML decisions.**

**To run it, follow [docs/SETUP.md](docs/SETUP.md)**: a step-by-step guide for a local run (no cloud
account, no API key) and for a deployment to your own AWS account.

Licence: [MIT](LICENSE).

## Overview

A bank's transaction monitoring system raises anti-money-laundering (AML) alerts, such as
structuring, rapid movement of funds, or transfers to high-risk countries. For each alert an
analyst pulls the customer's profile, transactions and counterparties, compares the activity with
known laundering typologies, and writes a disposition: close it as a false positive, or escalate it
for a Suspicious Activity Report. Most alerts are false positives, but each one still takes time,
and missing a true positive costs far more than reviewing a false one.

For one alert, the copilot:

1. Gathers the evidence: the alert, the customer profile and accounts, the transactions in the
   alert window plus a 90-day lookback, and the counterparties.
2. Computes red-flag signals in code and matches them against a library of six AML typologies.
3. Drafts a narrative in which every sentence cites record IDs from that evidence.
4. Recommends `ESCALATE` or `CLOSE` with a confidence score.
5. Leaves the decision to the analyst, and records the investigation and the decision in a
   tamper-evident audit log.

Principles:

- **Cite everything.** Every narrative sentence cites record IDs such as `TXN-0015587` or
  `CUST-0082`, and every cited ID must be in the evidence the copilot gathered. A draft that breaks
  this is retried once, then replaced by a deterministic template draft.
- **Recall over precision.** If any signal has high severity, the copilot can't recommend `CLOSE`.
  The recommendation is forced to `ESCALATE`, whatever the model says.
- **The analyst decides.** The copilot only recommends. The analyst approves or overrides, and an
  override needs a reason. A result is flagged "needs review" when its confidence is below
  `confidence_threshold` (0.7), when the template fallback was used, or when the recall rule
  overrode the model, or when a medium or high adverse media signal fired (`ADVERSE_MEDIA_REVIEW`).
- **Immutable audit log.** Every investigation and every decision is appended to a SHA-256
  hash-chained log. Changing any line breaks the chain, and the verifier reports where.
- **Synthetic data only.** All customers, transactions and alerts are generated. Customer and
  counterparty names are removed before the evidence reaches a model, and logs carry IDs, step
  names, counts and timings only.

The problem statement is in [docs/PROBLEM_STATEMENT.md](docs/PROBLEM_STATEMENT.md).

## Architecture

```
Streamlit UI (app/) ── Investigate ──▶ investigate()  (agent/pipeline.py)
    ▲      │                             1. tools/               alert, customer, transactions, counterparties,
    │      │                                                     signals, typology hits
    │      │                             2. agent/prompt.py      evidence pack without names, prompt v2
    │      │                             3. agent/llm.py         mock | openrouter | gemini | anthropic
    │      │                             4. agent/validator.py   citations, one retry, template fallback,
    │      │                                                     recall rule, review flags
    │      │ ANALYST_DECISION                    │ INVESTIGATION
    │      ▼                                     ▼
    └── reads ── audit log (audit/): audit_local/audit.jsonl, copied to the S3 audit bucket when backend is aws
```

1. The analyst picks an alert in the queue and presses Investigate.
2. `investigate()` calls the six tools in order: `get_alert`, `get_customer`, `get_transactions`,
   `get_counterparties`, `compute_signals`, `search_typologies`.
3. It builds the evidence pack without names (signal transactions first, at most 150
   transactions) and sends it to the model inside `<evidence>` tags marked as untrusted data.
4. The validator checks the draft. A failing draft gets one retry with the errors appended, then
   the template draft replaces it. The recall rule and the review flags are applied last.
5. The result is appended to the audit log as an INVESTIGATION event. The UI shows the latest one,
   and the analyst's approval or override is appended as an ANALYST_DECISION event that carries the
   hash of the result it decides on.

| Component | Code | What it does |
|---|---|---|
| Tools | `tools/` | Six deterministic actions over the Parquet tables and the typology files in `typology/`. They compute every signal (sub-threshold cash, velocity, pass-through, fan-in/fan-out, high-risk countries, income mismatch, round amounts) and rank typologies with BM25. They run in-process through `tools.dispatch`. |
| Tool client | `agent/tool_client.py` | Checks every tool response against the contracts. `LocalTools` (the default) calls the tools; `StubTools` serves the contract samples for ALT-0001 only. |
| Agent pipeline | `agent/pipeline.py` | `investigate(alert_id, config)`: calls the tools in order, builds the evidence pack and prompt, gets and validates a draft, applies the recall rule and review flags, checks the `InvestigationResult` schema, and appends the result to the audit log. Model problems never raise. |
| LLM providers | `agent/llm.py` | `mock` (a deterministic template draft), `openrouter` and `gemini` (OpenAI-compatible APIs), and `anthropic`. Retries HTTP 429, 5xx and network errors (3 attempts in total), spaces requests by the provider's `rpm`, requests JSON output from the OpenAI-compatible APIs, and caches replies in `.cache/llm/`. |
| Validator | `agent/validator.py` | Parses the draft, checks the `LLMDraft` schema, that each sentence cites IDs from the evidence, and that typologies come from the retrieved hits. |
| Audit log | `audit/` | Append-only, hash-chained JSONL. With backend `aws` each event is also written to the S3 audit bucket. `python -m audit.verify` recomputes the chain. |
| Analyst UI | `app/` | Streamlit, in a dark theme with a KPI strip, a recommendation banner, signal cards, narrative cards with citation chips and an audit timeline. It has an alert queue with status and needs-review filters, Investigate, the result with signals and cited narrative, Customer, Transactions and Counterparties tabs with a "Cited" column, Approve ESCALATE or CLOSE with a reason for overrides, and an Audit tab. |
| Contracts | `contracts/` | JSON schemas and samples for the records, tool calls, draft, result and audit events. |
| AWS | `infra/` | CloudFormation stack (named after `PROJECT`): S3 buckets for raw, curated, eval and audit data, and an EC2 `t4g.small` that runs the UI, reached only through SSM. |

With backend `aws`, the tools read the tables and typologies from the curated S3 bucket, and audit
events are copied to the audit bucket. Models are reached through the OpenRouter, Gemini or Anthropic APIs, not Bedrock. The full design, including the parts
deferred from the one-day scope (Athena, Glue and a tools Lambda), is in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Adverse media screening

The copilot screens the customer and the counterparties of an alert against a small synthetic
news corpus in `media/media_corpus.json`. Every article has an ID such as `MEDIA-0001`. Screening
is advisory. It never decides an alert.

- **Matching.** The tool action `screen_media` (`tools/media.py`) matches by customer ID or by
  name. A name match is `exact`, or `possible` when the name differs from an article subject by a
  middle name or by extra name parts. Each match carries a one-sentence reason.
- **Match strength.** `strong` is an ID or exact name match. `moderate` is a possible name match.
  The country check compares the party's country with the article subject's country and can only
  lower a match to `weak` when the countries differ. A same-country name match is not upgraded.
  When either country is missing the check is "unknown" and the strength stays as it was.
- **Badge and queue column.** The alert header shows a badge with the number of open matches and
  the strongest one. The queue has a "Media" column. Neither affects the queue order.
- **Media tab and Network tab.** The Media tab lists each hit with its article, category, strength,
  reason and country check. The Network tab marks counterparties that have hits.
- **Dispositions.** For one hit the analyst records "true match" or "false positive" with a reason.
  This is appended to the audit log as a `MEDIA_DISPOSITION` event. A verdict belongs to the pair
  (party ID, article ID), and the latest verdict wins across alerts. It never changes a stored
  recommendation.
- **`adverse_media` signal.** When `media_screening` is true, `compute_signals` adds a ninth
  signal, `adverse_media`, with the article IDs as its record IDs. It carries no names and no
  article text. Its severity is the highest per-hit severity among hits not marked false positive.
  A "true match" verdict stays in the signal and is not boosted.
- **`ADVERSE_MEDIA_REVIEW`.** The recall rule ignores `adverse_media`, so it can't force
  `ESCALATE`. A medium or high `adverse_media` signal adds the review reason
  `ADVERSE_MEDIA_REVIEW`, and the result needs review. A model can cite `MEDIA-` IDs when they are in
  the evidence.
- **Prompt v2.** `agent/prompts/v2.md` adds an "Adverse media" section: the signal is advisory,
  computed by code, cited by article ID, never guessed, and a medium or high signal asks for review
  but does not decide. Absence of media is not evidence of clean media. `v1.md` is unchanged.
- **Config keys.** `media_screening` (true turns the signal on; with prompt v1 and false the
  behaviour is the old one) and `media_dir` (the corpus folder, default `media`). `prompt_version`
  is now `v2`.
- **`media/` folder.** The corpus travels like `typology/`: in the git bundle and under the curated
  bucket prefix `media/`.

## Setup

The full guide, with a test tour, evaluation and AWS deployment, is [docs/SETUP.md](docs/SETUP.md).
The short version, with Python 3.12, from the repository root:

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m data_gen.generate --seed 42 --out data/sample   # only if data/sample/*.parquet is missing
.venv/bin/python -m pytest -q                                       # the test suite; needs no network or key
.venv/bin/streamlit run app/main.py                                 # the analyst UI at http://localhost:8501
```

`config.json` defaults to `backend: local` (tables from `data/sample/`, audit log in
`audit_local/`) and `llm_provider: mock`, so the app and the tests run offline without an API key.

A walkthrough of the app is in [docs/DEMO.md](docs/DEMO.md).

### LLM providers

| `llm_provider` | Model | API key, in lookup order |
|---|---|---|
| `mock` | `mock-template`, a deterministic template draft. The default, and what the tests use. | none |
| `openrouter` | `providers.openrouter.model_id` (now `nvidia/nemotron-3.5-super-vl:free`). Used on EC2. | `OPENROUTER_API_KEY`, then the secret `aml-copilot/openrouter-api-key` (configurable) |
| `gemini` | `providers.gemini.model_id` (now `gemini-3.5-flash`) | `GEMINI_API_KEY`, then the secret `aml-copilot/gemini-api-key` (configurable) |
| `anthropic` | the top-level `model_id`. Optional. | `ANTHROPIC_API_KEY`, then the secret named in `anthropic_secret_name` |

Secrets are read from AWS Secrets Manager in `us-east-1`. No key belongs in `config.json` or in
any committed file. To check a provider and its key, run
`.venv/bin/python scripts/test_llm.py openrouter`, which should print a reply containing "ready".

### Environment variables

| Variable | Effect |
|---|---|
| `AMLCP_BACKEND` | Overrides `backend`: `local`, or `aws` for data from S3 and audit copies in S3. |
| `AMLCP_LLM_PROVIDER` | Overrides `llm_provider`: `mock`, `openrouter`, `gemini` or `anthropic`. |
| `AMLCP_TOOLS` | `local` for the tools in `tools/`, or `stub` for the contract samples. Unset means `local` when the `tools` package is present. |
| `AMLCP_CONFIG` | Path of another config file for the UI and `audit.verify`. Relative directories in it still resolve against the repository root. |
| `AMLCP_LLM_CACHE` | `off` turns off the model response cache in `<cache_dir>/llm/`. |

For example: `AMLCP_LLM_PROVIDER=openrouter .venv/bin/streamlit run app/main.py`.

### Audit check

```bash
.venv/bin/python -m audit.verify
```

This checks `<audit_dir>/audit.jsonl` from the config, or another file with `--path FILE`. It prints
`OK: N events` and exits 0 when the chain is intact (a missing or empty log counts as 0 events),
or prints `BROKEN at seq N: <reason>` and exits 1.

## EC2 Deployment

The full steps are in [infra/README.md](infra/README.md). In short:

- **Before the first deploy:** AWS CLI v2, the Session Manager plugin, a default VPC with a public
  subnet, and the OpenRouter key stored once as the secret `aml-copilot/openrouter-api-key` (configurable).
- **Deploy:** commit first, because the instance receives a `git archive` of HEAD. Then run
  `PROJECT=<name> bash infra/deploy.sh`. It creates the CloudFormation
  stack named after `PROJECT`, uploads the data (labels go to the eval bucket only), the typologies and the code
  bundle, and adds the EC2 instance. The instance installs Python 3.12 and runs the `amlcp`
  systemd service: Streamlit on `127.0.0.1:8501`.
- **Ship new code or data:** commit, then `PROJECT=<name> bash infra/deploy.sh --refresh`.
- **Open the app** with SSM port forwarding, then browse to http://localhost:8501. The security
  group has no inbound rules. `deploy.sh` prints the instance ID, which is also the stack output
  `InstanceId`.

  ```bash
  aws ssm start-session --target <instance-id> \
    --document-name AWS-StartPortForwardingSession --parameters 'portNumber=8501,localPortNumber=8501'
  ```

- **Instance environment** (`/etc/amlcp.env`): `AMLCP_BACKEND=aws` and
  `AMLCP_LLM_PROVIDER=openrouter`. For a shell on the instance, run
  `aws ssm start-session --target <instance-id>`. Then `sudo systemctl status amlcp` and
  `sudo journalctl -u amlcp -n 100` show the service state and logs.
- **Teardown:** `PROJECT=<name> bash infra/teardown.sh` empties the raw, curated and eval buckets and deletes the
  stack. The audit bucket is kept, because its objects are under a 7-day Object Lock retention
  (governance mode). Delete it by hand after the retention ends. A redeploy fails on that
  bucket's name until it is gone.

## Evaluation

The harness runs `investigate()` over labelled alerts and compares each recommendation with the
ground truth in `labels.parquet`. Only the harness reads the labels; the tools, the agent and the
UI never see them.

```bash
.venv/bin/python -m eval.run_eval --provider mock                      # all 60 sample alerts
.venv/bin/python -m eval.run_eval --provider openrouter --sample 20    # a live model on a stratified sample of 20
.venv/bin/python -m eval.run_eval --provider gemini --sample 20        # the same sample with Gemini
```

`--provider` accepts `mock`, `gemini` or `openrouter`. Each run writes
`eval/results/<UTC timestamp>_<provider>.json` and `.md`, which are also copied to the eval bucket
when the backend is `aws`. Every investigated alert also appends an INVESTIGATION event to the
audit log in `audit_dir`.

Two runs are committed:

- Mock provider on all 60 sample alerts (24 suspicious, 0 errors):
  [20261202T184441Z_mock.md](eval/results/20261202T184441Z_mock.md) and
  [.json](eval/results/20261202T184441Z_mock.json).
- OpenRouter on a stratified sample of 20 alerts (8 suspicious, 0 errors):
  [20261202T184839Z_openrouter.md](eval/results/20261202T184839Z_openrouter.md) and
  [.json](eval/results/20261202T184839Z_openrouter.json).

| Metric | Mock, 60 alerts | OpenRouter, 20 alerts |
|---|---|---|
| Escalate recall | 100% (24 of 24) | 100% (8 of 8) |
| Escalate precision | 44.4% (30 false positives) | 40.0% (12 false positives) |
| Recall per typology | 4 of 4 for each of the six typologies | All six sampled, every one escalated: 2 of 2 for `TYP-FAN_IN_OUT` and `TYP-HIGH_RISK_GEO`, 1 of 1 for the other four |
| Citation validity | 100% (1,057 citations) | 100% (786 citations) |
| Review-flag rate | 10% (6 of 60, all LOW_CONFIDENCE) | 0% |
| Fallback rate | 0% | 0% |
| Latency | p50 0.052 s, p95 0.067 s | p50 10.194 s, p95 14.771 s |

The six typologies are `TYP-STRUCTURING`, `TYP-RAPID_MOVEMENT`, `TYP-FAN_IN_OUT`,
`TYP-HIGH_RISK_GEO`, `TYP-ROUND_TRIP` and `TYP-PROFILE_MISMATCH`. Both runs meet both targets:
recall of at least 0.95 and 100% citation validity.

### Old and new mock numbers

Mock provider, all 60 alerts, local backend. Source: [eval/results/COMPARISON.md](eval/results/COMPARISON.md).

| Metric | Old baseline (`20261202T184441Z_mock`) | v1, media off | v2, media on |
|---|---|---|---|
| Escalate recall | 1.0 | 1.0 | 1.0 |
| Escalate precision | 0.4444 | 0.4444 | 0.4444 |
| TP / FP / FN | 24 / 30 / 0 | 24 / 30 / 0 | 24 / 30 / 0 |
| Citation validity | 1.0 | 1.0 | 1.0 |
| Citations total | 1057 | 1057 | 1070 (+13) |
| Review-flag rate | 0.10 (6 alerts) | 0.10 (6 alerts) | 0.25 (15 alerts, +9) |
| Fallback rate | 0.0 | 0.0 | 0.0 |
| Latency p50 / p95 (s) | 0.052 / 0.067 | 0.052 / 0.068 | 0.056 / 0.071 |

With media off, v1 matches the baseline on every metric except latency, which is timing noise.
With media on, recommendations, recall, precision and citation validity do not change. The run adds
13 citations and flags 9 more alerts for review: ALT-0003, 0009, 0022, 0036, 0039, 0047, 0048,
0049 and 0050. Live (OpenRouter or Gemini) numbers for prompt v2 are pending.

The Gemini evaluation is pending. The OpenRouter sample did not include `ALT-0003`, so its
instruction-like memo `TXN-0014872` has not been checked with a live model. That alert has no
high-severity signal, so the recall rule would not catch a model that obeyed the memo.

The low precision is the intended recall-over-precision trade-off. The mock provider's template
escalates every alert that has a high- or medium-severity signal, so it misses no suspicious alert
and leaves 30 benign ones for the analyst to close. The prompt tells a live model to escalate when
in doubt, and the OpenRouter model escalated all 20 sampled alerts: the 8 suspicious ones and 12
benign ones. None of its results needed review, so the recall rule never had to override it. The
rule still forces `ESCALATE` whenever a high-severity signal fires.
