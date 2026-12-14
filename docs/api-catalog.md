<!-- 自動生成（python -m factory generate）。手で直さない。 -->
# API 一覧

| API | 種類 | 内容 | 担当 |
|---|---|---|---|
| [CreateClient](#createclient) | 登録 | クライアントを登録する（同じ Idempotency-Key なら二重登録しない） | レポート開発 |
| [DeleteClient](#deleteclient) | 削除 | クライアントを削除する（実績が残っていれば消さない・楽観ロック） | レポート開発 |
| [GetClient](#getclient) | 1件取得 | クライアントを1件返す。無ければ 404 | レポート開発 |
| [ListActiveClients](#listactiveclients) | 一覧 | 稼働中のクライアントを名前順で一覧にする | レポート開発 |
| [ListAdDailyStats](#listaddailystats) | 一覧 | クライアントの広告実績を日別・キャンペーン別に一覧で返す（クライアント名つき） | レポート開発 |
| [SummarizeAdStatsByMedia](#summarizeadstatsbymedia) | 集計 | クライアントの期間内の広告実績を媒体ごとに合計し、CTR・CPA・ROAS・費用の順位・CPA の評価も返す | レポート開発 |
| [SummarizeMonthlyCostByClient](#summarizemonthlycostbyclient) | 集計 | 月ごと・クライアントごとの広告費と CV（クライアント名・業種つき） | 経営企画 |
| [SummarizeWeeklyStats](#summarizeweeklystats) | 集計 | クライアントの週ごと（月曜はじまり）の表示・クリック・費用 | レポート開発 |
| [TopCampaignsByCost](#topcampaignsbycost) | 集計 | 期間内で費用の多いキャンペーンの上位5件 | レポート開発 |
| [UpdateClient](#updateclient) | 更新 | クライアントを更新する（送った項目だけ変える・楽観ロック） | レポート開発 |

## CreateClient

`POST /rpc/CreateClient` — 登録（表 `clients`）

クライアントを登録する（同じ Idempotency-Key なら二重登録しない）

営業管理から新規クライアントを登録する。通信が切れて再送されても1件だけ作られるよう、
Idempotency-Key ヘッダーを必須にする。クライアントコードが既にあれば 409。

**入力**

| 名前 | 型 | 必須 | 条件 | 説明 |
|---|---|---|---|---|
| client_code | text | ○ | client_code | 社内のクライアントコード（重複不可） |
| client_name | text | ○ | client_name | クライアント名 |
| industry | text |  | industry | 業種 |
| is_active | bool | ○ | is_active | 稼働中か |

ヘッダー `Idempotency-Key` が必須（同じキー＋同じ内容の再送は、前と同じ結果を返す）。

楽観ロック: 読んだときの `version` を送る。ほかの人が先に更新していれば 409 VERSION_CONFLICT。

**出力**

| 名前 | 型 | null あり | 説明 |
|---|---|---|---|
| id | int |  | クライアントID（自動採番） |
| client_code | text |  | 社内のクライアントコード（重複不可） |
| client_name | text |  | クライアント名 |
| industry | text | ○ | 業種 |
| is_active | bool |  | 稼働中か |
| version | int |  | 楽観ロックの版（更新のたびに +1） |

**エラー**: 401 UNAUTHORIZED、422 VALIDATION、409 DUPLICATE、422 REFERENCE_NOT_FOUND

例: 4 件（`design/ads/CreateClient.yaml`）

## DeleteClient

`POST /rpc/DeleteClient` — 削除（表 `clients`）

クライアントを削除する（実績が残っていれば消さない・楽観ロック）

誤って作ったクライアントを消す。広告実績から参照されていれば 409 IN_USE（実績が孤立しないように）。

**入力**

| 名前 | 型 | 必須 | 条件 | 説明 |
|---|---|---|---|---|
| id | int | ○ | id | クライアントID（自動採番） |
| version | int | ○ | version | 楽観ロックの版（更新のたびに +1） |

楽観ロック: 読んだときの `version` を送る。ほかの人が先に更新していれば 409 VERSION_CONFLICT。

**エラー**: 401 UNAUTHORIZED、422 VALIDATION、404 NOT_FOUND、409 VERSION_CONFLICT、409 IN_USE

例: 4 件（`design/ads/DeleteClient.yaml`）

## GetClient

`POST /rpc/GetClient` — 1件取得（表 `clients`）

クライアントを1件返す。無ければ 404

レポートの表紙にクライアント名を出す。更新画面では version を読んで、更新のときに送り返す。

**入力**

| 名前 | 型 | 必須 | 条件 | 説明 |
|---|---|---|---|---|
| id | int | ○ | id eq | クライアントID（自動採番） |

**出力**

| 名前 | 型 | null あり | 説明 |
|---|---|---|---|
| id | int |  | クライアントID（自動採番） |
| client_code | text |  | 社内のクライアントコード（重複不可） |
| client_name | text |  | クライアント名 |
| industry | text | ○ | 業種 |
| is_active | bool |  | 稼働中か |
| version | int |  | 楽観ロックの版（更新のたびに +1） |

**エラー**: 401 UNAUTHORIZED、422 VALIDATION、404 NOT_FOUND

例: 2 件（`design/ads/GetClient.yaml`）

## ListActiveClients

`POST /rpc/ListActiveClients` — 一覧（表 `clients`）

稼働中のクライアントを名前順で一覧にする

レポート作成画面のクライアント選択に使う。業種で絞れ、名前の前方一致で探せる。

**入力**

| 名前 | 型 | 必須 | 条件 | 説明 |
|---|---|---|---|---|
| industry | text |  | industry eq | 業種 |
| name_prefix | text |  | client_name prefix | クライアント名の先頭の文字（% や _ も文字として扱う） |
| page / page_size | int |  | 既定 100・最大 1000 件 | ページ送り |

**出力**

| 名前 | 型 | null あり | 説明 |
|---|---|---|---|
| id | int |  | クライアントID（自動採番） |
| client_code | text |  | 社内のクライアントコード（重複不可） |
| client_name | text |  | クライアント名 |
| industry | text | ○ | 業種 |

**いつも付く条件**: is_active = True

**並び**: client_name 昇順、id 昇順（文字は文字コード順。昇順は null が最後、降順は null が最初）

**エラー**: 401 UNAUTHORIZED、422 VALIDATION

例: 3 件（`design/ads/ListActiveClients.yaml`）

## ListAdDailyStats

`POST /rpc/ListAdDailyStats` — 一覧（表 `ad_daily_stats`）

クライアントの広告実績を日別・キャンペーン別に一覧で返す（クライアント名つき）

定例レポートの明細表に使う。削除済みの行は出さない。期間は両端を含む。

**入力**

| 名前 | 型 | 必須 | 条件 | 説明 |
|---|---|---|---|---|
| client_id | int | ○ | client_id eq | クライアントID |
| date_from | date | ○ | stat_date gte | 開始日（この日を含む） |
| date_to | date | ○ | stat_date lte | 終了日（この日を含む） |
| media | text |  | media in（最大 5 個） | 媒体 |
| campaign_prefix | text |  | campaign_name prefix | キャンペーン名の先頭 |
| page / page_size | int |  | 既定 50・最大 500 件 | ページ送り |

**出力**

| 名前 | 型 | null あり | 説明 |
|---|---|---|---|
| stat_date | date |  | 日付 |
| client_name | text | ○ | クライアント名（クライアントが無ければ null） |
| media | text |  | 媒体 |
| campaign_name | text |  | キャンペーン名 |
| impressions | int |  | 表示回数 |
| clicks | int |  | クリック数 |
| cost | decimal（小数2桁・文字列） |  | 広告費（円） |
| conversions | int |  | CV数 |

**いつも付く条件**: is_deleted = False

**並び**: stat_date 降順、media 昇順、id 昇順（文字は文字コード順。昇順は null が最後、降順は null が最初）

**エラー**: 401 UNAUTHORIZED、422 VALIDATION

例: 3 件（`design/ads/ListAdDailyStats.yaml`）

## SummarizeAdStatsByMedia

`POST /rpc/SummarizeAdStatsByMedia` — 集計（表 `ad_daily_stats`）

クライアントの期間内の広告実績を媒体ごとに合計し、CTR・CPA・ROAS・費用の順位・CPA の評価も返す

定例レポートの媒体別サマリー表に使う。分母が0のときの率は null。削除済みの行は数えない。

**入力**

| 名前 | 型 | 必須 | 条件 | 説明 |
|---|---|---|---|---|
| client_id | int | ○ | client_id eq | クライアントID |
| date_from | date | ○ | stat_date gte | 日付 |
| date_to | date | ○ | stat_date lte | 日付 |

**出力**

| 名前 | 型 | null あり | 説明 |
|---|---|---|---|
| media | text |  | 媒体 |
| impressions | int | ○ | 表示回数 |
| clicks | int | ○ | クリック数 |
| cost | decimal（小数2桁・文字列） | ○ | 広告費（円） |
| conversions | int | ○ | CV数 |
| revenue | decimal（小数2桁・文字列） | ○ | 売上の合計（全部未計測なら null） |
| days | int |  | 行数 |
| campaigns | int |  | キャンペーンの数 |
| ctr | decimal（小数4桁・文字列） | ○ | クリック率 |
| cpa | decimal（小数0桁・文字列） | ○ | CV 1件あたりの費用（円） |
| roas | decimal（小数2桁・文字列） | ○ | 費用1円あたりの売上 |
| cost_rank | int |  | 費用の多い順の順位（同じ額は同じ順位） |
| cpa_band | text | ○ | CPA の評価 |

**いつも付く条件**: is_deleted = False

**並び**: cost 降順、media 昇順（文字は文字コード順。昇順は null が最後、降順は null が最初）

**エラー**: 401 UNAUTHORIZED、422 VALIDATION

**計算 `cpa_band`**（AI が実装・例で検収）: CPA が null（CV が0）なら「計測なし」。 3000 円未満なら「良」、3000 円以上 10000 円未満なら「普通」、10000 円以上なら「要改善」。

例: 3 件（`design/ads/SummarizeAdStatsByMedia.yaml`）

## SummarizeMonthlyCostByClient

`POST /rpc/SummarizeMonthlyCostByClient` — 集計（表 `ad_daily_stats`）

月ごと・クライアントごとの広告費と CV（クライアント名・業種つき）

経営会議の月次資料用。以前は JOIN が要るので逃げ道（直接 SQL）で書いていたが、
lookup（多対一の付け足し）と buckets（月の区切り）で決まった形にできるようになった。

**入力**

| 名前 | 型 | 必須 | 条件 | 説明 |
|---|---|---|---|---|
| date_from | date | ○ | stat_date gte | 日付 |
| date_to | date | ○ | stat_date lte | 日付 |
| industry | text |  | industry eq | 業種で絞る |

**出力**

| 名前 | 型 | null あり | 説明 |
|---|---|---|---|
| month | date |  | 月（その月の1日） |
| client_id | int |  | クライアントID |
| client_name | text | ○ | クライアント名 |
| cost | decimal（小数2桁・文字列） | ○ | 広告費（円） |
| conversions | int | ○ | CV数 |
| cpa | decimal（小数0桁・文字列） | ○ |  |

**いつも付く条件**: is_deleted = False

**並び**: month 昇順、cost 降順、client_id 昇順、client_name 昇順（文字は文字コード順。昇順は null が最後、降順は null が最初）

**エラー**: 401 UNAUTHORIZED、422 VALIDATION

例: 3 件（`design/ads/SummarizeMonthlyCostByClient.yaml`）

## SummarizeWeeklyStats

`POST /rpc/SummarizeWeeklyStats` — 集計（表 `ad_daily_stats`）

クライアントの週ごと（月曜はじまり）の表示・クリック・費用

週次の定例で推移のグラフに使う。週は月曜はじまりで、年をまたぐ週もそのまま1つの週。

**入力**

| 名前 | 型 | 必須 | 条件 | 説明 |
|---|---|---|---|---|
| client_id | int | ○ | client_id eq | クライアントID |
| date_from | date | ○ | stat_date gte | 日付 |
| date_to | date | ○ | stat_date lte | 日付 |
| media | text |  | media in（最大 5 個） | 媒体 |

**出力**

| 名前 | 型 | null あり | 説明 |
|---|---|---|---|
| week | date |  | 週（その週の月曜日） |
| impressions | int | ○ | 表示回数 |
| clicks | int | ○ | クリック数 |
| cost | decimal（小数2桁・文字列） | ○ | 広告費（円） |
| ctr | decimal（小数4桁・文字列） | ○ |  |

**いつも付く条件**: is_deleted = False

**並び**: week 昇順（文字は文字コード順。昇順は null が最後、降順は null が最初）

**エラー**: 401 UNAUTHORIZED、422 VALIDATION

例: 2 件（`design/ads/SummarizeWeeklyStats.yaml`）

## TopCampaignsByCost

`POST /rpc/TopCampaignsByCost` — 集計（表 `ad_daily_stats`）

期間内で費用の多いキャンペーンの上位5件

定例レポートの「費用の多いキャンペーン TOP5」。同じ費用は同じ順位で、6位以降は出さない。

**入力**

| 名前 | 型 | 必須 | 条件 | 説明 |
|---|---|---|---|---|
| client_id | int | ○ | client_id eq | クライアントID |
| date_from | date | ○ | stat_date gte | 日付 |
| date_to | date | ○ | stat_date lte | 日付 |

**出力**

| 名前 | 型 | null あり | 説明 |
|---|---|---|---|
| campaign_name | text |  | キャンペーン名 |
| cost | decimal（小数2桁・文字列） | ○ | 広告費（円） |
| media_count | int |  | 使った媒体の数 |
| first_day | date | ○ | 期間内で最初に出稿した日 |
| rank | int |  |  |

**いつも付く条件**: is_deleted = False

**並び**: cost 降順、campaign_name 昇順（文字は文字コード順。昇順は null が最後、降順は null が最初）

**エラー**: 401 UNAUTHORIZED、422 VALIDATION

例: 2 件（`design/ads/TopCampaignsByCost.yaml`）

## UpdateClient

`POST /rpc/UpdateClient` — 更新（表 `clients`）

クライアントを更新する（送った項目だけ変える・楽観ロック）

管理画面の編集。画面で読んだときの version を送り、その間にほかの人が更新していたら 409 で止める。
送らなかった項目はそのまま。業種は null を送ると空にできる。

**入力**

| 名前 | 型 | 必須 | 条件 | 説明 |
|---|---|---|---|---|
| id | int | ○ | id | クライアントID（自動採番） |
| version | int | ○ | version | 読んだときの版 |
| client_code | text |  | client_code | 社内のクライアントコード（重複不可） |
| client_name | text |  | client_name | クライアント名 |
| industry | text |  | industry | 業種 |
| is_active | bool |  | is_active | 稼働中か |

楽観ロック: 読んだときの `version` を送る。ほかの人が先に更新していれば 409 VERSION_CONFLICT。

**出力**

| 名前 | 型 | null あり | 説明 |
|---|---|---|---|
| id | int |  | クライアントID（自動採番） |
| client_code | text |  | 社内のクライアントコード（重複不可） |
| client_name | text |  | クライアント名 |
| industry | text | ○ | 業種 |
| is_active | bool |  | 稼働中か |
| version | int |  | 楽観ロックの版（更新のたびに +1） |

**エラー**: 401 UNAUTHORIZED、422 VALIDATION、404 NOT_FOUND、409 VERSION_CONFLICT、409 DUPLICATE、422 REFERENCE_NOT_FOUND

例: 5 件（`design/ads/UpdateClient.yaml`）
