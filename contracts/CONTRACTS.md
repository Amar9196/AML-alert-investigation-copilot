# Contracts

`contracts/schemas/contracts.schema.json` is authoritative (JSON Schema draft 2020-12, one `$defs` entry per shape, `additionalProperties: false` on every object). Samples for one STRUCTURING case (ALT-0001 / CUST-0001, made-up names) are in `contracts/samples/`.

## Record IDs

| Shape | Format | Pattern |
|---|---|---|
| `CustomerId` | CUST-0001 | `^CUST-\d{4}$` |
| `AccountId` | ACC-00001 | `^ACC-\d{5}$` |
| `CounterpartyId` | CP-00001 | `^CP-\d{5}$` |
| `TransactionId` | TXN-0000001 | `^TXN-\d{7}$` |
| `AlertId` | ALT-0001 | `^ALT-\d{4}$` |
| `TypologyId` | TYP-STRUCTURING | `^TYP-[A-Z_]+$` |
| `MediaId` | MEDIA-0001 | `^MEDIA-\d{4}$` |

`RecordId` is any of these, so a `MEDIA-nnnn` article ID is a valid citation. Citations and `evidence_ids` use it. Timestamps are UTC `YYYY-MM-DDTHH:MM:SSZ`; dates are `YYYY-MM-DD`. Alert `window_start` and `window_end` accept either form. All amounts are USD.

## Data records

- **Customer**: customer_id, name, segment (retail|business|private), risk_rating (low|medium|high), country, occupation, declared_income, onboarding_date.
- **Account**: account_id, customer_id, type (checking|savings|business), open_date, status (open|closed|frozen).
- **Counterparty**: counterparty_id, name, country, type (individual|business), is_internal.
- **Transaction**: txn_id, account_id, counterparty_id (null for cash), amount (>= 0, 2 decimals), currency ("USD"), direction (in|out), channel (cash|wire|ach|card|internal), country, timestamp, memo (<= 140 chars, untrusted text).
- **Alert**: alert_id, customer_id, rule, window_start, window_end, score (0-1), created_at.
- **Label**: alert_id, is_suspicious, typology (TYP ID or null). Evaluation only.

## Evidence shapes

- **Signal**: signal, severity (low|medium|high), value, threshold, description, record_ids (at least one). `signal` also allows `adverse_media`, an advisory signal whose `record_ids` are `MEDIA-nnnn` article IDs (see `samples/signals_with_media.json`).
- **TypologyHit**: typology_id, title, score, excerpt.
- **CounterpartyEdge**: counterparty_id, direction, txn_count, total_amount, txn_ids.
- **MediaMatch**: article_id, party_kind (customer|counterparty), party_id (CUST or CP ID), match_type (id|exact|possible), strength (strong|moderate|weak), reason_code (same_id|same_name|middle_name|name_subset), reason (1 to 300 chars), country_check (same|different|unknown|not_applicable), source, published, category, headline, disposition (true_match|false_positive|null). `disposition` is null while the match is open.
- **MediaSummary**: total, open, true_match, false_positive (counts), strongest_match_type (id|exact|possible|null), strongest_strength (strong|moderate|weak|null).
- **MediaDispositionRef**: party_id, article_id, disposition (true_match|false_positive). The analyst's dispositions are passed back to the tools in this form.

## Tools

- **ToolRequest**: `{action, params}`. `params` is checked per action (`GetAlertParams`, `GetCustomerParams`, `GetTransactionsParams`, `GetCounterpartiesParams`, `ComputeSignalsParams`, `SearchTypologiesParams`, `ScreenMediaParams`). `ComputeSignalsParams` and `ScreenMediaParams` take an optional `dispositions` array (at most 500 `MediaDispositionRef`). `ScreenMediaParams` is `{alert_id, lookback_days (0 to 365, optional), dispositions (optional)}`.
- **ToolResponse**: `{ok, action, data, error}`. When `ok` is true, `error` is null and `data` must match the action (`Alert`, `GetCustomerData`, `GetTransactionsData`, `GetCounterpartiesData`, `ComputeSignalsData`, `SearchTypologiesData`, `ScreenMediaData`). When `ok` is false, `data` is null and `error` is `{code, message}`.
- **`screen_media`** (added with adverse media screening): `ScreenMediaData` is `{matches [MediaMatch], summary MediaSummary}`. Matches are advisory; they are computed by code and the model never writes them. The same screening feeds the `adverse_media` signal in `compute_signals`.

The samples `customer.json`, `transactions.json`, `counterparties.json`, `signals.json` and `typology_hits.json` are the `data` payload of the matching tool, so a stub tool can return them as they are. `media_screening.json` is the `ScreenMediaData` payload and `media_disposition.json` is a `MediaDisposition`. The samples that existed before adverse media screening are unchanged and still validate.

## Agent output

- **NarrativeSentence**: `{sentence, citations}`, at least one citation.
- **LLMDraft**: `{recommendation (ESCALATE|CLOSE), confidence (0-1), typologies [{typology_id, score}], narrative (1-15 sentences)}`.
- **InvestigationResult**: alert_id, recommendation, confidence, needs_review, review_reasons (LOW_CONFIDENCE|VALIDATION_FALLBACK|RECALL_RULE_OVERRIDE|PROVIDER_ERROR|ADVERSE_MEDIA_REVIEW; the last is added when an open medium or high adverse media match asks for review), typologies, signals, narrative, evidence_ids, provider, model_id, prompt_version, validation {passed, retries, fallback, errors}, created_at.
- **AnalystDecision**: alert_id, decision (ESCALATE|CLOSE, the analyst's final call), agrees_with_copilot, reason (required when agrees_with_copilot is false), investigation_hash.
- **AuditEvent**: seq (starts at 1), ts, event_type (INVESTIGATION|ANALYST_DECISION|MEDIA_DISPOSITION), alert_id, actor ("copilot" or "analyst:<id>"), prompt_version, model_id, payload, payload_hash, prev_hash, hash. The payload is an InvestigationResult for INVESTIGATION, an AnalystDecision for ANALYST_DECISION and a MediaDisposition for MEDIA_DISPOSITION. MEDIA_DISPOSITION requires an "analyst:<id>" actor.
- **MediaDisposition**: alert_id, party_id (CUST or CP ID), article_id (MediaId), disposition (true_match|false_positive), reason (1 to 500 chars), match_type (id|exact|possible), strength (strong|moderate|weak). Sample: `samples/media_disposition.json`.

## Hash rule

- `canonical_json(obj)` = `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`.
- `payload_hash` = SHA-256 hex of `canonical_json(payload)`.
- `hash` = SHA-256 hex of `canonical_json(event without its hash field)`.
- The first event's `prev_hash` is 64 zeros. Each later event's `prev_hash` is the previous event's `hash`.
- `AnalystDecision.investigation_hash` is the `payload_hash` of the INVESTIGATION event it decides on.

## Using the helpers

```python
from contracts import load_schema, validate, canonical_json, sha256_hex
from jsonschema import ValidationError

try:
    validate("InvestigationResult", result)   # name is a $defs key
except ValidationError as exc:
    print(exc.message, list(exc.path))
```

`validate` raises `jsonschema.ValidationError` on the first error and `KeyError` for an unknown shape name.
