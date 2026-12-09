"""Isolated adversarial tests: immutable chain evidence vs mutable documents."""
from copy import deepcopy
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app import main


@pytest.fixture
def evidence(monkeypatch):
    monkeypatch.setattr(main, "DATABASE_BACKEND", "firestore")
    monkeypatch.setattr(main, "BLOCKCHAIN_ENABLED", True)
    monkeypatch.setattr(main, "BLOCKCHAIN_PRIVATE_KEY", "test-only-secret")
    store = MagicMock()
    store.get_user.return_value = {"role": "CUSTOMER"}
    store.reserve_id.return_value = 1
    monkeypatch.setattr(main, "firestore_store", lambda: store)
    main.add_event(None, "customer", "TRANSFER", "DST", "SUCCESS", {
        "amount": 10, "transactionId": 9, "balanceSnapshots": [
            {"accountId": "SRC", "before": 110, "after": 100},
            {"accountId": "DST", "before": 40, "after": 50},
        ],
    })
    row = deepcopy(store.save_audit_event.call_args.args[1])
    rows = {1: row}
    anchored = {1: row["data_hash"]}
    accounts = [dict(account_id="SRC", user_id="customer", balance=100, audited_balance=100, balance_audit_event_id=1),
                dict(account_id="DST", user_id="other", balance=50, audited_balance=50, balance_audit_event_id=1)]
    contract = MagicMock()
    contract.functions.auditExists.side_effect = lambda n: MagicMock(call=lambda: n in anchored)
    contract.functions.verifyAudit.side_effect = lambda n, value: MagicMock(call=lambda caller: anchored[n] == value.hex())
    monkeypatch.setattr(main, "chain_reader", lambda *_: (contract, {"from": "auditor"}))
    store.get_audit_event.side_effect = lambda n: rows.get(n)
    store.get_account.side_effect = lambda n: next((a for a in accounts if a["account_id"] == n), None)
    store.list_accounts.return_value = [accounts[0]]
    store.get_transfer_request.return_value = None
    store.reserve_ids.return_value = {"transaction_id": 10, "audit_event_id": 2}
    store.transfer_atomic.return_value = {"duplicate": False}
    store.get_transaction.return_value = {"transaction_id": 9, "from_account": "SRC", "to_account": "DST", "amount": 10, "status": "SUCCESS"}
    monkeypatch.setattr(main, "get_current_user", lambda _: {"user_id": "customer", "role": "CUSTOMER", "wallet_address": "test"})
    return store, accounts, row, anchored, contract


def test_valid_checkpoint_is_verified_on_chain_once_for_shared_event(evidence):
    store, accounts, row, _, contract = evidence
    proof = main.prepare_balance_checkpoints(store, accounts)
    assert proof["SRC"] == proof["DST"] == {"eventId": 1, "dataHash": row["data_hash"]}
    assert store.get_audit_event.call_count == contract.functions.verifyAudit.call_count == 1


@pytest.mark.parametrize("side", [0, 1])
def test_both_balance_fields_changed_without_verify_are_blocked(evidence, side):
    store, accounts, _, _, _ = evidence
    accounts[side]["balance"] += 1000
    accounts[side]["audited_balance"] += 1000
    with pytest.raises(HTTPException) as caught:
        main.prepare_balance_checkpoints(store, accounts)
    assert caught.value.status_code == 409
    assert "BALANCE_CHECKPOINT_INVALID" in caught.value.detail


def test_recomputed_local_hash_still_fails_against_immutable_chain(evidence):
    store, accounts, row, _, _ = evidence
    accounts[0]["balance"] = accounts[0]["audited_balance"] = 1000
    row["details"]["balanceSnapshots"][0]["after"] = 1000
    row["data_hash"] = main.event_data_hash(main.event_dict(row))
    with pytest.raises(HTTPException) as caught:
        main.prepare_balance_checkpoints(store, accounts)
    assert caught.value.status_code == 409
    assert "CHECKPOINT_TAMPERED" in caught.value.detail


def test_pending_checkpoint_blocks_next_transfer(evidence):
    store, accounts, _, anchored, _ = evidence
    anchored.clear()
    with pytest.raises(HTTPException) as caught:
        main.prepare_balance_checkpoints(store, accounts)
    assert caught.value.status_code == 409
    assert "CHECKPOINT_PENDING" in caught.value.detail


