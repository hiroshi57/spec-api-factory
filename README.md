# Spec API Factory（設計書を書くと API ができる・Python 版）

設計書（YAML）を1本書くと、チェック → コード生成 → 検収 → dev → 本番 まで自動で進む仕組みです。
[api-factory](https://github.com/MIERAI/api-factory)（MIT ライセンス・Go）の考え方を借りて、
**Python（FastAPI）＋ Postgres** で作り直しました。

```
① ゲート         ② 生成              ③ 検収                               ④ dev          ⑤ 本番
設計書の機械      決まった形で         例 / 型テスト / 差分テスト /           Cloud Run      人が承認して
チェック＋AI審査  SQL と API を作る     同時アクセス / 計算関数 / 変異テスト   10分様子見     切り替え・失敗なら自動で戻す
                （AIは書かない）     （合否はここだけで決める）
```

## 守っている約束

- **生成物は手で直さない。** 直すときは設計書を変えて作り直す（`factory stale` が手直しを見つけて CI を止める）。
- **決まった形は AI に書かせない。** 一覧・取得・集計・登録・更新・削除はテンプレートから毎回同じコードを作る。
- **AI が書くのは純粋関数だけ。** DB・ファイル・ネットワーク・状態に触れたら経路のゲートで落ちる。
- **合否はゲート・検収だけで決める。** AI の「できました」も、AI 審査の「問題なし」も、コードの合否には使わない。
- **決まった形に収まらないもの**は逃げ道 `kind: sql` で直接 SQL を書く。逃げ道の割合は `factory stats` で見る。

## 使い方

```sh
make install
make db-up          # 手元の Postgres（ポート 55432）
make loop           # = 生成 → 検収
make run            # http://localhost:8080/docs で API を試せる
```

| コマンド | すること |
|---|---|
| `python -m factory new list ListX --source 表` | 設計書のひな形を作る |
| `python -m factory check` | ① ゲート。エラーは止める、注意（0件の例が無い 等）は PR に出す |
| `python -m factory review [--changed origin/main]` | AI 審査（`ANTHROPIC_API_KEY`）。質問があれば止める |
| `python -m factory answer ListX R1-F1=2` | AI 審査の質問に答える（番号・`"文"`・`keep:"いまの動き"`） |
| `python -m factory implement` | 計算関数を AI に書かせ、ゲートと例を通ったものだけ保存（最大3回やり直し） |
| `python -m factory generate` | ② `db/schema.sql`・`app/generated/*.py`・`docs/api-catalog.md` を作る |
| `python -m factory stale` | 生成物が設計書と合っているか |
| `python -m factory verify [API名] [--seeds 3]` | ③ 検収。結果は `.factory/verify-report.md` |
| `python -m factory perf [--rows 200000] [--url URL]` | 大量データでの p50/p95/p99 と実行計画。目標は `perf.yaml` |
| `python -m factory stats` | 種類ごとの本数と逃げ道の割合 |
| `python -m factory migrate` | `DATABASE_URL` の DB にテーブルを作る（足すだけ） |

## 作れる API

`domain/*.yaml` にテーブル、`design/<領域>/<API名>.yaml` に API を書きます。例は `design/ads/` に10本あります。
人が読む一覧は `docs/api-catalog.md`（自動生成）。

| 種類 `kind` | できること | 例 |
|---|---|---|
| `list` | 一覧。絞り込み（eq / in / 以上・以下 / 前方一致）・並び・ページ送り | `ListAdDailyStats`・`ListActiveClients` |
| `get` | 主キーで1件。無ければ 404 | `GetClient` |
| `aggregate` | グループごとの合計・件数・種類数・最小・最大、率（分母0なら null）、順位（RANK）、上位 N 件 | `SummarizeAdStatsByMedia`・`TopCampaignsByCost` |
| `create` | 登録。一意の重複は 409、参照先が無ければ 422、`idempotent: true` で Idempotency-Key（二重登録しない） | `CreateClient` |
| `update` | 送った項目だけ更新。`lock` で楽観ロック（版が古ければ 409） | `UpdateClient` |
| `delete` | 削除。ほかの表から参照されていれば 409 IN_USE。楽観ロック | `DeleteClient` |
| `sql` | 逃げ道。SQL を直接書く（検収は例だけ） | — |

共通で使えるもの:

- `lookup`: 多対一の関連テーブルから項目を付け足す（LEFT JOIN。親が無ければ null）。出力・絞り込み・グループに使える
- `buckets`: 日付を月・週（月曜はじまり）に区切る
- `computes`: AI が実装する計算関数（例: CPA を「良・普通・要改善」に分ける）。`rule` と例を3つ以上書く
- `descriptions` / 各項目の `description`: OpenAPI（`/docs`）と API 一覧に出る
- `examples`: 準備データ・入力・期待する出力。登録・更新・削除は `expect_state`（実行後のテーブル）と `steps`（続けて呼ぶ）も書ける

列の制約（`domain` の `min`・`max`・`max_length`・`enum`・`precision`/`scale`）から、入力の検査（422）が自動で付きます。

## 検収の中身

| テスト | 内容 |
|---|---|
| 例 | 設計書の「この入力ならこの出力（と実行後のテーブル）」 |
| 型テスト | 型・範囲・桁数・長さから自動で作る不正な入力（必須なし・null・型違い・bigint 超え・小数の桁超え・NaN・長すぎる文字・NUL 文字・選択肢外・個数超え・ページ範囲外・JSON でない・大きすぎる本文）が 422 / 413 になるか |
| 差分テスト | ランダムな準備データと入力で、生成 API と**参照実装**（設計書の意味を Python で直接計算。SQL とは別の作り）を突き合わせる。登録・更新・削除は実行後のテーブル全体も比べる。既定は 100 データ × 5 入力 = 500 件／シード |
| 同時アクセス | 同じ版で8本同時に更新 → 成功は1本だけ／同じ Idempotency-Key で8本同時に登録 → 1件だけ・全員同じ答え／同じコードで8本 → 1本だけ成功／参照系を並行に呼んでも答えがずれない |
| 計算関数 | 経路のゲート（AST）・例・どんな入力でも落ちないか・呼ぶたびに同じか・関数の変異テスト |
| 変異テスト | 生成コード（SQL と Python）を1か所ずつ壊し（比較・条件・並び・NULL の位置・照合順序・集計・丸め・順位・ページ・LEFT JOIN・版・行ロック など）、上のテストが気づくか。**見逃しがあればテストが足りない**ので失敗 |

テスト用のデータは、同じ値・0・NULL・境界の値（最大・最小・桁いっぱい・長い文字・`'`・`%`・`_`・`\`・絵文字・全角・SQL っぽい文字列・年またぎの日付）・親の無い行がよく出るように作ります。
検収用の DB は、本番に近い日本語の照合順序（ICU ja-JP）で自動的に作ります（照合順序が C の DB では「文字コード順」の指定が抜けても気づけないため）。

### 検収で見つけて直したもの（作る途中で）

- 桁の大きい率で小数が消える（`ROUND(a / b)` は割り算の時点で有効数字16桁ほどに丸まる）→ 整数の割り算と余りで正確に四捨五入する `factory_round_div` に変えた
- 版が bigint の最大値のとき +1 であふれる → 422 OUT_OF_RANGE を返すことを参照実装でも決めた
- 生成コードに使われない枝（冪等でない API の冪等処理など）が残っていた → テンプレートで出さないようにした
- 文字の並びを照合順序 C の DB でしか試していなかった → ICU ja-JP の DB で検収するようにした

## 本番の運用

| もの | 内容 |
|---|---|
| 接続 | 接続プール（`DB_POOL_MAX` など）。参照は読み取り専用、登録・更新・削除は1つのトランザクション。`DB_STATEMENT_TIMEOUT_MS`（既定5秒）を超えたら 503 |
| エラーの形 | いつも `{"error": {"code", "message", "field"?, "details"?, "request_id"}}` |
| ログ | 1行 JSON（Cloud Logging がそのまま読める `severity`・`httpRequest`）。`X-Request-Id` を引き継ぐ |
| メトリクス | `/metrics`（Prometheus）: リクエスト数・時間の分布・DB の時間・返した行数 |
| トレース | `OTEL_EXPORTER_OTLP_ENDPOINT` を設定し `requirements-otel.txt` を入れると OpenTelemetry で送る（Cloud Trace / Jaeger） |
| 健康確認 | `/healthz`（版番号つき）・`/readyz`（DB につながるか） |
| 認証 | `AUTH_MODE` 必須。`token` = Bearer（サーバーは SHA-256 だけ持つ・カンマ区切りで入れ替え可）／`none` = 基盤に任せる |
| 性能 | `factory perf` で大量データの p95/p99 と実行計画（大きな表の全件読みは不合格）。索引は設計書の絞り込みから自動で作る |

### CI / デプロイ（GitHub Actions + Cloud Run）

| ワークフロー | いつ | すること |
|---|---|---|
| `spec-pr.yml` | 設計書の PR | 工場のテスト → ゲート → AI 審査 → 試しに生成して検収 → 結果を PR にコメント |
| `generate.yml` | 設計書が main に入った | 生成物の PR を自動で開く（本文に API 一覧の差分）。同じ実行で検収 |
| `verify.yml` | 生成物の PR / main / 毎月2日 | `stale` ＋ 検収（PR は1シード、main と毎月は3シード）＋ main と毎月は性能 |
| `deploy.yml` | main の検収が通った | dev へ → 10分様子見（healthz・readyz・5xx の割合）→ **人が承認**して本番へ |

`scripts/deploy_cloudrun.sh`（手元でも CI でも同じ）: イメージ → テーブル作成ジョブ → 新しい版を通信なしで出す →
版・DB・認証・読み取り1本を確かめる → 切り替え → **切り替え後にもう一度確かめ、だめなら前の版へ自動で戻す**。
手で戻すときは `ENV=prod scripts/rollback.sh [リビジョン]`。

GCP 側の準備（初回だけ）:

1. Artifact Registry・Cloud SQL（Postgres 16）を作る
2. Secret Manager に `<SERVICE_PREFIX>-dev-database-url`・`<SERVICE_PREFIX>-dev-auth-token-sha256`（prod も同様）を入れる
3. GitHub の Workload Identity 連携を作り、変数に `GCP_PROJECT` `GCP_REGION` `AR_REPO` `SERVICE_PREFIX` `RUN_SA` `GCP_WIF_PROVIDER` `GCP_DEPLOY_SA`（Cloud SQL なら `CLOUDSQL_INSTANCE_DEV` / `_PROD`）を入れる
4. シークレットに `SMOKE_TOKEN_DEV` / `SMOKE_TOKEN_PROD`（確認用の読み取りトークン）、AI を使うなら `ANTHROPIC_API_KEY`
5. GitHub の environment `production` に承認者を設定する

変数が無いあいだ、デプロイはとばされます。

## まだ無いもの・確かめていないもの

- 実際の GitHub Actions・Cloud Run での実行（ワークフローは YAML の構文だけ確認）
- Docker イメージのビルド（作った環境から Docker Hub に届かなかった。代わりに、イメージと同じ中身＝`app/` と `requirements.txt` だけで起動して確かめた）
- AI 審査・`implement` の本物のモデルでの実行（偽のモデルで周回の決まりはテスト済み）
- 明細の入れ子（一対多）・複数の表への書き込みをまとめたコマンド・ファイル ⇔ テーブルの変換
