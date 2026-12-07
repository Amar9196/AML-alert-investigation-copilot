#!/usr/bin/env bash
# Deploy the AML copilot stack and upload data, typologies and the repo bundle.
#
#   PROJECT=my-aml infra/deploy.sh            create or update everything
#   PROJECT=my-aml infra/deploy.sh --refresh  after the first deploy: re-upload data and bundle, then re-run the
#                              bootstrap on the running instance through SSM
#
# PROJECT has no default: 3 to 21 characters, lowercase letters, digits and hyphens, starting with a
# letter. It names the stack and the buckets (<PROJECT>-raw|curated|eval|audit-<account>).
# AWS_PROFILE (optional, else the default credential chain) and AWS_DEFAULT_REGION (default us-east-1)
# come from the environment. OPENROUTER_SECRET_NAME (default aml-copilot/openrouter-api-key) names the
# Secrets Manager secret that holds the OpenRouter key.
#
# Requires: aws cli v2, git, python3 (for data/ checks only). Run from any directory.
set -euo pipefail

export AWS_DEFAULT_REGION="${AWS_DEFAULT_REGION:-us-east-1}"
PROJECT="${PROJECT:-}"
if [[ -z "$PROJECT" ]]; then
  echo "ERROR: PROJECT is not set. Example: PROJECT=my-aml infra/deploy.sh" >&2
  exit 1
fi
if [[ ! "$PROJECT" =~ ^[a-z][a-z0-9-]{2,20}$ ]]; then
  echo "ERROR: PROJECT is invalid: use 3 to 21 characters, lowercase letters, digits and hyphens, starting with a letter." >&2
  exit 1
fi
case "$PROJECT" in
  aws|amazon|default|test|prod|dev)
    echo "ERROR: PROJECT is a reserved name. Choose another." >&2
    exit 1 ;;
esac
OPENROUTER_SECRET_NAME="${OPENROUTER_SECRET_NAME:-aml-copilot/openrouter-api-key}"
STACK="${PROJECT}"
REFRESH=0
[[ "${1:-}" == "--refresh" ]] && REFRESH=1

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
RAW="${PROJECT}-raw-${ACCOUNT}"
CURATED="${PROJECT}-curated-${ACCOUNT}"
EVAL="${PROJECT}-eval-${ACCOUNT}"
echo "Stack ${STACK}; buckets ${RAW}, ${CURATED}, ${EVAL}, ${PROJECT}-audit-${ACCOUNT}"
echo "Account ${ACCOUNT}, region ${AWS_DEFAULT_REGION}, profile ${AWS_PROFILE:-<default credential chain>}"

TABLES=(customers accounts counterparties transactions alerts)
for t in "${TABLES[@]}" labels; do
  [[ -f "data/sample/${t}.parquet" ]] || { echo "missing data/sample/${t}.parquet (run: python -m data_gen.generate --seed 42 --out data/sample)"; exit 1; }
done
git diff --quiet HEAD -- || echo "WARNING: uncommitted changes are not in the bundle (git archive uses HEAD)."

deploy_stack() {  # $1 = LaunchInstance true|false
  local vpc subnet
  vpc="$(aws ec2 describe-vpcs --filters Name=isDefault,Values=true --query 'Vpcs[0].VpcId' --output text)"
  [[ "$vpc" != "None" ]] || { echo "No default VPC in this region."; exit 1; }
  subnet="$(aws ec2 describe-subnets --filters Name=vpc-id,Values="$vpc" Name=default-for-az,Values=true \
            Name=map-public-ip-on-launch,Values=true --query 'Subnets[0].SubnetId' --output text)"
  [[ "$subnet" != "None" ]] || { echo "Default VPC has no public subnet."; exit 1; }
  aws cloudformation deploy --stack-name "$STACK" --template-file infra/stack.yaml \
    --capabilities CAPABILITY_NAMED_IAM --no-fail-on-empty-changeset \
    --parameter-overrides "Project=$PROJECT" "VpcId=$vpc" "SubnetId=$subnet" "LaunchInstance=$1" "OpenRouterSecretName=$OPENROUTER_SECRET_NAME"
}

upload() {
  echo "Uploading data, typologies and bundle"
  for t in "${TABLES[@]}"; do
    aws s3 cp "data/sample/${t}.parquet" "s3://${CURATED}/data/${t}.parquet" --only-show-errors
  done
  aws s3 cp data/sample/labels.parquet "s3://${EVAL}/labels.parquet" --only-show-errors
  aws s3 sync typology "s3://${CURATED}/typology" --exclude "*" --include "TYP-*.md" --delete --only-show-errors
  aws s3 cp media/media_corpus.json "s3://${CURATED}/media/media_corpus.json" --only-show-errors

  local tmp; tmp="$(mktemp -d)"
  git archive --format=zip -o "${tmp}/amlcp.zip" HEAD
  aws s3 cp "${tmp}/amlcp.zip" "s3://${RAW}/bundle/amlcp.zip" --only-show-errors
  aws s3 cp infra/ec2_bootstrap.sh "s3://${RAW}/bundle/ec2_bootstrap.sh" --only-show-errors
  rm -rf "$tmp"
}

if [[ $REFRESH -eq 0 ]]; then
  echo "Step 1/3: buckets and role (no instance yet)"
  deploy_stack false
  echo "Step 2/3: upload"
  upload
  echo "Step 3/3: instance"
  deploy_stack true
else
  upload
  IID="$(aws cloudformation describe-stacks --stack-name "$STACK" \
         --query "Stacks[0].Outputs[?OutputKey=='InstanceId'].OutputValue" --output text)"
  [[ -n "$IID" && "$IID" != "None" ]] || { echo "No instance in the stack. Run without --refresh."; exit 1; }
  CMD="aws s3 cp s3://${RAW}/bundle/ec2_bootstrap.sh /tmp/ec2_bootstrap.sh --region ${AWS_DEFAULT_REGION} && RAW_BUCKET=${RAW} AWS_REGION=${AWS_DEFAULT_REGION} AMLCP_PROJECT=${PROJECT} AMLCP_ACCOUNT_ID=${ACCOUNT} OPENROUTER_SECRET_NAME=${OPENROUTER_SECRET_NAME} bash /tmp/ec2_bootstrap.sh"
  CID="$(aws ssm send-command --instance-ids "$IID" --document-name AWS-RunShellScript \
         --parameters "commands=[\"${CMD}\"]" --query 'Command.CommandId' --output text)"
  echo "Bootstrap re-run started (command ${CID}). Check: aws ssm get-command-invocation --command-id ${CID} --instance-id ${IID}"
fi

IID="$(aws cloudformation describe-stacks --stack-name "$STACK" \
       --query "Stacks[0].Outputs[?OutputKey=='InstanceId'].OutputValue" --output text 2>/dev/null || true)"
cat <<EOF

Done. Instance: ${IID:-none}
Open the app through SSM port forwarding, then browse to http://localhost:8501 :
  aws ssm start-session --target ${IID:-<instance-id>} \\
    --document-name AWS-StartPortForwardingSession --parameters 'portNumber=8501,localPortNumber=8501'
EOF