def test_failed_checkpoint_requires_admin_review_not_waiting(evidence):
    store, accounts, row, anchored, _ = evidence
    anchored.clear()
    row["blockchain_status"] = "failed"
    with pytest.raises(HTTPException) as caught:
        main.prepare_balance_checkpoints(store, accounts)
    assert caught.value.status_code == 409
    assert caught.value.detail.startswith("CHECKPOINT_FAILED")
    assert main.account_integrity("SRC", "Bearer test")["integrityStatus"] == "ANCHOR_FAILED"


def test_rpc_failure_is_unavailable_not_match_or_tampering(evidence):
    store, accounts, _, _, contract = evidence
    contract.functions.auditExists.side_effect = RuntimeError("RPC down")
    with pytest.raises(HTTPException) as caught:
        main.prepare_balance_checkpoints(store, accounts)
    assert caught.value.status_code == 503


def test_missing_pointer_cannot_bootstrap_from_mutable_balance(evidence):
    store, accounts, _, _, _ = evidence
    del accounts[0]["balance_audit_event_id"]
    with pytest.raises(HTTPException) as caught:
        main.prepare_balance_checkpoints(store, accounts)
    assert caught.value.status_code == 409


def test_api_does_not_create_transfer_after_tampering(evidence):
    store, accounts, _, _, _ = evidence
    accounts[0]["balance"] = accounts[0]["audited_balance"] = 1000
    request = Request({"type": "http", "client": ("test", 1)})
    with pytest.raises(HTTPException):
        main.transfer({"userId": "customer", "toAccount": "DST", "amount": 1}, request,
                      "Bearer test", "unique-attack-demo-key")
    store.transfer_atomic.assert_not_called()
    store.reserve_ids.assert_not_called()


def test_valid_transfer_links_to_verified_previous_evidence(evidence):
    store, _, row, _, _ = evidence
    request = Request({"type": "http", "client": ("test", 1)})
    result = main.transfer({"userId": "customer", "toAccount": "DST", "amount": 1}, request,
                           "Bearer test", "unique-normal-demo-key")
    snapshot = result["audit"]["details"]["balanceSnapshots"][0]
    assert snapshot["previousEventId"] == 1
    assert snapshot["previousDataHash"] == row["data_hash"]
    assert result["audit"]["blockchainStatus"] == "pending"
    assert store.transfer_atomic.call_args.kwargs["checkpoint_proofs"]["SRC"]["dataHash"] == row["data_hash"]


def test_restored_balance_stays_restricted_until_admin_approves(evidence, monkeypatch):
    store, accounts, checkpoint, _, _ = evidence
    source, target = accounts
    source["balance"] = 1000
    store.reserve_id.return_value = 3
    request = Request({"type": "http", "method": "POST", "client": ("test", 1)})
    payload = {"userId": "customer", "toAccount": "DST", "amount": 1}

    def save_incident(account, event):
        assert account == {"accountId": "SRC", "eventId": 1}
        assert event["details"]["transactionCreated"] is False
        source["transfer_review_event_id"] = event["event_id"]
        store.get_audit_event.side_effect = {1: checkpoint, 3: event}.get

    store.save_transfer_incident.side_effect = save_incident
    with pytest.raises(HTTPException, match="BALANCE_CHECKPOINT_INVALID"):
        main.transfer(payload, request, "Bearer test", "unique-incident-test-key")
    assert "transfer_review_event_id" not in target
    source["balance"] = 100
    with pytest.raises(HTTPException, match="ACCOUNT_REVIEW_REQUIRED"):
        main.transfer(payload, request, "Bearer test", "unique-incident-test-key")
    store.transfer_atomic.assert_not_called()

    auditor = {"user_id": "auditor", "role": "AUDITOR", "wallet_address": "test"}
    monkeypatch.setattr(main, "get_current_user", lambda _: auditor)
    review_request = Request({"type": "http", "method": "GET"})
    preview = main.reconcile_transfer_incident(3, review_request, authorization="Bearer test")
    assert preview == {"accountId": "SRC", "currentBalance": 100, "verifiedBalance": 100, "checkpointId": 1}
    approval = {**preview, "reason": "Reconciled against the verified checkpoint"}
    with pytest.raises(HTTPException) as denied:
        main.reconcile_transfer_incident(3, request, approval, "Bearer test")
    assert denied.value.status_code == 403

    admin = {"user_id": "admin", "role": "ADMIN", "wallet_address": "test"}
    monkeypatch.setattr(main, "get_current_user", lambda _: admin)
    monkeypatch.setattr(main, "verify_wallet_role", MagicMock())
    store.reserve_id.return_value = 4

    def restore(account, proof, event, validate):
        assert proof["dataHash"] == checkpoint["data_hash"]
        assert event["details"]["blockedEventId"] == 3
        assert event["details"]["kind"] == "BALANCE_RESTORED"
        account["transfer_review_event_id"] = None

    store.restore_transfer_account.side_effect = restore
    result = main.reconcile_transfer_incident(3, request, approval, "Bearer test")
    assert result["audit"]["eventId"] == 4
    monkeypatch.setattr(main, "get_current_user", lambda _: {"user_id": "customer", "role": "CUSTOMER"})
    main.transfer(payload, request, "Bearer test", "unique-incident-test-key")
    store.transfer_atomic.assert_called_once()


