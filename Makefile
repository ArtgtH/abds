.PHONY: run stop gen load schema kafka-schema setup teardown streamer-start streamer-stop airflow-wait demo-orphan demo-fix clean
.NOTPARALLEL:
.DEFAULT_GOAL := run

include .env.local
export CLICKHOUSE_HOST CLICKHOUSE_PORT CLICKHOUSE_HTTP_PORT CLICKHOUSE_USER CLICKHOUSE_PASSWORD CLICKHOUSE_DATABASE
export AIRFLOW_PORT AIRFLOW_USER AIRFLOW_PASSWORD

run:
	docker run --rm --user 0:0 --entrypoint sh \
		-v "$(CURDIR)/volume:/data" clickhouse/clickhouse-server:26.7 \
		-c 'mkdir -p /data/prometheus /data/grafana /data/airflow/logs /data/airflow/auth && chown "$$1:$$2" /data/prometheus /data/grafana && chown 50000:0 /data/airflow/logs /data/airflow/auth' \
		sh "$$(id -u)" "$$(id -g)"
	LOCAL_UID=$$(id -u) LOCAL_GID=$$(id -g) docker compose --env-file .env.local \
		up -d --build --wait --wait-timeout 240

stop:
	docker compose --env-file .env.local --profile streamer down

gen:
	python3 scripts/generate.py

load:
	python3 scripts/database.py load

schema:
	python3 scripts/database.py create

kafka-schema:
	python3 scripts/database.py kafka-schema

setup: schema kafka-schema gen load

teardown: streamer-stop
	python3 scripts/database.py drop

streamer-start:
	docker compose --env-file .env.local --profile streamer up -d --build streamer

streamer-stop:
	docker compose --env-file .env.local --profile streamer stop streamer

airflow-wait:
	python3 scripts/airflow_wait.py

demo-orphan:
	python3 scripts/database.py demo-orphan

demo-fix:
	python3 scripts/database.py demo-fix

clean:
	docker compose --env-file .env.local --profile streamer down -v
