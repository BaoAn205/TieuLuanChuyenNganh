from unittest.mock import MagicMock

import pytest
from starlette.requests import Request

from app import main
from app.audit_queue import process_batch


@pytest.fixture
def queued(monkeypatch):
    store = MagicMock()
    store.get_user.return_value = {"role": "CUSTOMER"}
    store.reserve_id.return_value = 123
    monkeypatch.setattr(main, "DATABASE_BACKEND", "firestore")
    monkeypatch.setattr(main, "BLOCKCHAIN_ENABLED", True)
    monkeypatch.setattr(main, "BLOCKCHAIN_PRIVATE_KEY", "local-test-secret")
    monkeypatch.setattr(main, "firestore_store", lambda: store)
    sender = MagicMock(side_effect=RuntimeError("RPC unavailable"))
    monkeypatch.setattr(main, "record_on_blockchain", sender)
    event = main.add_event(None, "customer", "LOGIN", "session", "SUCCESS", {})
    row = store.save_audit_event.call_args.args[1]
    store.reset_mock()
    store.pending_audit_events.return_value = [row]
    return store, sender, event, row


def test_request_saves_pending_audit_without_calling_rpc(queued):
    _, sender, event, row = queued
    sender.assert_not_called()
    assert event["blockchainStatus"] == row["blockchain_status"] == "pending"
    assert row["blockchain_tx_hash"] is None
    assert main.event_data_hash(main.event_dict(row)) == row["data_hash"]


def test_worker_persists_submission_and_confirmation(queued):
    store, _, _, _ = queued

    def record(event, on_submitted):
        on_submitted("0x1234")
        return {"txHash": "0x1234", "blockNumber": 4, "logIndex": 0}

    process_batch(store, record, main.event_dict, main.event_data_hash)
    assert store.save_audit_event.call_args_list[0].args[1] == {"anchor_submitted_tx_hash": "0x1234"}
    assert store.save_audit_event.call_args.args[1]["blockchain_status"] == "recorded"


def test_due_checkpoints_run_first_in_event_order(queued):
    store, _, _, row = queued
    events = [
        dict(row, event_id=12, action="TRANSFER"),
        dict(row, event_id=4),
        dict(row, event_id=11, action="ADMIN_ACCESS", details={"kind": "BALANCE_BASELINE"}),
        dict(row, event_id=3),
    ]
    for item in events:
        item["data_hash"] = main.event_data_hash(main.event_dict(item))
    store.pending_audit_events.return_value = events
    record = MagicMock(return_value={"txHash": "test", "blockNumber": 1, "logIndex": 0})

    assert process_batch(store, record, main.event_dict, main.event_data_hash) is False
    assert [call.args[0]["eventId"] for call in record.call_args_list] == [11, 12, 3, 4]


def test_rpc_failure_keeps_durable_pending_event_with_backoff(queued):
    store, sender, _, row = queued
    process_batch(store, sender, main.event_dict, main.event_data_hash)
    retry = store.save_audit_event.call_args.args[1]
    assert retry["anchor_attempts"] == 1
    assert retry["anchor_due_at"] > row["anchor_due_at"]
    assert "blockchain_status" not in retry  # remains pending


def test_restart_passes_existing_tx_to_confirmation(queued):
    store, _, _, row = queued
    row["anchor_submitted_tx_hash"] = "0x1234"
    sender = MagicMock(return_value={"txHash": "0x1234", "blockNumber": 4, "logIndex": 0})
    process_batch(store, sender, main.event_dict, main.event_data_hash)
    assert sender.call_args.args[0]["submittedTxHash"] == "0x1234"


def test_tampered_queue_item_is_not_anchored(queued):
    store, sender, _, row = queued
    row["resource"] = "changed"
    process_batch(store, sender, main.event_dict, main.event_data_hash)
    sender.assert_not_called()
    assert store.save_audit_event.call_args.args[1]["blockchain_status"] == "failed"


def test_logout_revokes_session_without_waiting_for_blockchain(queued, monkeypatch):
    store, sender, _, _ = queued
    monkeypatch.setattr(main, "get_current_user", lambda _: {"user_id": "customer"})
    request = Request({"type": "http", "client": ("127.0.0.1", 1)})
    assert main.logout(request, "Bearer token") == {"status": "logged_out"}
    store.delete_session.assert_called_once_with("token")
    sender.assert_not_called()


def test_login_succeeds_while_audit_broadcast_is_unavailable(queued, monkeypatch):
    store, sender, _, _ = queued
    store.get_user.return_value = {
        "user_id": "customer", "full_name": "Demo", "role": "CUSTOMER",
        "wallet_address": "demo-wallet", "password": main.hash_password("demo-password"),
    }
    monkeypatch.setattr(main, "verify_wallet_role", lambda *_: None)
    request = Request({"type": "http", "client": ("127.0.0.1", 1)})
    result = main.login({"userId": "customer", "password": "demo-password", "walletAddress": "demo-wallet"}, request)
    assert result["sessionToken"]
    assert result["audit"]["blockchainStatus"] == "pending"
    store.save_session.assert_called_once()
    sender.assert_not_called()


