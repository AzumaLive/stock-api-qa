from threading import Thread

import pytest
import requests
from werkzeug.serving import make_server

from app import create_app


class Inventory:
    def __init__(self, url):
        self.url = url

    def reserve(self, qty=1, sku="CAM", key="first"):
        return requests.post(
            self.url + "/holds",
            json={"sku": sku, "qty": qty},
            headers={"Idempotency-Key": key},
            timeout=8,
        )

    def stock(self, sku="CAM"):
        response = requests.get(f"{self.url}/stock/{sku}", timeout=8)
        assert response.status_code == 200
        return response.json()["available"]

    def cancel(self, hold_id):
        return requests.delete(f"{self.url}/holds/{hold_id}", timeout=8)


@pytest.fixture
def api(tmp_path):
    server = make_server(
        "127.0.0.1", 0, create_app(tmp_path / "test.db"), threaded=True
    )
    thread = Thread(target=lambda: server.serve_forever(poll_interval=0.02))
    thread.start()
    try:
        yield Inventory(f"http://127.0.0.1:{server.server_port}")
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
