#!/usr/bin/env bash
# Delete the stack named by PROJECT. Empties its raw, curated and eval buckets first.
# The audit bucket is retained: Object Lock (governance, 7 days) keeps events until retention ends.
#   PROJECT=my-aml infra/teardown.sh        asks for confirmation
#   PROJECT=my-aml infra/teardown.sh --yes  no prompt
# PROJECT has no default: 3 to 21 characters, lowercase letters, digits and hyphens, starting with a
# letter. Every name below comes from PROJECT, and the guards run before any AWS call.
# AWS_PROFILE (optional, else the default credential chain) and AWS_DEFAULT_REGION (default us-east-1)
# come from the environment.
set -euo pipefail

PROJECT="${PROJECT:-}"
if [[ -z "$PROJECT" ]]; then
  echo "ERROR: PROJECT is not set. Example: PROJECT=my-aml infra/teardown.sh" >&2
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
STACK="${PROJECT}"

export AWS_DEFAULT_REGION="${AWS_DEFAULT_REGION:-us-east-1}"

ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
echo "This deletes stack '${STACK}' in account ${ACCOUNT} (${AWS_DEFAULT_REGION}) and empties these buckets:"
for kind in raw curated eval; do echo "  ${PROJECT}-${kind}-${ACCOUNT}"; done
echo "The audit bucket ${PROJECT}-audit-${ACCOUNT} is kept."
if [[ "${1:-}" != "--yes" ]]; then
  read -r -p "Type the account id to continue: " answer
  [[ "$answer" == "$ACCOUNT" ]] || { echo "Aborted."; exit 1; }
fi

empty_bucket() {
  local b="$1"
  aws s3api head-bucket --bucket "$b" 2>/dev/null || { echo "  $b does not exist, skipping"; return; }
  echo "  emptying $b"
  python3 - "$b" <<'PY'
import sys, boto3
b = sys.argv[1]
s3 = boto3.client("s3")
for page in s3.get_paginator("list_object_versions").paginate(Bucket=b):
    objs = [{"Key": o["Key"], "VersionId": o["VersionId"]}
            for o in page.get("Versions", []) + page.get("DeleteMarkers", [])]
    for i in range(0, len(objs), 1000):
        s3.delete_objects(Bucket=b, Delete={"Objects": objs[i:i + 1000], "Quiet": True})
PY
}

for kind in raw curated eval; do
  empty_bucket "${PROJECT}-${kind}-${ACCOUNT}"
done

aws cloudformation delete-stack --stack-name "$STACK"
aws cloudformation wait stack-delete-complete --stack-name "$STACK"
echo "Stack ${STACK} deleted. Audit bucket ${PROJECT}-audit-${ACCOUNT} remains until you remove it after the retention period."