def test_verify_pending_event_is_explicitly_local_only(queued, monkeypatch):
    store, _, _, row = queued
    store.get_audit_event.return_value = row
    monkeypatch.setattr(main, "get_current_user", lambda _: {"role": "AUDITOR", "wallet_address": "test"})
    monkeypatch.setattr(main, "chain_reader", lambda *_: None)
    monkeypatch.setattr(main, "read_chain_audit", lambda *_: None)
    result = main.verify_integrity({"eventId": 123}, "Bearer token")
    assert result["onChainVerified"] is None
    assert "no on-chain verification yet" in result["message"]


def test_rehashing_pending_event_cannot_trick_worker(queued):
    store, sender, _, row = queued
    row["resource"] = "changed"
    row["data_hash"] = main.event_data_hash(main.event_dict(row))
    process_batch(store, sender, main.event_dict, main.event_data_hash, authenticate=main.authentic_outbox_event)
    sender.assert_not_called()
    assert store.save_audit_event.call_args.args[1]["blockchain_status"] == "failed"


def test_signed_pending_event_can_be_anchored(queued):
    store, _, _, _ = queued
    sender = MagicMock(return_value={"txHash": "0x1234", "blockNumber": 4, "logIndex": 0})
    process_batch(store, sender, main.event_dict, main.event_data_hash, authenticate=main.authentic_outbox_event)
    sender.assert_called_once()


def test_disabled_auditing_is_not_enqueued(queued):
    store, sender, _, _ = queued
    main.add_event(None, "customer", "LOGIN", "session", "FAILURE", {}, record_blockchain=False)
    assert store.save_audit_event.call_args.args[1]["blockchain_status"] == "offchain"
    sender.assert_not_called()


def test_saved_submission_only_resumes_receipt(monkeypatch):
    web3 = MagicMock()
    receipt = web3.eth.get_transaction_receipt.return_value
    receipt.status = 1
    receipt.blockNumber = 9
    contract = web3.eth.contract.return_value
    contract.events.AuditRecorded.return_value.process_receipt.return_value = [
        {"args": {"eventId": 123}, "logIndex": 0}
    ]
    from web3 import Web3
    web3_factory = MagicMock(return_value=web3)
    web3_factory.to_bytes = Web3.to_bytes
    monkeypatch.setattr(main, "Web3", web3_factory)
    monkeypatch.setattr(main, "BLOCKCHAIN_ENABLED", True)
    monkeypatch.setattr(main, "BLOCKCHAIN_PRIVATE_KEY", "test")
    monkeypatch.setattr(main, "BLOCKCHAIN_CONTRACT_ADDRESS", "test")
    event = {
        "eventId": 123, "userId": "customer", "action": "LOGIN", "resource": "session",
        "timestamp": "2026-12-05T00:00:00+00:00", "result": "SUCCESS",
        "dataHash": "00" * 32, "submittedTxHash": "0x1234",
    }
    assert main.record_on_blockchain(event, on_submitted=MagicMock())["blockNumber"] == 9
    web3.eth.send_raw_transaction.assert_not_called()
    web3.eth.get_transaction_receipt.assert_called_once_with(bytes.fromhex("1234"))
    web3.eth.wait_for_transaction_receipt.assert_not_called()


def test_recovery_reconciles_replacement_receipt_without_broadcast():
    web3, account, contract, audit_call, save_hash = [MagicMock() for _ in range(5)]
    event = {"eventId": 749, "dataHash": "ab" * 32}
    contract.functions.auditExists.return_value.call.return_value = True
    contract.functions.verifyAudit.return_value.call.return_value = True
    contract.events.AuditRecorded.return_value.get_logs.return_value = [{"transactionHash": b"new"}]
    web3.eth.block_number = 5000

    tx_hash, receipt = main.recover_audit_submission(
        web3, account, contract, audit_call, event, b"old", save_hash
    )

    assert tx_hash == b"new"
    assert receipt == web3.eth.get_transaction_receipt.return_value
    web3.eth.send_raw_transaction.assert_not_called()


def test_recovery_reprices_only_matching_pending_audit():
    web3, account, contract, audit_call, save_hash = [MagicMock() for _ in range(5)]
    event = {"eventId": 796, "dataHash": "ab" * 32}
    contract.functions.auditExists.return_value.call.return_value = False
    web3.eth.get_transaction_count.side_effect = [247, 248]
    web3.eth.gas_price = 100
    web3.eth.get_transaction.return_value = {
        "blockNumber": None, "nonce": 247, "gas": 50000, "gasPrice": 100,
        "from": account.address, "to": contract.address, "value": 0, "type": 0, "input": b"\xab",
    }
    audit_call.build_transaction.return_value = {"data": "0xab", "gas": 50000}
    web3.eth.send_raw_transaction.return_value = b"new"

    tx_hash, _ = main.recover_audit_submission(
        web3, account, contract, audit_call, event, b"old", save_hash
    )

    assert tx_hash == b"new"
    assert audit_call.build_transaction.call_args.args[0]["nonce"] == 247
    assert account.sign_transaction.call_args.args[0]["gasPrice"] == 200
    save_hash.assert_called_once_with(b"new".hex())
