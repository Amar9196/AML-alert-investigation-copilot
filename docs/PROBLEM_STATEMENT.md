# AML Alert Investigation Copilot: Problem Statement


**Status (as built).** The live model is OpenRouter (Gemini dropped, Bedrock unavailable). The tools run in-process on Parquet (Athena, Glue and Lambda deferred). The architecture table below is the original plan; see `docs/ARCHITECTURE.md` and `README.md` for the system as built.

All data is synthetic. Runs on your own AWS account; the region defaults to `us-east-1`.
The model is called through an external API (OpenRouter or Gemini) instead of Amazon Bedrock, so that the project runs in accounts without Bedrock model access. A deterministic mock provider is the default and fallback.

## 1. Problem

A bank's transaction monitoring system raises anti-money-laundering (AML) alerts, such as
structuring, rapid movement of funds, or transfers to high-risk jurisdictions. An analyst must
investigate each alert by pulling the customer's KYC profile, transaction history and
counterparties, comparing the activity to known laundering typologies, and writing a
disposition: close as false positive, or escalate for a Suspicious Activity Report (SAR).

Most alerts are false positives, but each still takes an analyst a long time to gather evidence
and write up. Missing a true positive is far more costly than reviewing a false one.

## 2. Goal

Build a copilot that, for a given alert:

1. Gathers the relevant evidence: customer profile, transactions in the alert window, and the
   counterparty network.
2. Matches the activity against a library of AML typologies.
3. Drafts an investigation narrative in which every factual statement cites a record ID.
4. Recommends a disposition (`ESCALATE` or `CLOSE`) with a confidence score.
5. Leaves the final decision to the analyst and records every step in a tamper-evident audit log.

## 3. Principles 

- **Cite everything.** Every factual claim references an existing record ID, such as
  `TXN-000123` or `CUST-0042`. Claims without a valid citation are rejected.
- **Recall over precision.** When in doubt, recommend `ESCALATE`.
- **The human decides.** The copilot recommends. The analyst approves, overrides, or edits.
  Recommendations below `confidence_threshold` (0.7) are flagged "needs analyst review".
- **Immutable audit log.** Inputs, tool calls, model output, recommendation and the analyst's
  decision are appended to a log that cannot be changed without detection.
- **Synthetic data only.** No real customer data. No customer data in application logs.

## 4. Scope

In scope:
- A synthetic data generator for customers, accounts, transactions, alerts and ground-truth labels.
- Investigation tools on Lambda that query that data.
- A typology library and retrieval over it.
- The agent: evidence gathering, typology matching, narrative, recommendation and citation check.
- A Streamlit analyst UI on EC2.
- An append-only audit log with a verifier.
- An offline evaluation harness with metrics.

Out of scope: real bank integrations, filing SARs, and multi-user authentication.

## 5. Architecture

| Concern | Service |
|---|---|
| Raw and curated storage | S3: `<project>-raw-<account>`, `<project>-curated-<account>` |
| Querying | Glue Data Catalog (`<project>_db`) + Athena over Parquet |
| Typology knowledge base | Markdown files in S3, retrieved with TF-IDF/BM25 inside the tools Lambda (replaces Bedrock Knowledge Base) |
| Investigation tools | Lambda `<project>-tools` |
| LLM | `LLMProvider` interface: `mock` (default), `gemini` (Gemini API via its OpenAI-compatible endpoint), or `anthropic`; always temperature 0 |
| API key | Secrets Manager secret `aml-copilot/gemini-api-key`, or the `GEMINI_API_KEY` environment variable locally |
| Guardrails | In code: citation validator and PII-free logging (replaces Bedrock Guardrails) |
| Audit store | S3 `<project>-audit-<account>` with Object Lock, as a SHA-256 hash-chained JSONL log; `audit_local/` when running locally |
| Hosting | Streamlit on EC2 |
| Evaluation results | S3 `<project>-eval-<account>` and `eval/results/` |

Flow:

```
alert_id
  -> Lambda <project>-tools: get_alert, get_customer, get_transactions, get_counterparty_graph,
     search_typologies (Athena queries + typology retrieval)
  -> LLMProvider (mock | gemini | anthropic): narrative + recommendation + confidence
  -> citation validator (every cited ID must exist in the evidence)
  -> Streamlit UI on EC2: analyst approves or overrides
  -> audit log (hash-chained JSONL in S3)
```

### LLM providers

- **`mock` (default, `"llm_provider": "mock"`).** A deterministic provider with no network
  calls. It is used for tests, the evaluation harness and the demo fallback.
- **`gemini` (main model).** The Gemini API through Google's OpenAI-compatible endpoint, with
  temperature 0. The agent calls the tools in code and gives the model only the gathered
  evidence, so the citation validator can check every ID the model cites. The same provider
  class works for OpenAI, Groq, OpenRouter or Ollama by changing `base_url` and `model_id`.
- **`anthropic`.** The Anthropic Messages API, if a paid key becomes available.
- **`bedrock` (later).** If Bedrock access is approved, a Bedrock provider can be added behind the
  same interface without changing the agent or UI.

## 6. Data model (synthetic)

- `customers`: `customer_id`, `name` (Faker), `segment`, `risk_rating`, `country`, `occupation`, `onboarding_date`
- `accounts`: `account_id`, `customer_id`, `type`, `open_date`
- `transactions`: `txn_id`, `account_id`, `counterparty_id`, `amount`, `currency`, `direction`, `channel`, `country`, `timestamp`
- `alerts`: `alert_id`, `customer_id`, `rule`, `window_start`, `window_end`, `score`
- `labels` (for evaluation only): `alert_id`, `is_suspicious`, `typology`

The generator injects known typologies (structuring, rapid pass-through, fan-in/fan-out,
high-risk geography, round-tripping) into a background of normal activity. The labels are the
ground truth.

## 7. Acceptance criteria

1. `python data_gen/generate.py --seed 42` produces deterministic sample data in `data/sample/`.
2. For any `alert_id`, the agent returns JSON that matches the schema in `contracts/CONTRACTS.md`:
   the narrative, the citations, the recommendation, the confidence and the matched typologies.
3. Every cited ID exists in the evidence set. The validator fails the run otherwise.
4. Results below the 0.7 confidence threshold are flagged for analyst review.
5. Every investigation and analyst decision is appended to the audit log. A verifier detects
   any modified or deleted entry.
6. Evaluation over the labelled alerts reports recall, precision, citation validity and
   threshold-flag rate. Targets: recall ≥ 0.95, citation validity = 100%.
7. `pytest` passes with `llm_provider` set to `mock` and no network access.
8. Application logs contain no customer names or other customer data. No secrets are in code
   or config.

## 8. Feasibility

Notes on the AWS environment:
- Bedrock model access is not required. Providers sit behind `agent/llm.py`, and a Bedrock provider could be added there.
- The GPU instance quota is often 0 in new accounts, so self-hosted models are not used.

Risks:

- **Data leaves AWS.** Prompts go to the Gemini API. On the free tier, Google may use prompts to
  improve its models. Both are acceptable because all data is synthetic.
- **Rate limits.** The Gemini free tier limits requests per minute and per day. The evaluation
  harness uses the mock provider by default, and Gemini runs should be small batches.
- **API key handling.** The key lives only in Secrets Manager or the environment, never in the
  repository or logs.
