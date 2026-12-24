import json
import os
import time
from urllib.request import Request, urlopen


def wait_ready(timeout: int = 240) -> None:
    base = f"http://localhost:{os.environ['AIRFLOW_PORT']}"
    credentials = json.dumps(
        {
            "username": os.environ["AIRFLOW_USER"],
            "password": os.environ["AIRFLOW_PASSWORD"],
        }
    ).encode()
    deadline = time.monotonic() + timeout
    last_error = None
    while time.monotonic() < deadline:
        try:
            request = Request(
                f"{base}/auth/token",
                data=credentials,
                headers={"Content-Type": "application/json"},
            )
            with urlopen(request, timeout=5) as response:
                token = json.load(response)["access_token"]
            request = Request(
                f"{base}/api/v2/dags/energosbyt_billing",
                headers={"Authorization": f"Bearer {token}"},
            )
            with urlopen(request, timeout=5) as response:
                json.load(response)
            print("Airflow and energosbyt_billing are ready")
            return
        except OSError as error:
            last_error = error
            time.sleep(2)
    raise RuntimeError(f"Airflow did not become ready: {last_error}")


if __name__ == "__main__":
    wait_ready()
