FROM apache/airflow:3.1.0

USER airflow
RUN pip install --no-cache-dir "apache-airflow==3.1.0" "clickhouse-connect==0.8.17"

COPY --chown=airflow:root docker/airflow/start.py /opt/airflow/start.py
COPY --chown=airflow:root src/ /opt/airflow/src/

ENV PYTHONPATH=/opt/airflow/src
CMD ["python", "/opt/airflow/start.py"]
