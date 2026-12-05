from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from web3.exceptions import TimeExhausted, Web3RPCError

from app import main


def signer_setup():
    web3, account, builder = MagicMock(), MagicMock(), MagicMock()
    web3.eth.get_transaction_count.return_value = 5
    return web3, account, builder


def test_signer_waits_for_confirmation_while_locked():
    web3, account, builder = signer_setup()

    def confirm(tx_hash):
        assert main.BLOCKCHAIN_TX_LOCK.locked()
        return {"status": 1}

    web3.eth.wait_for_transaction_receipt.side_effect = confirm
    tx_hash, receipt = main.send_signed_transaction(web3, account, builder)
    assert receipt == {"status": 1}
    assert tx_hash == web3.eth.send_raw_transaction.return_value
    builder.assert_called_once_with(5)
    assert not main.BLOCKCHAIN_TX_LOCK.locked()


def test_pending_signer_is_rejected_before_signing():
    web3, account, builder = signer_setup()
    web3.eth.get_transaction_count.side_effect = [6, 5]
    with pytest.raises(HTTPException) as caught:
        main.send_signed_transaction(web3, account, builder)
    assert caught.value.status_code == 503
    account.sign_transaction.assert_not_called()
    web3.eth.send_raw_transaction.assert_not_called()


@pytest.mark.parametrize("message", [
    "gapped-nonce tx from delegated accounts",
    "in-flight transaction limit reached",
    "nonce too low",
])
def test_nonce_rejections_return_service_unavailable(message):
    web3, account, builder = signer_setup()
    web3.eth.send_raw_transaction.side_effect = Web3RPCError(message)
    with pytest.raises(HTTPException) as caught:
        main.send_signed_transaction(web3, account, builder)
    assert caught.value.status_code == 503
    assert web3.eth.send_raw_transaction.call_count == 1
    web3.eth.wait_for_transaction_receipt.assert_not_called()


def test_confirmation_timeout_does_not_resubmit():
    web3, account, builder = signer_setup()
    web3.eth.wait_for_transaction_receipt.side_effect = TimeExhausted("pending")
    with pytest.raises(HTTPException) as caught:
        main.send_signed_transaction(web3, account, builder)
    assert caught.value.status_code == 503
    assert "may still be pending" in caught.value.detail
    assert web3.eth.send_raw_transaction.call_count == 1
