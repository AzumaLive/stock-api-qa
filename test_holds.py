from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import jsonschema
import pytest
import requests

HOLD = {
    "type": "object",
    "required": ["id", "sku", "qty", "status"],
    "additionalProperties": False,
    "properties": {
        "id": {"type": "string", "pattern": "^[0-9a-f]{32}$"},
        "sku": {"type": "string"},
        "qty": {"type": "integer", "minimum": 1, "maximum": 5},
        "status": {"enum": ["active", "cancelled"]},
    },
}


def check_error(response, status, code):
    assert response.status_code == status, response.text
    assert response.json() == {"error": code}


@pytest.mark.parametrize("qty", [1, 5])
def test_contract_and_boundaries(api, qty):
    r = api.reserve(qty)
    assert r.status_code == 201
    assert r.headers["Content-Type"].startswith("application/json")
    body = r.json()
    jsonschema.validate(body, HOLD)
    assert (body["sku"], body["qty"], body["status"]) == ("CAM", qty, "active")
    assert api.stock() == 5 - qty
    assert api.stock("MIC") == 1


@pytest.mark.parametrize("qty", [-1, 0, 6, 1.5, True, "2", None])
def test_rejected_quantity_has_no_side_effects(api, qty):
    check_error(api.reserve(qty), 422, "invalid_qty")
    assert api.stock() == 5
    assert api.reserve().status_code == 201


def test_key_required(api):
    check_error(api.reserve(key=None), 400, "missing_key")
    assert api.stock() == 5


def test_broken_json(api):
    r = requests.post(
        api.url + "/holds",
        data="{",
        headers={"Content-Type": "application/json", "Idempotency-Key": "x"},
        timeout=5,
    )
    check_error(r, 400, "invalid_body")
    assert api.stock() == 5


def test_unknown_resources(api):
    check_error(api.reserve(sku="BAD"), 404, "unknown_sku")
    check_error(api.cancel("absent"), 404, "unknown_hold")
    assert api.stock() == 5


@pytest.mark.parametrize("sku,qty", [("CAM", 2), ("MIC", 1)])
def test_key_cannot_change_payload(api, sku, qty):
    assert api.reserve().status_code == 201
    check_error(api.reserve(qty, sku), 409, "key_conflict")
    assert (api.stock(), api.stock("MIC")) == (4, 1)


def test_retry_after_cancellation_does_not_reopen_hold(api):
    hold = api.reserve(5).json()
    check_error(api.reserve(key="other"), 409, "out_of_stock")
    for _ in range(2):
        r = api.cancel(hold["id"])
        assert (r.status_code, r.content) == (204, b"")
        assert api.stock() == 5
    retry = api.reserve(5)
    assert retry.status_code == 200
    assert retry.json() == {**hold, "status": "cancelled"}
    assert api.reserve(5, key="other").status_code == 201


@pytest.mark.parametrize("same_key", [True, False], ids=["retries", "competing-buyers"])
def test_last_item_under_contention(api, same_key):
    workers = 8
    start = Barrier(workers, timeout=5)

    def buy(i):
        start.wait()
        return api.reserve(sku="MIC", key="shared" if same_key else str(i))

    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(buy, range(workers)))
    (winner,) = [r.json() for r in results if r.status_code == 201]
    assert winner["sku"] == "MIC"
    for r in results:
        if r.status_code == 201:
            continue
        if same_key:
            assert r.status_code == 200 and r.json() == winner
        else:
            check_error(r, 409, "out_of_stock")
    assert api.stock("MIC") == 0
    assert api.cancel(winner["id"]).status_code == 204
    assert api.stock("MIC") == 1
