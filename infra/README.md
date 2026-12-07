# Infrastructure
The step-by-step guide is [docs/SETUP.md](../docs/SETUP.md). This page is the short reference.
One CloudFormation stack, named after `PROJECT`, in the region from `AWS_DEFAULT_REGION` (default `us-east-1`), in the account of your current AWS credentials.
| Resource | Notes |
|---|---|
| Buckets `<PROJECT>-raw-`, `-curated-`, `-eval-`, `-audit-<account>` | Block Public Access, SSE-S3, versioning, TLS-only policy |
| Audit bucket | Object Lock, governance mode, 7-day default retention. Retained when the stack is deleted |
| EC2 `t4g.small` | Amazon Linux 2023 arm64, no inbound security group rules, IMDSv2 required |
| Instance role | SSM core, read curated and the raw `bundle/` prefix, read/write audit and eval, read the OpenRouter and Gemini secrets (names are stack parameters) |
## Prerequisites
- AWS CLI v2 and a bash shell. Python 3 with `boto3` for `teardown.sh`.
- The Session Manager plugin for the AWS CLI (needed for port forwarding).
- The default VPC must have a public subnet. `deploy.sh` looks one up and stops if there is none.
- The OpenRouter key stored once as a secret, for example `aws secretsmanager create-secret --name aml-copilot/openrouter-api-key --secret-string <key>`. Use another name by setting `OPENROUTER_SECRET_NAME` when you run `deploy.sh`.
- Credentials from the default chain, or `AWS_PROFILE` set in the environment.
## Deploy
```bash
python -m data_gen.generate --seed 42 --out data/sample   # only if data/sample is missing
git commit ...                                             # the bundle is made from HEAD
PROJECT=my-aml bash infra/deploy.sh
```
`PROJECT` has no default: 3 to 21 characters, lowercase letters, digits and hyphens, starting with a letter.
`deploy.sh` runs in three steps: it creates the buckets and role without an instance, uploads the data
(`labels.parquet` goes to the eval bucket, the other tables to `curated/data/`), the typologies, the adverse-media corpus and a
`git archive` of HEAD as `raw/bundle/amlcp.zip`, then adds the instance. The instance downloads
`ec2_bootstrap.sh`, installs Python 3.12, unpacks the bundle into `/opt/amlcp`, builds a venv and starts
the `amlcp` systemd service (Streamlit on 127.0.0.1:8501, `AMLCP_BACKEND=aws`, `AMLCP_LLM_PROVIDER=openrouter`).
To ship new code or data to a running instance: commit, then `PROJECT=my-aml bash infra/deploy.sh --refresh`.
## Open the app (SSM port forwarding)
```bash
aws ssm start-session --target <instance-id> \
  --document-name AWS-StartPortForwardingSession --parameters 'portNumber=8501,localPortNumber=8501'
```
Then browse to http://localhost:8501. The instance id is printed by `deploy.sh` and is the `InstanceId` stack output.
Open a shell on the instance with `aws ssm start-session --target <instance-id>`. Useful commands:
`sudo systemctl status amlcp`, `sudo journalctl -u amlcp -n 100`.
## Teardown
```bash
PROJECT=my-aml bash infra/teardown.sh
```
The script empties the raw, curated and eval buckets and deletes the stack. Locked audit objects stay until the
7-day retention ends, so the audit bucket is kept. Remove it later by hand: delete all object versions
once the retention has passed (governance mode can also be bypassed by a user with
`s3:BypassGovernanceRetention`), then `aws s3 rb s3://<PROJECT>-audit-<account>`.
A redeploy after teardown fails on the name of the retained audit bucket. Either delete that bucket first
or deploy with a different `PROJECT`.
