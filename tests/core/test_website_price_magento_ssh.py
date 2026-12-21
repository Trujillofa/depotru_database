"""Safety + payload shape for Magento base-price SSH applier."""

import json
from decimal import Decimal
from types import SimpleNamespace

from business_analyzer.core import website_price_magento_ssh as price_ssh
from business_analyzer.core.website_price_magento_ssh import (
    APPLY_PHP,
    FETCH_PHP,
    magento_update_rows,
)


def test_apply_php_uses_base_price_storage_and_never_flushes():
    assert "BasePriceStorageInterface" in APPLY_PHP
    assert "cache:flush" not in APPLY_PHP
    assert "view_preprocessed" not in APPLY_PHP
    assert "setStoreId(0)" in APPLY_PHP
    assert "$failedItems = $storage->update($prices)" in APPLY_PHP
    assert "rejected_skus" in APPLY_PHP
    assert "getMessage()" in APPLY_PHP
    assert "getParameters()" in APPLY_PHP


def test_fetch_php_reads_price_and_special_price():
    assert "attribute_code='price'" in FETCH_PHP
    assert "special_price" in FETCH_PHP
    assert "cache:flush" not in FETCH_PHP
    # Must not cartesian every store-0 decimal row (weight/cost would look like special_price).
    assert "special.attribute_id = sa.attribute_id" in FETCH_PHP
    assert (
        "sa.attribute_code='special_price'" in FETCH_PHP
        or "attribute_code='special_price'" in FETCH_PHP
    )


def test_magento_update_rows_maps_target_to_price():
    rows = magento_update_rows(
        [{"sku": "0010170536", "target": 278460, "delta": 21420}]
    )
    assert rows == [{"sku": "0010170536", "price": 278460, "store_id": 0}]


class _FakeFile:
    def __init__(self, store):
        self.store = store

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def write(self, data):
        self.store.append(data)


class _FakeSFTP:
    def __init__(self, store):
        self.store = store

    def file(self, _path, _mode):
        return _FakeFile(self.store)

    def close(self):
        pass


class _FakeClient:
    def __init__(self):
        self.files = []
        self.closed = False

    def open_sftp(self):
        return _FakeSFTP(self.files)

    def close(self):
        self.closed = True


def _fake_transport(monkeypatch, apply_payload, after_rows):
    client = _FakeClient()
    commands = []

    def fake_ssh_exec(_client, cmd, working_dir=None, timeout=None):
        commands.append(cmd)
        if " apply " in cmd:
            return json.dumps(apply_payload), "", 0
        return "", "", 0

    monkeypatch.setattr(price_ssh, "_ssh_connect", lambda _cfg: client)
    monkeypatch.setattr(price_ssh, "_ssh_exec", fake_ssh_exec)
    monkeypatch.setattr(
        price_ssh,
        "fetch_magento_prices_via_ssh",
        lambda cfg=None: list(after_rows),
    )
    return client, commands


def test_apply_reports_magento_rejections_and_readback_mismatch(monkeypatch):
    client, commands = _fake_transport(
        monkeypatch,
        {
            "requested_skus": 1,
            "requested_items": 1,
            "updated_skus": 0,
            "updated_items": 0,
            "rejected_skus": 1,
            "errors": [{"sku": "A", "error": "Invalid attribute SKU = A."}],
        },
        [{"sku": "A", "price": "257040.000000", "special_price": None}],
    )
    payload = [{"sku": "A", "target": 278460, "delta": 21420}]
    result = price_ssh.apply_price_payload_via_ssh(
        payload,
        cfg=SimpleNamespace(magento_root="/fake"),
        dry_run=False,
        reindex=True,
        batch_size=80,
    )
    assert result["rejected_skus"] == 1
    assert result["errors"] == [{"sku": "A", "error": "Invalid attribute SKU = A."}]
    assert result["verified_skus"] == 0
    assert result["mismatches"] == [
        {
            "sku": "A",
            "expected": 278460,
            "actual": Decimal("257040.000000"),
        }
    ]
    assert not any("indexer:reindex" in c for c in commands)
    assert commands[-1].startswith("rm -f ")
    assert client.closed is True


def test_apply_reindexes_and_confirms_prices(monkeypatch):
    client, commands = _fake_transport(
        monkeypatch,
        {
            "requested_skus": 1,
            "requested_items": 1,
            "updated_skus": 1,
            "updated_items": 1,
            "rejected_skus": 0,
            "errors": [],
        },
        [{"sku": "A", "price": "278460.000000", "special_price": None}],
    )
    payload = [{"sku": "A", "target": 278460, "delta": 21420}]
    result = price_ssh.apply_price_payload_via_ssh(
        payload,
        cfg=SimpleNamespace(magento_root="/fake"),
        dry_run=False,
        reindex=True,
        batch_size=80,
    )
    assert result["errors"] == []
    assert result["updated_skus"] == 1
    assert result["verified_skus"] == 1
    assert result["mismatches"] == []
    assert any("indexer:reindex catalog_product_price" in c for c in commands)
    assert any("cache:clean block_html full_page" in c for c in commands)
    assert commands[-1].startswith("rm -f ")
    assert client.closed is True
