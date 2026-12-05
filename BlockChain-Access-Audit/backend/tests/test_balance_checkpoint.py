"""Exercise the Firestore transfer callback without accessing a cloud project."""
from unittest.mock import MagicMock

import pytest

from app import firestore_store as store
from app import main


def run_transfer(monkeypatch, source, target, previous=None, proofs=None):
    context = MagicMock()
    documents = {}

    def document(collection, name):
        key = (collection, name)
        if key not in documents:
            ref = MagicMock()
            value = {("accounts", "SRC"): source, ("accounts", "DST"): target,
                     ("audit_events", "1"): previous}.get(key)
            ref.get.return_value.exists = value is not None
            ref.get.return_value.to_dict.return_value = value
            documents[key] = ref
        return documents[key]

    database = MagicMock()
    database.collection.side_effect = lambda collection: MagicMock(
        document=lambda name: document(collection, name)
    )
    database.transaction.return_value = context
    monkeypatch.setattr(store, "client", lambda: database)
    monkeypatch.setattr(store, "transactional", lambda callback: callback)
    args = dict(
        user_id="customer", source_id="SRC", target_id="DST", amount=10,
        expected_source_balance=source["balance"], expected_target_balance=target["balance"],
        transaction_id=1, transaction_row={"amount": 10}, event={"event_id": 2},
        idempotency_key="demo-transfer-key", request_hash="hash",
        validate_checkpoint=main.validate_balance_event,
        checkpoint_proofs=proofs,
    )
    return context, lambda: store.transfer_atomic(**args)


@pytest.mark.parametrize("side", ["source", "target"])
@pytest.mark.parametrize("attack", ["change", "missing", "nan", "invalid"])
def test_tampering_cannot_become_a_new_checkpoint(monkeypatch, side, attack):
    source = {"user_id": "customer", "balance": 100, "audited_balance": 100, "opening_balance": 100}
    target = {"user_id": "other", "balance": 50, "audited_balance": 50, "opening_balance": 50}
    account = source if side == "source" else target
    if attack == "change":
        account["balance"] += 1000
    elif attack == "missing":
        del account["audited_balance"]
    else:
        account["audited_balance"] = float("nan") if attack == "nan" else "broken"
    context, transfer = run_transfer(monkeypatch, source, target)
    with pytest.raises(ValueError, match="checkpoint"):
        transfer()
    context.update.assert_not_called()
    context.create.assert_not_called()


def test_restored_balances_allow_transfer(monkeypatch):
    source = {"user_id": "customer", "balance": 100, "audited_balance": 100, "opening_balance": 100}
    target = {"user_id": "other", "balance": 50, "audited_balance": 50, "opening_balance": 50}
    context, transfer = run_transfer(monkeypatch, source, target)
    assert transfer()["duplicate"] is False
    updates = [call.args[1] for call in context.update.call_args_list]
    assert updates == [
        {"balance": 90, "audited_balance": 90, "balance_audit_event_id": 2},
        {"balance": 60, "audited_balance": 60, "balance_audit_event_id": 2},
    ]
    assert context.create.call_count == 3


def prior_transfer():
    row = dict(event_id=1, user_id="customer", role="CUSTOMER", action="TRANSFER",
               resource="DST", timestamp="2026-12-05T00:00:00+00:00", source_ip="test",
               result="SUCCESS", risk_level="UNASSESSED", hash_version=2,
               blockchain_tx_hash=None, blockchain_block_number=None, blockchain_log_index=None,
               data_hash="", details={"balanceSnapshots": [
                   {"accountId": "SRC", "after": 100}, {"accountId": "DST", "after": 50}
               ]})
    row["data_hash"] = main.event_data_hash(main.event_dict(row))
    return row


@pytest.mark.parametrize("side", ["source", "target"])
def test_editing_both_balance_fields_cannot_launder_funds(monkeypatch, side):
    source = dict(user_id="customer", balance=100, audited_balance=100, balance_audit_event_id=1)
    target = dict(user_id="other", balance=50, audited_balance=50, balance_audit_event_id=1)
    account = source if side == "source" else target
    account["balance"] += 1000
    account["audited_balance"] += 1000
    context, transfer = run_transfer(monkeypatch, source, target, prior_transfer())
    with pytest.raises(ValueError, match="audit snapshot"):
        transfer()
    context.create.assert_not_called()
    context.update.assert_not_called()


def test_original_audit_snapshot_allows_next_transfer(monkeypatch):
    source = dict(user_id="customer", balance=100, audited_balance=100, balance_audit_event_id=1)
    target = dict(user_id="other", balance=50, audited_balance=50, balance_audit_event_id=1)
    _, transfer = run_transfer(monkeypatch, source, target, prior_transfer())
    assert transfer()["duplicate"] is False


def test_changed_snapshot_with_old_hash_blocks_transfer(monkeypatch):
    source = dict(user_id="customer", balance=100, audited_balance=100, balance_audit_event_id=1)
    target = dict(user_id="other", balance=50, audited_balance=50, balance_audit_event_id=1)
    row = prior_transfer()
    row["details"]["balanceSnapshots"][0]["after"] = 1000
    context, transfer = run_transfer(monkeypatch, source, target, row)
    with pytest.raises(ValueError, match="invalid balance checkpoint"):
        transfer()
    context.update.assert_not_called()


def test_event_changed_after_rpc_check_is_rejected_inside_transaction(monkeypatch):
    source = dict(user_id="customer", balance=100, audited_balance=100, balance_audit_event_id=1)
    target = dict(user_id="other", balance=50, audited_balance=50, balance_audit_event_id=1)
    row = prior_transfer()
    proofs = {n: {"eventId": 1, "dataHash": row["data_hash"]} for n in ("SRC", "DST")}
    row["details"]["untrustedExtra"] = True
    row["data_hash"] = main.event_data_hash(main.event_dict(row))
    context, transfer = run_transfer(monkeypatch, source, target, row, proofs)
    with pytest.raises(ValueError, match="hash changed after blockchain"):
        transfer()
    context.update.assert_not_called()


def test_pointer_changed_after_rpc_check_is_rejected_inside_transaction(monkeypatch):
    source = dict(user_id="customer", balance=100, audited_balance=100, balance_audit_event_id=2)
    target = dict(user_id="other", balance=50, audited_balance=50, balance_audit_event_id=1)
    row = prior_transfer()
    proofs = {n: {"eventId": 1, "dataHash": row["data_hash"]} for n in ("SRC", "DST")}
    context, transfer = run_transfer(monkeypatch, source, target, row, proofs)
    with pytest.raises(ValueError, match="checkpoint changed during verification"):
        transfer()
    context.create.assert_not_called()
