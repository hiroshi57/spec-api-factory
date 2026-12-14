#!/usr/bin/env bash
# Cloud Run へ出す（CI からも手元からも同じスクリプト）。
#   使い方: ENV=dev scripts/deploy_cloudrun.sh   （ENV=prod で本番）
# 必要な環境変数: GCP_PROJECT GCP_REGION AR_REPO SERVICE_PREFIX RUN_SA
# 任意: SMOKE_TOKEN（読み取りの API を1本呼んで確かめる）・CLOUDSQL_INSTANCE（project:region:instance）
# 前提: Secret Manager に <サービス名>-database-url と <サービス名>-auth-token-sha256 がある
#
# 流れ: イメージ → テーブル作成ジョブ → 新しい版（通信なし）→ /healthz・/readyz・認証・読み取り1本
#       → 通信を切り替え → 切り替え後にもう一度確かめる → だめなら前の版へ自動で戻す
set -euo pipefail

ENV="${ENV:?ENV=dev か prod}"
SERVICE="${SERVICE_PREFIX:?}-${ENV}"
VERSION="${APP_VERSION:-$(git rev-parse --short HEAD)}"
REG="${GCP_REGION:?}-docker.pkg.dev/${GCP_PROJECT:?}/${AR_REPO:?}"
IMAGE="${REG}/api:${VERSION}"
MIGRATE_IMAGE="${REG}/migrate:${VERSION}"
SQL_ARGS=()
[ -n "${CLOUDSQL_INSTANCE:-}" ] && SQL_ARGS=(--set-cloudsql-instances "$CLOUDSQL_INSTANCE")

log() { echo "== $*"; }

check() {  # check URL ラベル: 版・DB・認証・（あれば）読み取り1本
  local url="$1" label="$2" got code
  got=$(curl -fsS --retry 5 --retry-delay 3 --retry-all-errors -D - "$url/healthz" -o /dev/null | tr -d '\r' | awk -F': ' 'tolower($1)=="x-app-version"{print $2}')
  [ "$got" = "$VERSION" ] || { echo "[$label] 版が違う: '$got'（期待 $VERSION）"; return 1; }
  curl -fsS --retry 3 --retry-delay 3 --retry-all-errors "$url/readyz" >/dev/null || { echo "[$label] /readyz 失敗（DB につながらない）"; return 1; }
  code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$url/rpc/GetClient" -H 'content-type: application/json' -d '{"id":1}')
  [ "$code" = 401 ] || { echo "[$label] 認証なしで 401 にならない: $code"; return 1; }
  if [ -n "${SMOKE_TOKEN:-}" ]; then
    code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$url/rpc/ListActiveClients" -H "Authorization: Bearer $SMOKE_TOKEN" -H 'content-type: application/json' -d '{"page_size":1}')
    [ "$code" = 200 ] || { echo "[$label] 読み取りの API が $code"; return 1; }
  fi
  echo "[$label] OK"
}

log "イメージ（同じコミットは1回だけ作る）"
if ! gcloud artifacts docker images describe "$IMAGE" >/dev/null 2>&1; then
  docker build --build-arg APP_VERSION="$VERSION" -t "$IMAGE" .
  docker build -f Dockerfile.migrate -t "$MIGRATE_IMAGE" .
  docker push "$IMAGE"
  docker push "$MIGRATE_IMAGE"
fi

log "テーブル作成（Cloud Run ジョブ。足すだけで、消さない）"
gcloud run jobs deploy "${SERVICE}-migrate" --image "$MIGRATE_IMAGE" --region "$GCP_REGION" "${SQL_ARGS[@]}" \
  --service-account "${RUN_SA:?}" --set-secrets "DATABASE_URL=${SERVICE}-database-url:latest" --max-retries 0 --quiet
gcloud run jobs execute "${SERVICE}-migrate" --region "$GCP_REGION" --wait

FIRST=0
gcloud run services describe "$SERVICE" --region "$GCP_REGION" >/dev/null 2>&1 || FIRST=1
PREV=""
[ "$FIRST" = 0 ] && PREV=$(gcloud run services describe "$SERVICE" --region "$GCP_REGION" \
  --format 'value(status.traffic[0].revisionName)')
TAG="v-${VERSION}"
ARGS=(--image "$IMAGE" --region "$GCP_REGION" --service-account "$RUN_SA" "${SQL_ARGS[@]}"
  --set-env-vars "AUTH_MODE=token,APP_VERSION=${VERSION},DB_POOL_MAX=${DB_POOL_MAX:-10}"
  --set-secrets "DATABASE_URL=${SERVICE}-database-url:latest,AUTH_TOKEN_SHA256=${SERVICE}-auth-token-sha256:latest"
  --concurrency "${RUN_CONCURRENCY:-40}" --max-instances "${RUN_MAX_INSTANCES:-10}" --timeout 30
  --allow-unauthenticated --quiet)

log "新しい版を出す（まだ通信は流さない）"
if [ "$FIRST" = 1 ]; then
  gcloud run deploy "$SERVICE" "${ARGS[@]}"   # 初回は --no-traffic が使えない
  URL=$(gcloud run services describe "$SERVICE" --region "$GCP_REGION" --format 'value(status.url)')
  check "$URL" "初回"
  echo "deployed ${SERVICE} ${VERSION}（初回）"
  exit 0
fi
gcloud run deploy "$SERVICE" "${ARGS[@]}" --no-traffic --tag "$TAG"
TAG_URL=$(gcloud run services describe "$SERVICE" --region "$GCP_REGION" --format json \
  | python3 -c "import sys,json;print([t['url'] for t in json.load(sys.stdin)['status']['traffic'] if t.get('tag')=='${TAG}'][0])")

log "新しい版を確かめる（読むだけ）: $TAG_URL"
check "$TAG_URL" "切り替え前"

log "通信を新しい版へ切り替え（前の版: ${PREV:-なし}）"
gcloud run services update-traffic "$SERVICE" --region "$GCP_REGION" --to-tags "${TAG}=100" --quiet
URL=$(gcloud run services describe "$SERVICE" --region "$GCP_REGION" --format 'value(status.url)')
if ! check "$URL" "切り替え後"; then
  log "切り替え後の確認に失敗。前の版 ${PREV} に戻します"
  gcloud run services update-traffic "$SERVICE" --region "$GCP_REGION" --to-revisions "${PREV}=100" --quiet
  exit 1
fi
echo "deployed ${SERVICE} ${VERSION}（前の版 ${PREV}）"
echo "PREV_REVISION=${PREV}" >> "${GITHUB_ENV:-/dev/null}"
