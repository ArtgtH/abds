# Лабораторная работа №2

Кластер состоит из трёх шардов: `ch1/ch2`, `ch3/ch4`, `ch5/ch6`.
Три Keeper хранят метаданные репликации и очередь DDL. Kafka работает в KRaft.
FastAPI с Granian читает таблицы через Distributed-обёртки. HTTP-сервис
предоставляет чтения, а показания и платежи поступают через Kafka.

## Запуск

```bash
make run
make setup
make streamer-start
```

Адреса из `.env.local`: API — `http://localhost:18080`, Kafka UI —
`http://localhost:8080`, Grafana — `http://localhost:3000`
(`admin/admin`), Prometheus — `http://localhost:9090`.
ClickHouse публикует HTTP на `8123` и native-протокол на `9000`.

Если эти два порта заняты, можно переопределить их для локального запуска
и команд настройки:

```bash
make CLICKHOUSE_HTTP_PORT=18123 CLICKHOUSE_PORT=19000 run
make CLICKHOUSE_HTTP_PORT=18123 CLICKHOUSE_PORT=19000 setup
```

Продюсер запускается отдельным контейнером и возвращает управление сразу.
Он читает счета из `data/fact_invoice.csv`, формирует ежедневные показания
за 2023-11-01 … 2026-10-31 и перемежает их с платежами.
Kafka-клиент собирает сообщения в батчи, проверяет доставку и завершает отправку
по SIGTERM. Около 3% показаний получают корректировку с более поздним временем.
80% счетов оплачиваются одним платежом, 10% — двумя, 10% остаются без оплаты.

`make streamer-stop` останавливает отправку и дожидается доставки уже
поставленных в очередь сообщений. После окончания полного периода контейнер
завершается сам. Новый запуск воспроизводит период с начала, поэтому для
повторного полного прогона сначала выполните `make teardown` и `make setup`,
чтобы платежи не задублировались.

`make teardown` останавливает продюсер и удаляет таблицы, служебные пути
таблиц и задания DDL в Keeper, шесть топиков и их consumer groups.
`make stop` останавливает сервисы, сохраняя содержимое `volume/`.

## Таблицы и маршрутизация

Локальные таблицы создаются на всех узлах через `ON CLUSTER energosbyt`.
Путь в Keeper — `/clickhouse/tables/{shard}/<table>`, реплика — `{replica}`.
При `internal_replication=true` Distributed записывает блок в одну реплику
шарда, а реплицируемый движок доставляет его второй.

Для всех фактов ключ шардирования — `(realty_id - 1) % 3`.
Продюсер выбирает топик с номером `(realty_id - 1) % 3 + 1`.
Таким образом, версии показания и привязки остаются на одном шарде.

Для измерений используется `(id - 1) % 3`: записи равномерно распределяются,
версии одного тарифа и собственника остаются вместе. API читает справочники
через их собственные `_dist`-обёртки.

Ключи сортировки из лабы 1 сохранены: `id` для справочников,
`(id, valid_from)` для версий тарифов, `(realty_id, gauge_id)` для привязок,
`(realty_id, reading_date)` для показаний и `(realty_id, created_at)`
для счетов. Платежи также сортируются по `(realty_id, created_at)`:
API фильтрует их по объекту и возвращает последние первыми.
Партиционирование не задано: объём учебных данных невелик, а все версии
ключа должны попадать в одну область слияния.

CSV загружаются только для справочников, привязок и счетов. `make load`
очищает эти локальные таблицы на кластере, пишет через `_dist` синхронно
и дожидается репликации. Повторная загрузка не добавляет дубли и не затрагивает
показания или платежи из Kafka.

Только первые реплики `ch1/ch3/ch5` читают Kafka. На каждой — две Kafka-таблицы
и два материализованных представления в локальные fact-таблицы.
Вторая реплика получает данные через Keeper и журнал репликации.
Шесть групп `clickhouse_gauges_shard1..3` и
`clickhouse_payments_shard1..3` независимы.

Память каждого ClickHouse ограничена в Docker и в конфигурации сервера.
Kafka-потребители собирают блоки не больше 10 000 строк; очереди librdkafka
также ограничены, чтобы полный поток не вытеснял память HTTP-запросов.

## Проверки сценариев

Команды выполняются после `make setup`. Все запросы к Kafka идут через
`kafka-console-producer`; Kafka-таблицы напрямую не читаются.

### Размещение на шарде и репликация

```bash
printf '%s\n' '{"realty_id":1,"user_id":1,"tariff_id":1,"gauge_id":1001,"reading_date":"2026-10-01","day_kw":1250,"night_kw":300,"created_at":"2026-10-01 20:00:00"}' |
  docker compose --env-file .env.local exec -T energosbyt_kafka kafka-console-producer \
    --bootstrap-server localhost:9092 --topic gauges_shard1

docker compose --env-file .env.local exec -T energosbyt_ch1 clickhouse-client --query "
  SELECT hostName() AS host, count() AS rows
  FROM clusterAllReplicas('energosbyt', energosbyt.fact_meter_readings)
  WHERE realty_id = 1 AND created_at = '2026-10-01 20:00:00'
  GROUP BY host ORDER BY host"
```

После доставки запроса строки есть только на `energosbyt_ch1` и
`energosbyt_ch2`, по одной на каждой реплике.

### Корректировка и API

