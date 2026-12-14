# 本番イメージ: 生成済みのコード（app/）だけを入れる。工場（factory/）と設計書は入れない。
FROM python:3.13-slim
WORKDIR /srv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
ARG APP_VERSION=dev
ENV APP_VERSION=${APP_VERSION} PORT=8080
RUN useradd -u 10001 appuser
USER appuser
CMD ["sh", "-c", "exec uvicorn --factory app.main:create_app --host 0.0.0.0 --port ${PORT} --no-access-log --timeout-graceful-shutdown 20"]
