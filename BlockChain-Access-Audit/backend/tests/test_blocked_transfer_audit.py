from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from app import main


@pytest.fixture
def blocked(monkeypatch):
    store = MagicMock()
    store.reserve_id.return_value = 4242
    monkeypatch.setattr(main, "DATABASE_BACKEND", "firestore")
    monkeypatch.setattr(main, "BLOCKCHAIN_ENABLED", True)
    monkeypatch.setattr(main, "firestore_store", lambda: store)
    monkeypatch.setattr(main, "get_current_user", lambda _: {
        "user_id": "customer", "role": "CUSTOMER", "wallet_address": "test",
    })
    sender = MagicMock()
    monkeypatch.setattr(main, "record_on_blockchain", sender)
    payload = {"userId": "customer", "toAccount": "DST", "amount": 100,
               "password": "never-log-this-password", "sessionToken": "never-log-this-token"}
    request = Request({"type": "http", "client": ("203.0.113.5", 1)})

    def reject(detail, status):
        def execute(payload, request, user, key, context):
            context["checkpoints"] = [{"accountId": "SRC", "eventId": 687}, {"accountId": "DST", "eventId": 687}]
            raise HTTPException(status, detail)
        monkeypatch.setattr(main, "execute_transfer", execute)

    return store, sender, payload, request, reject


@pytest.mark.parametrize("detail,status,reason,category,risk", [
    ("CHECKPOINT_PENDING: waiting", 409, "CHECKPOINT_PENDING", "WAITING", "LOW"),
    ("CHECKPOINT_FAILED: admin review", 409, "CHECKPOINT_FAILED", "OPERATIONAL", "MEDIUM"),
    ("CHECKPOINT_TAMPERED: different hash", 409, "CHECKPOINT_TAMPERED", "INTEGRITY", "HIGH"),
    ("BALANCE_CHECKPOINT_INVALID: amount differs", 409, "BALANCE_CHECKPOINT_INVALID", "INTEGRITY", "HIGH"),
    ("RPC unavailable", 503, "BLOCKCHAIN_UNAVAILABLE", "INFRASTRUCTURE", "LOW"),
    ("Access denied", 403, "ACCESS_DENIED", "ACCESS_CONTROL", "HIGH"),
    ("Account balance checkpoint changed during verification", 409, "CHECKPOINT_CHANGED", "CONCURRENCY", "LOW"),
    ("Invalid transfer amount", 400, "TRANSFER_REJECTED", "VALIDATION", "LOW"),
])
def test_denials_are_audited_offchain_with_correct_category(blocked, detail, status, reason, category, risk):
    store, sender, payload, request, reject = blocked
    reject(detail, status)
    with pytest.raises(HTTPException) as caught:
        main.transfer(payload, request, "Bearer secret", "blocked-transfer-demo-key")
    assert caught.value.status_code == status
    assert caught.value.detail == detail
    assert caught.value.headers["X-Audit-Event-Id"] == "4242"
    row = store.save_audit_event.call_args.args[1]
    assert row["action"] == "TRANSFER" and row["result"] == "BLOCKED"
    assert row["source_ip"] == "203.0.113.5"
    assert row["user_id"] == "customer" and row["risk_level"] == risk
    assert row["details"]["reasonCode"] == reason
    assert row["details"]["category"] == category
    assert row["details"]["transactionCreated"] is False
    assert row["details"]["checkpoints"][0]["eventId"] == 687
    assert row["blockchain_status"] == "offchain"
    assert row["anchor_signature"] is None
    assert "never-log" not in str(row) and "Bearer secret" not in str(row)
    store.get_user.assert_not_called()
    store.transfer_atomic.assert_not_called()
    store.save_audit_event.assert_called_once()
    sender.assert_not_called()


def test_audit_storage_failure_does_not_allow_transfer(blocked):
    store, _, payload, request, reject = blocked
    reject("CHECKPOINT_TAMPERED: different hash", 409)
    store.save_audit_event.side_effect = RuntimeError("Firestore unavailable")
    with pytest.raises(HTTPException) as caught:
        main.transfer(payload, request, "Bearer secret", "blocked-transfer-demo-key")
    assert caught.value.status_code == 409
    assert caught.value.headers["X-Audit-Recorded"] == "false"
    store.transfer_atomic.assert_not_called()


def test_unauthenticated_calls_do_not_create_unbounded_transfer_audits(blocked, monkeypatch):
    store, _, payload, request, _ = blocked
    def unauthenticated(_):
        raise HTTPException(401, "Session required")
    monkeypatch.setattr(main, "get_current_user", unauthenticated)
    with pytest.raises(HTTPException):
        main.transfer(payload, request, None, "blocked-transfer-demo-key")
    store.save_audit_event.assert_not_called()


def test_successful_request_does_not_create_a_blocked_audit(blocked, monkeypatch):
    store, _, payload, request, _ = blocked
    monkeypatch.setattr(main, "execute_transfer", lambda *_: {"status": "success"})
    assert main.transfer(payload, request, "Bearer secret", "normal-transfer-demo-key") == {"status": "success"}
    store.save_audit_event.assert_not_called()


def test_browser_can_read_blocked_audit_id(blocked):
    _, _, payload, _, reject = blocked
    reject("CHECKPOINT_PENDING: waiting", 409)
    client = TestClient(main.app)
    response = client.post("/api/transactions/transfer", json=payload, headers={
        "Origin": "http://127.0.0.1:5500", "Authorization": "Bearer secret",
        "Idempotency-Key": "blocked-transfer-demo-key",
    })
    assert response.status_code == 409
    assert response.headers["X-Audit-Event-Id"] == "4242"
    assert "X-Audit-Event-Id" in response.headers["Access-Control-Expose-Headers"]


def test_verify_blocked_log_does_not_claim_transfer_succeeded(blocked, monkeypatch):
    store, _, payload, request, reject = blocked
    reject("CHECKPOINT_PENDING: waiting", 409)
    with pytest.raises(HTTPException):
        main.transfer(payload, request, "Bearer secret", "blocked-transfer-demo-key")
    row = store.save_audit_event.call_args.args[1]
    store.get_audit_event.return_value = row
    monkeypatch.setattr(main, "BLOCKCHAIN_ENABLED", False)
    result = main.verify_integrity({"eventId": 4242}, "Bearer secret")
    assert result["verified"] is True  # The log is intact, not a successful transfer.
    assert result["integrityStatus"] == "LOCAL_ONLY"
    assert result["event"]["result"] == "BLOCKED"
    assert result["transactionMatch"] is None
    assert result["event"]["details"]["transactionCreated"] is False