def test_verify_does_not_trust_removed_tx_metadata(evidence):
    _, _, row, _, _ = evidence
    row["blockchain_tx_hash"] = None
    result = main.verify_integrity({"eventId": 1}, "Bearer test")
    assert result["onChainVerified"] is True
    assert result["integrityStatus"] == "ONCHAIN_MATCH"


def test_one_account_advancing_does_not_hide_other_account_tampering(evidence):
    _, accounts, _, _, _ = evidence
    accounts[1]["balance_audit_event_id"] = 2
    accounts[0]["balance"] += 1
    result = main.verify_integrity({"eventId": 1}, "Bearer test")
    assert result["balanceMatch"] is False
    assert result["integrityStatus"] == "MISMATCH"


def test_account_integrity_denies_other_customer(evidence):
    with pytest.raises(HTTPException) as caught:
        main.account_integrity("DST", "Bearer test")
    assert caught.value.status_code == 403


def test_customer_cannot_approve_a_new_baseline(evidence):
    request = Request({"type": "http", "client": ("test", 1)})
    with pytest.raises(HTTPException) as caught:
        main.establish_balance_checkpoint("SRC", {"approvedBalance": 100, "reason": "Demo reconciliation", "confirm": True}, request, "Bearer test")
    assert caught.value.status_code == 403


def test_admin_approval_creates_signed_baseline_without_broadcast(evidence, monkeypatch):
    store, _, _, _, _ = evidence
    monkeypatch.setattr(main, "get_current_user", lambda _: {"user_id": "admin", "role": "ADMIN", "wallet_address": "admin-wallet"})
    monkeypatch.setattr(main, "verify_wallet_role", lambda *_: None)
    store.reserve_id.return_value = 2
    request = Request({"type": "http", "client": ("test", 1)})
    response = main.establish_balance_checkpoint("SRC", {"approvedBalance": 100, "reason": "Demo reconciliation", "confirm": True}, request, "Bearer test")
    saved_row = store.establish_checkpoint.call_args.args[1]
    assert response["audit"]["details"]["kind"] == "BALANCE_BASELINE"
    assert main.authentic_outbox_event(saved_row)
    assert saved_row["blockchain_status"] == "pending"


def test_admin_baseline_checks_role_against_blockchain(evidence, monkeypatch):
    store, _, _, _, _ = evidence
    monkeypatch.setattr(main, "get_current_user", lambda _: {"user_id": "admin", "role": "ADMIN", "wallet_address": "revoked-wallet"})
    def reject_revoked(wallet, role):
        assert wallet == "revoked-wallet" and role == "ADMIN"
        raise HTTPException(403, "Wallet role revoked on chain")
    monkeypatch.setattr(main, "verify_wallet_role", reject_revoked)
    request = Request({"type": "http", "client": ("test", 1)})
    with pytest.raises(HTTPException) as caught:
        main.establish_balance_checkpoint("SRC", {"approvedBalance": 100, "reason": "Demo reconciliation", "confirm": True}, request, "Bearer test")
    assert caught.value.status_code == 403
    store.establish_checkpoint.assert_not_called()


def test_tamper_cli_rehash_passes_local_but_fails_onchain(evidence, monkeypatch):
    import sys
    import tamper_data

    _, _, row, _, _ = evidence
    database = MagicMock()
    reference = database.collection.return_value.document.return_value
    reference.get.return_value.exists = True
    reference.get.return_value.to_dict.return_value = deepcopy(row)
    reference.update.side_effect = row.update
    monkeypatch.setattr(tamper_data, "client", lambda: database)
    monkeypatch.setattr(sys, "argv", ["tamper_data.py", "--event-id", "1", "--resource", "ATTACK", "--rehash", "--confirm"])
    tamper_data.main()
    result = main.verify_integrity({"eventId": 1}, "Bearer test")
    assert result["auditHashMatch"] is True
    assert result["onChainVerified"] is False
    assert result["integrityStatus"] == "MISMATCH"
    reference.get.assert_called_once()
    reference.update.assert_called_once()
