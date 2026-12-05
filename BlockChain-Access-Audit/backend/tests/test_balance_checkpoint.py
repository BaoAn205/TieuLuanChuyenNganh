"""Exercise the Firestore transfer callback without accessing a cloud project."""
from unittest.mock import MagicMock

import pytest

from app import firestore_store as store


def run_transfer(monkeypatch, source, target):
    context = MagicMock()
    documents = {}

    def document(collection, name):
        key = (collection, name)
        if key not in documents:
            ref = MagicMock()
            value = {("accounts", "SRC"): source, ("accounts", "DST"): target}.get(key)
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
    )
    return context, lambda: store.transfer_atomic(**args)


@pytest.mark.parametrize("side", ["source", "target"])
@pytest.mark.parametrize("attack", ["change", "missing", "nan", "invalid"])
def test_tampering_cannot_become_a_new_checkpoint(monkeypatch, side, attack):
    source = {"user_id": "customer", "balance": 100, "audited_balance": 100}
    target = {"user_id": "other", "balance": 50, "audited_balance": 50}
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
    source = {"user_id": "customer", "balance": 100, "audited_balance": 100}
    target = {"user_id": "other", "balance": 50, "audited_balance": 50}
    context, transfer = run_transfer(monkeypatch, source, target)
    assert transfer()["duplicate"] is False
    updates = [call.args[1] for call in context.update.call_args_list]
    assert updates == [
        {"balance": 90, "audited_balance": 90, "balance_audit_event_id": 2},
        {"balance": 60, "audited_balance": 60, "balance_audit_event_id": 2},
    ]
    assert context.create.call_count == 3
