import json
import os
import signal
import subprocess
import time
from pathlib import Path
from string import Template

PROCESSES: list[subprocess.Popen] = []
STOPPING = False


def expand(value):
    if isinstance(value, dict):
        return {
            Template(key).substitute(os.environ): expand(item)
            for key, item in value.items()
        }
    if isinstance(value, str):
        return Template(value).substitute(os.environ)
    return value


def configure() -> None:
    for name in ("passwords", "connections"):
        source = Path(f"/opt/airflow/configs/{name}.json")
        target = Path(f"/opt/airflow/auth/{name}.json")
        target.write_text(json.dumps(expand(json.loads(source.read_text()))))
    subprocess.run(["airflow", "db", "migrate"], check=True)
    subprocess.run(
        [
            "airflow",
            "connections",
            "import",
            "--overwrite",
            "/opt/airflow/auth/connections.json",
        ],
        check=True,
    )


def stop(_signum: int, _frame: object) -> None:
    global STOPPING
    STOPPING = True


def main() -> None:
    configure()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    commands = (
        ["airflow", "dag-processor"],
        ["airflow", "scheduler"],
        ["airflow", "api-server", "--port", "8080", "--host", "0.0.0.0"],
    )
    try:
        for command in commands:
            PROCESSES.append(subprocess.Popen(command, start_new_session=True))
        while not STOPPING:
            failed = next(
                (process for process in PROCESSES if process.poll() is not None), None
            )
            if failed is not None:
                raise RuntimeError(
                    f"Airflow process exited: {failed.args}, code={failed.returncode}"
                )
            time.sleep(1)
    finally:
        for process in PROCESSES:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
        for process in PROCESSES:
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()


if __name__ == "__main__":
    main()
