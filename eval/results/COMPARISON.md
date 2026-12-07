# Evaluation comparison: adverse media screening (mock provider, offline)

Mock provider only, 60 alerts, local backend, audit written to /tmp.

| Metric | Old baseline (20261202T184441Z_mock) | v1, media off (20261206T154602Z_mock) | v2, media on (20261206T154613Z_mock_v2) |
|---|---|---|---|
| Alerts | 60 | 60 | 60 |
| Escalate recall | 1.0 | 1.0 | 1.0 |
| Escalate precision | 0.4444 | 0.4444 | 0.4444 |
| TP / FP / FN | 24 / 30 / 0 | 24 / 30 / 0 | 24 / 30 / 0 |
| Citation validity | 1.0 | 1.0 | 1.0 |
| Citations total | 1057 | 1057 | 1070 (+13) |
| Review-flag rate | 0.10 (6 alerts) | 0.10 (6 alerts) | 0.25 (15 alerts, +9) |
| Fallback rate | 0.0 | 0.0 | 0.0 |
| Latency p50 / p95 (s) | 0.052 / 0.067 | 0.052 / 0.068 | 0.056 / 0.071 |

## Notes

- v1 with media off equals the stored baseline on every metric except latency, which is timing noise. Per-alert recommendation, confidence and needs_review are identical.
- v2 with media on leaves recommendations, recall, precision and citation validity unchanged. It adds 13 citations and flags 9 more alerts for review: ALT-0003, 0009, 0022, 0036, 0039, 0047, 0048, 0049, 0050.
