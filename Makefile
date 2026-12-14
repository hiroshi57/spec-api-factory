# よく使うコマンド
DB ?= postgresql://app@localhost:55432/factory

db-up:        ## 手元の Postgres（Docker）
	docker run -d --name factory-pg -p 55432:5432 -e POSTGRES_USER=app -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_DB=factory postgres:16

install:
	pip install -r requirements-dev.txt

check:        ## ① 設計書のゲート
	python -m factory check

gen:          ## ② 生成
	python -m factory generate

verify:       ## ③ 検収
	FACTORY_TEST_DATABASE_URL=$(DB) python -m factory verify

loop: gen verify   ## 設計書を書いたらこれ1本

test:
	python -m pytest -q tests

run:          ## 手元で起動（認証なし）
	DATABASE_URL=$(DB) AUTH_MODE=none uvicorn --factory app.main:create_app --reload --port 8080

perf:         ## 大量データでの速さ
	FACTORY_TEST_DATABASE_URL=$(DB) python -m factory perf

review:       ## AI 審査（ANTHROPIC_API_KEY）
	python -m factory review --changed origin/main

all: test loop perf   ## 手元で CI と同じことを全部
