#!/bin/bash
# Runs on the EC2 instance (called from the user-data stub, or re-run through SSM by deploy.sh --refresh).
# Needs RAW_BUCKET, AWS_REGION, AMLCP_PROJECT and AMLCP_ACCOUNT_ID in the environment; optional
# OPENROUTER_SECRET_NAME and GEMINI_SECRET_NAME. Safe to run more than once.
set -euo pipefail

: "${RAW_BUCKET:?RAW_BUCKET not set}"
: "${AWS_REGION:?AWS_REGION not set}"
: "${AMLCP_PROJECT:?AMLCP_PROJECT not set}"
: "${AMLCP_ACCOUNT_ID:?AMLCP_ACCOUNT_ID not set}"
OPENROUTER_SECRET_NAME="${OPENROUTER_SECRET_NAME:-aml-copilot/openrouter-api-key}"
GEMINI_SECRET_NAME="${GEMINI_SECRET_NAME:-aml-copilot/gemini-api-key}"
APP_DIR=/opt/amlcp
APP_USER=amlcp

echo "[bootstrap] packages"
dnf install -y python3.12 python3.12-pip unzip

id "$APP_USER" >/dev/null 2>&1 || useradd --system --home-dir "$APP_DIR" --shell /sbin/nologin "$APP_USER"

echo "[bootstrap] bundle"
TMP="$(mktemp -d)"
aws s3 cp "s3://${RAW_BUCKET}/bundle/amlcp.zip" "${TMP}/amlcp.zip" --region "$AWS_REGION"
mkdir -p "$APP_DIR"
# keep the venv between runs, replace everything else
find "$APP_DIR" -mindepth 1 -maxdepth 1 ! -name .venv -exec rm -rf {} +
unzip -q -o "${TMP}/amlcp.zip" -d "$APP_DIR"
rm -rf "$TMP"

echo "[bootstrap] venv"
[[ -d "$APP_DIR/.venv" ]] || python3.12 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$APP_DIR/.venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt"
chown -R "$APP_USER":"$APP_USER" "$APP_DIR"

echo "[bootstrap] service"
cat > /etc/amlcp.env <<EOF
AMLCP_BACKEND=aws
AMLCP_LLM_PROVIDER=openrouter
AMLCP_PROJECT=${AMLCP_PROJECT}
AMLCP_ACCOUNT_ID=${AMLCP_ACCOUNT_ID}
AMLCP_OPENROUTER_SECRET_NAME=${OPENROUTER_SECRET_NAME}
AMLCP_GEMINI_SECRET_NAME=${GEMINI_SECRET_NAME}
AWS_DEFAULT_REGION=${AWS_REGION}
STREAMLIT_BROWSER_GATHER_USAGE_STATS=false
EOF
chmod 640 /etc/amlcp.env

cat > /etc/systemd/system/amlcp.service <<EOF
[Unit]
Description=AML alert investigation copilot (Streamlit)
After=network-online.target
Wants=network-online.target

[Service]
User=${APP_USER}
WorkingDirectory=${APP_DIR}
EnvironmentFile=/etc/amlcp.env
ExecStart=${APP_DIR}/.venv/bin/streamlit run app/main.py --server.address 127.0.0.1 --server.port 8501 --server.headless true
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable amlcp.service
systemctl restart amlcp.service
echo "[bootstrap] done"
