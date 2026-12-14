#!/usr/bin/env bash
# 手で前の版に戻す。  ENV=prod scripts/rollback.sh [リビジョン名]（省略時は1つ前）
set -euo pipefail
SERVICE="${SERVICE_PREFIX:?}-${ENV:?}"
REV="${1:-$(gcloud run revisions list --service "$SERVICE" --region "${GCP_REGION:?}" --format 'value(metadata.name)' --sort-by '~metadata.creationTimestamp' | sed -n 2p)}"
echo "== ${SERVICE} の通信を ${REV} に戻します"
gcloud run services update-traffic "$SERVICE" --region "$GCP_REGION" --to-revisions "${REV}=100" --quiet
