# Setup guide

This guide takes you from a fresh `git clone` to a running copy of the AML Alert Investigation
Copilot, first on your own computer and then, if you want, in your own AWS account. All data is
synthetic.

- [1. What this is](#1-what-this-is)
- [2. Prerequisites](#2-prerequisites)
- [3. Get the code](#3-get-the-code)
- [4. Local setup](#4-local-setup)
- [5. Run the tests](#5-run-the-tests)
- [6. Run the app locally and take the test tour](#6-run-the-app-locally-and-take-the-test-tour)
- [7. Optional: a real model locally](#7-optional-a-real-model-locally)
- [8. Offline evaluation](#8-offline-evaluation)
- [9. Deploy to AWS](#9-deploy-to-aws)
- [10. Test on AWS](#10-test-on-aws)
- [11. Update, stop, start and tear down](#11-update-stop-start-and-tear-down)
- [12. Troubleshooting](#12-troubleshooting)
- [13. Reference](#13-reference)

## 1. What this is

When a bank's monitoring system raises an anti-money-laundering (AML) alert, an analyst has to
gather evidence and decide: close it, or escalate it. The copilot does the gathering. For one alert
it collects the customer, transactions and counterparties, computes red-flag signals in code,
matches them to six AML typologies, drafts a narrative in which every sentence cites record IDs,
and recommends `ESCALATE` or `CLOSE`. The analyst makes the decision. Every investigation and every
decision goes into a hash-chained audit log.

You can run it two ways:

| | Local | AWS |
|---|---|---|
| Needs | Python 3.12 | Python 3.12, an AWS account, AWS CLI, Session Manager plugin |
| Model | `mock` provider: a fixed template, no key, no network | `openrouter` provider: a real model, needs a free API key |
| Data and audit log | Files in the repository folder | Data in S3, audit events copied to S3 |
| Runs on | Your computer, http://localhost:8501 | An EC2 instance, reached through a tunnel to http://localhost:8502 |
| Cost | Free | A few cents per hour while the instance runs (see section 9) |

Start with the local run. It takes about 10 minutes and needs no account.

## 2. Prerequisites

You need these for the local run:

| Tool | Check | Notes |
|---|---|---|
| git | `git --version` | |
| Python 3.12 | `python3.12 --version` | The project is tested on 3.12 only |

macOS, Linux and Windows are supported through WSL (Windows Subsystem for Linux). On Windows, open
a WSL terminal (Ubuntu is fine), install git and Python 3.12 inside it, and keep the repository in
the WSL file system (for example under `~`), not under `/mnt/c`. Every command in this guide
is a bash command.

You also need these only for AWS:

| Tool | Check | Notes |
|---|---|---|
| AWS CLI v2 | `aws --version` | Install guide: https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html |
| Session Manager plugin | `session-manager-plugin` | Needed for the tunnel to the instance. Install guide: https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html |
| An AWS account and an IAM identity | `aws sts get-caller-identity` | The identity must be allowed to create CloudFormation stacks, S3 buckets, EC2 instances, IAM roles and instance profiles, and Secrets Manager secrets, and to use SSM sessions. An administrator identity in a personal or sandbox account is the simplest choice. |
| A default VPC with a public subnet | | Most accounts have one in each region. `deploy.sh` stops with a message if not. |
| A free OpenRouter API key | | Create one at https://openrouter.ai |

## 3. Get the code

Step 1. Clone the repository and go into it. This downloads the code and the synthetic data.

```bash
git clone https://github.com/<your-account>/<repo>.git
cd <repo>
```

Replace the placeholder URL with the address of your copy. Every command below runs from this
folder.

## 4. Local setup

Step 1. Create a virtual environment. This gives the project its own Python packages.

```bash
python3.12 -m venv .venv
```

Step 2. Install the dependencies.

```bash
.venv/bin/pip install -r requirements.txt
```

Expected: a list of installed packages ending in `Successfully installed ...`. It takes about a
minute.

Step 3. Check that the sample data is there. The repository ships it.

```bash
ls data/sample
```

Expected: `accounts.parquet alerts.parquet counterparties.parquet customers.parquet labels.parquet transactions.parquet`.
If any file is missing, regenerate them (the seed makes the output repeatable):

```bash
.venv/bin/python -m data_gen.generate --seed 42 --out data/sample
```

`config.json` already selects the local backend and the mock provider, so nothing else needs
configuring.

## 5. Run the tests

Step 1. Run the whole suite. This checks the install. It needs no network, no key and no AWS.

```bash
.venv/bin/python -m pytest -q
```

Expected: about `1107 passed, 2 skipped` in about 80 seconds. The exact count can change slightly
between releases; what matters is no failures.

## 6. Run the app locally and take the test tour

Step 1. Start the app.

```bash
.venv/bin/streamlit run app/main.py
```

If Streamlit asks for an email address, press Enter. Open http://localhost:8501 in your browser.
The header shows Provider `mock`, Model `mock-template` and Backend `local`. Stop the app with
Ctrl+C.

The tour below uses the mock provider. Its answers are fixed, so you should see the same results
as written here. A real model writes its own wording and confidence.

### 6.1 Enter an analyst ID

In the sidebar, type `demo.analyst` in **Analyst ID**. Decisions are blocked until you enter a valid
ID (lowercase letters, digits, `.`, `_`, `-`).

### 6.2 Triage all new alerts and read the ranked queue

1. In the sidebar, press **Triage all new alerts**. The copilot investigates all 60 alerts.
   With the mock provider this takes a few seconds. The sidebar then shows
   `Triaged 60 alerts, 0 failed`.
2. Look at the **Alert queue**. ESCALATE alerts that need review are at the top. CLOSE
   recommendations and alerts without an investigation come below, and decided alerts at the bottom.
   The `priority` and `priority_reason` columns say where each row ranks and why. The **media**
   column shows adverse media hits per alert.
3. Open the sidebar table **Analyst overrides**. It shows, per alert rule, how many decisions and
   overrides you have recorded. A rule starts to affect the order only after 5 decisions. The
   nudge only reorders alerts within a tier and never changes a recommendation.

### 6.3 One investigation, from recommendation to decision

1. In the **Alert** list pick `ALT-0006` and press **Investigate**. The **Investigation** tab shows
   the recommendation `ESCALATE` with confidence 0.90, three high signals, the top typology
   `TYP-STRUCTURING`, and a narrative whose sentences each cite record IDs.
2. Open the **Transactions** tab. The **Cited** column is ticked for the transactions the narrative
   cites. Sort by that column.
3. Back on **Investigation**, press **Approve ESCALATE**. The page confirms the decision and the
   analyst ID.
4. Pick `ALT-0051` and press **Investigate**. The copilot recommends `ESCALATE` at 0.75. Press
   **Approve CLOSE** with the reason box empty: the app refuses, because closing against the
   recommendation needs a reason. Type a reason and press **Approve CLOSE** again. The decision is
   recorded as an override.

### 6.4 Network tab

1. Pick `ALT-0003` (fan-in) and press **Investigate**. Open the **Network** tab. The graph has 26
   nodes and 25 edges. The findings table shows one `fan_in` finding: 16 counterparties send money
   to the customer.
2. Pick `ALT-0001` (round trip) and press **Investigate**. The graph has 13 nodes and 13 edges. The
   findings table shows one `two_way` finding: counterparty `CP-00082` both receives from and sends
   to the customer.

The graph is drawn from the same data as the **Counterparties** tab. The copilot does not read it.

### 6.5 Media tab

All articles are synthetic.

1. Pick `ALT-0003`. The **Media** tab lists two hits. `MEDIA-0001` matches the customer ID
   (`CUST-0114`, match type `id`, strength strong). `MEDIA-0007` matches counterparty `CP-00002` by
   exact name, with country check `same`. The **Investigation** tab shows an `adverse_media` signal,
   a narrative sentence citing the article, and the review reason `ADVERSE_MEDIA_REVIEW`.
2. Pick `ALT-0007` and press **Investigate**. This is the counterparty-only case: the hit is on
   `CP-00001` (`MEDIA-0006`), and the customer has none. The copilot recommends `CLOSE` at 0.60,
   with review reasons `LOW_CONFIDENCE` and `ADVERSE_MEDIA_REVIEW`.
3. Pick `ALT-0029`. This is the decoy: the customer only shares a surname with an article. The
   badge reads `Media: none`, the **Media** tab says no mock media was found, and the copilot
   recommends `ESCALATE` at 0.90 with no review reason.
4. Back on `ALT-0003`, open the **Media** tab. Under **Record a disposition**, pick a hit, choose a
   verdict (true match or false positive), type a reason, and press **Record disposition**. The hit's
   `disposition` changes from `open` to your verdict. A disposition never changes the copilot's
   recommendation or the queue order.

### 6.6 Audit tab

Open the **Audit** tab. It shows `Audit chain OK: N events` and the events of the selected alert as
cards: INVESTIGATION, ANALYST_DECISION and MEDIA_DISPOSITION, each with its sequence number, time,
actor and the start of its hash. Then verify the whole chain from the terminal, in a second terminal
window while the app runs:

```bash
.venv/bin/python -m audit.verify
```

Expected: `OK: N events`. If anyone edits a line of the log, it prints `BROKEN at seq N: <reason>`
and exits with status 1.

For a longer script with timings, see [DEMO.md](DEMO.md).

### 6.7 Where local state lives and how to reset it

| What | Where |
|---|---|
| Audit log | `audit_local/audit.jsonl` (and `audit.jsonl.lock`) |
| Model response cache | `.cache/llm/` |

Both folders are ignored by git. To start over (all alerts return to `new`), stop the app and run:

```bash
rm -rf audit_local .cache
```

This deletes your audit history on purpose. The data and the code are not touched.

## 7. Optional: a real model locally

This step sends evidence (record IDs, amounts, memos; never customer names) to OpenRouter. The data
is synthetic.

Step 1. Put your key in the environment of the current terminal only. `read -rs` hides what you
type, so the key does not appear on screen or in your shell history.

```bash
read -rs OPENROUTER_API_KEY
export OPENROUTER_API_KEY
```

Paste the key and press Enter.

Step 2. Check the key with a one-line prompt.

```bash
.venv/bin/python scripts/test_llm.py openrouter
```

Expected: a line starting `provider=`, then a reply that contains `ready`.

Step 3. Start the app with the provider switched. The variable `AMLCP_LLM_PROVIDER` overrides
`llm_provider` in `config.json`.

```bash
AMLCP_LLM_PROVIDER=openrouter .venv/bin/streamlit run app/main.py
```

The header now shows Provider `openrouter` and the model `nvidia/nemotron-3.5-super-vl:free`.
Investigations take several seconds each (the config spaces requests at 15 per minute).

Free quota caveat: the free model has a usage quota. Pressing **Triage all new alerts** on a fresh
log sends 60 requests, which can use it up. The last alerts then fall back to the template draft
with the review reason `PROVIDER_ERROR`. They are still valid and cited. Re-investigate them later
with **Investigate**. Replies are cached in `.cache/llm/`, so repeating an investigation that
worked costs no quota.

Other providers: set `AMLCP_LLM_PROVIDER` to `gemini` (key in `GEMINI_API_KEY`) or `anthropic`
(key in `ANTHROPIC_API_KEY`). `mock` is the default.

## 8. Offline evaluation

The evaluation runs the copilot over the labelled alerts and compares each recommendation with the
ground truth in `data/sample/labels.parquet`. Only the evaluation reads the labels.

Step 1. Run it with the mock provider on all 60 alerts. Using a temporary audit folder keeps these
runs out of your demo log.

```bash
.venv/bin/python -m eval.run_eval --provider mock --audit-dir /tmp/amlcp-eval-audit
```

Flags (all optional):

| Flag | Default | Meaning |
|---|---|---|
| `--provider` | `mock` | `mock`, `gemini` or `openrouter` |
| `--sample N` | `0` (all alerts) | Stratified sample of N alerts |
| `--seed` | `42` | Seed of the sample |
| `--out-dir` | `eval/results` | Where the results go |
| `--prompt-version` | `v1` | `v1`, or `v2` (the version that uses adverse media) |
| `--media` | `off` | `on` turns adverse media screening on |
| `--audit-dir` | the config's `audit_dir` | Audit folder for the run |

To include adverse media, add `--prompt-version v2 --media on`. A live model run needs the key from
section 7, for example `--provider openrouter --sample 20`.

Each run writes `eval/results/<UTC timestamp>_<provider>.json` and `.md` (the file name gets a
`_v2` suffix for prompt v2) and prints a summary. Committed example runs and a comparison are in
`eval/results/`. With the AWS backend the files are also copied to the eval bucket.

## 9. Deploy to AWS

This section creates real resources in your AWS account. Read it through before you start.

**What it creates** (one CloudFormation stack, named after your project):

- Four S3 buckets: `<project>-raw-<account>`, `-curated-`, `-eval-` and `-audit-`. All block public
  access, encrypt data and require TLS. The audit bucket has Object Lock (governance mode, 7-day
  retention) and survives teardown.
- One EC2 instance (`t4g.small`, Amazon Linux 2023, 16 GB disk) with no inbound network rules,
  reachable only through SSM.
- An IAM role and instance profile for it.

**Rough cost** (us-east-1 list prices, check current prices): about $0.03 per hour while the
instance runs, or about $20 per month if you leave it on (instance, disk and public IPv4 address),
plus $0.40 per month for the secret. The free OpenRouter model costs nothing. Stop or tear down when
you finish.

Step 1. Sign in to AWS. This tells the CLI which account to use. If you use a named profile, set
it for this terminal; otherwise the default credential chain is used.

```bash
export AWS_PROFILE=<your-profile>          # skip this line if you use the default credentials
export AWS_DEFAULT_REGION=us-east-1        # optional; us-east-1 is the default
aws sts get-caller-identity
```

Expected: JSON with your `Account` number. If you use IAM Identity Center, run
`aws sso login --profile <your-profile>` first.

Step 2. Choose a project name. It becomes the stack name and the bucket prefix. Rules: 3 to 21
characters, lowercase letters, digits and hyphens, starting with a letter. These are reserved: `aws`,
`amazon`, `default`, `test`, `prod`, `dev`. Bucket names are global, so pick something specific such
as `aml-copilot-jane`.

```bash
export PROJECT=aml-copilot-jane
```

Step 3. Store your OpenRouter key in Secrets Manager. The instance reads the key from there at
run time, so it is never in a file, in the repository or in the stack. The secret must be in the
same region you deploy to.

```bash
read -rs OPENROUTER_API_KEY
aws secretsmanager create-secret --name aml-copilot/openrouter-api-key --secret-string "$OPENROUTER_API_KEY"
unset OPENROUTER_API_KEY
```

Expected: JSON with the secret's `ARN` and `Name`. To use another secret name, create the secret
under that name and add `export OPENROUTER_SECRET_NAME=<name>` before step 5.

Step 4. Commit anything you changed. The instance receives a `git archive` of `HEAD`, so uncommitted
changes are not deployed (`deploy.sh` prints a warning). With an untouched clone there is nothing to
do.

Step 5. Run the deploy script.

```bash
bash infra/deploy.sh
```

It reads `PROJECT` from the environment (or write `PROJECT=<name> bash infra/deploy.sh`). It
prints the stack and bucket names, the account, region and profile, and then three steps:

```
Step 1/3: buckets and role (no instance yet)
Step 2/3: upload
Uploading data, typologies and bundle
Step 3/3: instance
...
Done. Instance: i-0123456789abcdef0
Open the app through SSM port forwarding, then browse to http://localhost:8501 :
  aws ssm start-session --target i-0123456789abcdef0 ...
```

(The instance ID above is an example.) It takes several minutes (not measured; creating the stack
is a few minutes, then the instance spends a few more installing Python and the packages after the
script ends). Copy the instance ID. You can read it again later with:

```bash
aws cloudformation describe-stacks --stack-name "$PROJECT" \
  --query "Stacks[0].Outputs[?OutputKey=='InstanceId'].OutputValue" --output text
```

## 10. Test on AWS

Step 1. Wait until the instance is registered with SSM and the service is running. Set the
instance ID, then check. Repeat the check every minute until it prints `active`.

```bash
export INSTANCE_ID=<instance-id>
aws ssm send-command --instance-ids "$INSTANCE_ID" --document-name AWS-RunShellScript \
  --parameters 'commands=["systemctl is-active amlcp"]' --query 'Command.CommandId' --output text
```

That prints a command ID. Read the result with it:

```bash
aws ssm get-command-invocation --command-id <command-id> --instance-id "$INSTANCE_ID" \
  --query '[Status,StandardOutputContent]' --output text
```

Expected: `Success` and `active`. If `send-command` fails with `InvalidInstanceId`, the instance has not
registered yet; wait and retry.

Step 2. Open a tunnel from your computer to the app. Local port 8502 avoids a clash with a local
copy on 8501. Leave this terminal open.

```bash
aws ssm start-session --target "$INSTANCE_ID" \
  --document-name AWS-StartPortForwardingSession --parameters 'portNumber=8501,localPortNumber=8502'
```

Expected: `Waiting for connections...`. Open http://localhost:8502. The header shows Provider
`openrouter` and Backend `aws`.

Step 3. Repeat the tour from section 6. Differences: the model is real, so wording and confidence
differ and some alerts may flip (the recall rule still forces `ESCALATE` on any high-severity
signal); each investigation takes several seconds; and pressing **Triage all new alerts** on 60
alerts can exhaust the free model quota (see section 7).

Step 4. Check that audit events reach S3. Every decision and investigation is copied as one object.

```bash
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
aws s3 ls "s3://${PROJECT}-audit-${ACCOUNT}/events/" | tail -5
```

Expected: lines like `00000001-<hash>.json`, one per event.

Step 5. Verify the hash chain on the instance. Open a shell on it (needs the Session Manager plugin):

```bash
aws ssm start-session --target "$INSTANCE_ID"
```

In that shell run:

```bash
cd /opt/amlcp && sudo -u amlcp .venv/bin/python -m audit.verify
```

Expected: `OK: N events`. Type `exit` to leave. Useful on the instance:
`sudo systemctl status amlcp` and `sudo journalctl -u amlcp -n 100`.

## 11. Update, stop, start and tear down

**Update after a code or data change.** Commit your change, then re-upload and re-run the bootstrap
on the running instance:

```bash
git commit -am "my change"
bash infra/deploy.sh --refresh
```

It uploads the data and the code bundle and starts the bootstrap through SSM. It prints a command
ID you can check with `aws ssm get-command-invocation`. Refresh replaces everything in
`/opt/amlcp` except the Python environment, so the instance's local audit log starts again from an
empty file and every alert is `new` again. The copies in the S3 audit bucket stay. Reload the
page after a minute.

**Stop and start** (saves the instance cost; the disk and its data are kept and still billed):

```bash
aws ec2 stop-instances --instance-ids "$INSTANCE_ID"
aws ec2 start-instances --instance-ids "$INSTANCE_ID"
```

After a start, the service comes back by itself. Wait a minute or two, then open the tunnel again.

**Tear down.** This empties the raw, curated and eval buckets and deletes the stack, including the
instance and the role. It asks you to type your account ID to confirm:

```bash
source .venv/bin/activate      # the script uses Python with boto3 to empty the buckets
bash infra/teardown.sh
```

Add `--yes` after the script name to skip the prompt. Expected last line:
`Stack <project> deleted. Audit bucket <project>-audit-<account> remains until you remove it after the retention period.`

**What remains.** The audit bucket stays, because Object Lock keeps its objects for 7 days. Your
Secrets Manager secret also stays. To remove them later, once 7 days have passed since the last
audit event:

```bash
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
.venv/bin/python - "${PROJECT}-audit-${ACCOUNT}" <<'PY'
import sys, boto3
b = sys.argv[1]
s3 = boto3.client("s3")
for page in s3.get_paginator("list_object_versions").paginate(Bucket=b):
    objs = [{"Key": o["Key"], "VersionId": o["VersionId"]}
            for o in page.get("Versions", []) + page.get("DeleteMarkers", [])]
    for i in range(0, len(objs), 1000):
        s3.delete_objects(Bucket=b, Delete={"Objects": objs[i:i + 1000], "Quiet": True})
s3.delete_bucket(Bucket=b)
PY
aws secretsmanager delete-secret --secret-id aml-copilot/openrouter-api-key --force-delete-without-recovery
```

If an object is still locked, the delete reports an error for it; run it again after the retention
ends. Until the audit bucket is gone, deploying again with the same `PROJECT` fails on that bucket
name. Either delete the bucket first or choose a different project name.

## 12. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `Permission denied` running a script | Run it as `bash infra/deploy.sh`. This works whether or not the file is executable. |
| `ERROR: PROJECT is not set` | Export it (`export PROJECT=my-aml`) or put it in front of the command. |
| `ERROR: PROJECT is invalid` or `reserved name` | Use 3 to 21 characters: lowercase letters, digits, hyphens, starting with a letter. Not `aws`, `amazon`, `default`, `test`, `prod` or `dev`. |
| `Unable to locate credentials`, `ExpiredToken`, `The security token included in the request is invalid` | Sign in again (`aws sso login --profile <profile>`, or refresh your keys) and check with `aws sts get-caller-identity`. Check that `AWS_PROFILE` is the one you mean. |
| `No default VPC in this region` or `Default VPC has no public subnet` | Create a default VPC (`aws ec2 create-default-vpc`) or use a region that has one (`export AWS_DEFAULT_REGION=...`). |
| Stack creation fails on a bucket name | The name is taken (bucket names are global) or the audit bucket from an earlier deploy still exists. Choose another `PROJECT`. |
| `SessionManagerPlugin is not found` | Install the Session Manager plugin (see section 2). On Windows, install it inside WSL. |
| `TargetNotConnected` or `InvalidInstanceId` | The instance is still booting or has no SSM registration yet. Wait a few minutes. Check it is running in the EC2 console. |
| Tunnel fails with `bind: address already in use` | Something uses the local port. Use another one: change `localPortNumber=8502` to `8503`, and browse to that port. |
| The page at localhost:8502 does not load | The service may still be starting (bootstrap takes several minutes), or the tunnel closed. Check `systemctl is-active amlcp` (section 10) and restart the tunnel. |
| Review reason `PROVIDER_ERROR`; Validation shows `Fallback: yes` | The live model could not be reached: rate limit, exhausted free quota, bad or missing key, or no network. The result uses the template draft and is still valid and cited. Wait, then press **Investigate** again for that alert. Local: check `OPENROUTER_API_KEY`. AWS: check the secret exists in the deploy region and its name matches. |
| The media badge or queue column reads `unavailable` | The media screening tool failed, usually because the media corpus could not be read. Check that `media/media_corpus.json` exists and that `media_dir` in `config.json` points to it. On AWS, `deploy.sh --refresh` re-uploads it to the curated bucket. |
| Backend `aws` fails with `needs AMLCP_PROJECT ... and AMLCP_ACCOUNT_ID` | The aws backend needs both variables (the instance sets them itself). For a local test against S3 set both, with `AMLCP_BACKEND=aws`. |
| `ModuleNotFoundError` for streamlit, pandas or others | You used the system Python. Use `.venv/bin/python` and `.venv/bin/streamlit`, or run `source .venv/bin/activate` first. |
| `python3.12: command not found` | Install Python 3.12 (for example with your package manager, or pyenv) and repeat section 4. |

## 13. Reference

### Environment variables

| Variable | Effect |
|---|---|
| `AMLCP_BACKEND` | Overrides `backend`: `local`, or `aws` for data from S3 and audit copies in S3. |
| `AMLCP_LLM_PROVIDER` | Overrides `llm_provider`: `mock`, `openrouter`, `gemini` or `anthropic`. |
| `AMLCP_PROJECT`, `AMLCP_ACCOUNT_ID` | Derive the bucket names `<project>-raw\|curated\|eval\|audit-<account>`. Both are required for backend `aws` and both must be valid (project as in section 9, account 12 digits). Unneeded locally. |
| `AWS_DEFAULT_REGION` | Overrides `region` (default `us-east-1`). |
| `OPENROUTER_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY` | The provider key. Checked first; if unset, the key is read from Secrets Manager. |
| `AMLCP_OPENROUTER_SECRET_NAME`, `AMLCP_GEMINI_SECRET_NAME`, `AMLCP_ANTHROPIC_SECRET_NAME` | Override the secret names (defaults `aml-copilot/openrouter-api-key`, `aml-copilot/gemini-api-key`, `aml-copilot/anthropic-api-key`). |
| `AMLCP_CONFIG` | Path of another config file for the app and `audit.verify`. |
| `AMLCP_TOOLS` | `local` (the tools in `tools/`) or `stub` (contract samples). |
| `AMLCP_LLM_CACHE` | `off` turns off the model response cache. |

Variables for `infra/deploy.sh`: `PROJECT` (required), `AWS_PROFILE` (optional; else the default
credential chain), `AWS_DEFAULT_REGION` (default `us-east-1`) and `OPENROUTER_SECRET_NAME`
(default `aml-copilot/openrouter-api-key`).

### `config.json` keys

| Key | Default | Meaning |
|---|---|---|
| `backend` | `local` | `local` or `aws` |
| `llm_provider` | `mock` | `mock`, `openrouter`, `gemini`, `anthropic` |
| `region` | `us-east-1` | AWS region |
| `prompt_version` | `v2` | `v1` or `v2` (`v2` uses adverse media) |
| `confidence_threshold` | `0.7` | Below this the result needs review |
| `media_screening` | `true` | Adverse media signal on or off |
| `data_dir`, `typology_dir`, `media_dir` | `data/sample`, `typology`, `media` | Input folders |
| `audit_dir`, `cache_dir` | `audit_local`, `.cache` | Audit log and model cache folders |
| `providers.<name>` | | Per provider: `base_url`, `model_id`, `api_key_env`, `secret_name`, `max_tokens`, `rpm` |
| `model_id`, `anthropic_secret_name` | | Settings of the `anthropic` provider |

Relative folders are resolved against the repository root.

### Repository layout

| Folder | Contents |
|---|---|
| `app/` | Streamlit UI |
| `agent/` | Investigation pipeline, prompts, LLM providers, validator |
| `tools/` | The deterministic tools: data access, signals, typology search, media screening |
| `audit/` | Hash-chained audit log and verifier |
| `eval/` | Evaluation harness and committed results |
| `data_gen/`, `data/sample/` | Synthetic data generator and its output |
| `typology/`, `media/` | Six typology documents and the synthetic news corpus |
| `contracts/` | JSON schemas and samples |
| `infra/` | CloudFormation template (`stack.yaml`), `deploy.sh`, `teardown.sh`, `ec2_bootstrap.sh` |
| `scripts/` | `test_llm.py`, a one-prompt provider check |
| `docs/` | This guide, the demo script, architecture and problem statement |

### Logs

Application log lines carry alert IDs, step names, counts and timings only, never customer data.
Locally they appear in the terminal that runs Streamlit. On the instance:
`sudo journalctl -u amlcp -n 100`. The instance runs Streamlit on `127.0.0.1:8501` as the systemd
service `amlcp` from `/opt/amlcp`, with its settings in `/etc/amlcp.env`.