```bash
printf '%s\n' '{"realty_id":1,"user_id":1,"tariff_id":1,"gauge_id":1001,"reading_date":"2026-10-01","day_kw":1251,"night_kw":301,"created_at":"2026-10-01 21:00:00"}' |
  docker compose --env-file .env.local exec -T energosbyt_kafka kafka-console-producer \
    --bootstrap-server localhost:9092 --topic gauges_shard1

docker compose --env-file .env.local exec -T energosbyt_ch1 clickhouse-client --query "
  SELECT reading_date, day_kw, night_kw
  FROM energosbyt.fact_meter_readings_dist FINAL
  WHERE realty_id = 1 AND reading_date = '2026-10-01'"

curl 'http://localhost:18080/realty/1/readings?date_from=2026-10-01&date_to=2026-10-01'
```

SQL и HTTP возвращают одну актуальную запись с `day_kw=1251`,
`night_kw=301`; API сохраняет поля и формат дат лабы 1.

### Отказ второй реплики

```bash
docker compose --env-file .env.local stop energosbyt_ch2

printf '%s\n' '{"realty_id":1,"user_id":1,"price":100,"invoice_deadline":"2026-11-10","created_at":"2026-11-05 12:00:00"}' |
  docker compose --env-file .env.local exec -T energosbyt_kafka kafka-console-producer \
    --bootstrap-server localhost:9092 --topic payments_shard1

docker compose --env-file .env.local exec -T energosbyt_ch1 clickhouse-client --query "
  SELECT count() FROM energosbyt.fact_payments
  WHERE realty_id = 1 AND created_at = '2026-11-05 12:00:00'"

docker compose --env-file .env.local start energosbyt_ch2
docker compose --env-file .env.local exec -T energosbyt_ch2 clickhouse-client \
  --query 'SYSTEM SYNC REPLICA energosbyt.fact_payments'

docker compose --env-file .env.local exec -T energosbyt_ch1 clickhouse-client --query "
  SELECT hostName() AS host, count() AS rows
  FROM clusterAllReplicas('energosbyt', energosbyt.fact_payments)
  WHERE realty_id = 1 AND created_at = '2026-11-05 12:00:00'
  GROUP BY host ORDER BY host"
```

Первая реплика принимает платёж во время отказа второй. После восстановления
и синхронизации обе реплики содержат эту строку.

### Полный поток, платежи и собираемость

Для проверки полного периода запустите продюсер на чистой схеме и дождитесь
его завершения (`docker compose --env-file .env.local logs -f streamer`).
Затем проверьте состояние:

```sql
SELECT hostName() AS host, count() AS rows
FROM clusterAllReplicas('energosbyt', energosbyt.fact_meter_readings) FINAL
GROUP BY host ORDER BY host;

SELECT uniqExact(toStartOfMonth(reading_date)) AS months, count() AS readings
FROM energosbyt.fact_meter_readings_dist FINAL;

SELECT
    (SELECT sum(price) FROM energosbyt.fact_payments_dist) AS paid,
    (SELECT sum(price) FROM energosbyt.fact_invoice_dist) AS charged;

SELECT realty_id, invoice_deadline, count() AS payments, sum(price) AS paid
FROM energosbyt.fact_payments_dist
GROUP BY realty_id, invoice_deadline
HAVING payments >= 2
LIMIT 5;
```

Показания есть на всех трёх шардах, счётчики внутри каждой пары реплик совпадают.
Полный поток содержит 36 месяцев и 1 096 000 актуальных дневных показаний.
Есть счета с двумя платежами; `0 < paid < charged`.
Эндпоинт `GET /realty/1/payments?limit=10&offset=0` возвращает платежи
по убыванию времени и общее количество в `count`.

```bash
docker compose --env-file .env.local exec -T energosbyt_kafka kafka-consumer-groups \
  --bootstrap-server localhost:9092 --describe --all-groups
```

После завершения потока и обработки очереди lag шести групп равен нулю.

## Дашборд

Grafana автоматически получает источники Prometheus и ClickHouse, а также
дашборд `energosbyt-lab2` из `configs/grafana/`. Шесть панелей показывают
здоровье девяти узлов, consumer lag, месячное потребление, распределение
показаний по шардам, собираемость и топ объектов последнего месяца.

Потребление считается по разнице соседних актуальных показаний, а не по сумме
накопительных счётчиков. Платежи относятся к месяцу счёта через
`invoice_deadline`, независимо от даты поступления денег. В месячной
собираемости сначала агрегируются платежи и счета, поэтому частичные платежи
не размножают сумму начислений.

## Проверки кода

`make test` запускает тесты маршрутизации, распределения дневного потребления,
частичных платежей и чередования потоков в контейнере Python.
Код проверяется командами `ruff check src scripts tests` и
`ruff format --check src scripts tests`.

Локальная проверка полного периода дала следующие результаты:

| Проверка | Результат |
| --- | --- |
| Автогрейдер: совместимость схемы и датасетов лабы 1 | 2 из 2 |
| Автогрейдер: кластер, API, Kafka, Grafana лабы 2 | 13 из 13 |
| Тесты продюсера | 5 из 5 |
| Актуальные дневные показания | 1 096 000 за 36 месяцев |
| Платежи | 36 000, включая счета с двумя платежами |
| Lag после обработки полного потока | 0 во всех шести группах |
| Отказ и восстановление `ch2` | Платёж принят на `ch1` и скопирован на `ch2` |
| `make teardown` → `make setup` | Повторное создание без ошибок |
| Бизнес-панели Grafana | 36 месяцев, 3 шарда и топ-10 объектов |
