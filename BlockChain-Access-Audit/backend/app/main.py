import json
import hashlib
import hmac
import math
import os
import secrets
import sqlite3
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from web3 import Web3
from web3.exceptions import BadFunctionCallOutput, TransactionNotFound, Web3RPCError, TimeExhausted

try:
    from .crypto_utils import sha256
except ImportError:
    from crypto_utils import sha256

DB_PATH = Path(__file__).resolve().parent.parent / "database.db"
DATABASE_BACKEND = os.getenv("DATABASE_BACKEND", "firestore").lower()
ROLES = {"ADMIN", "STAFF", "AUDITOR", "CUSTOMER"}
AUDIT_ROLES = ROLES | {"ANONYMOUS"}
ROLE_IDS = {"ADMIN": 1, "STAFF": 2, "AUDITOR": 3, "CUSTOMER": 4}
ACTIONS = {
    "LOGIN", "LOGOUT", "VIEW_ACCOUNT", "VIEW_TRANSACTION",
    "TRANSFER", "CHANGE_PROFILE", "ADMIN_ACCESS",
}
BLOCKCHAIN_ENABLED = os.getenv("BLOCKCHAIN_ENABLED", "false").lower() == "true"
BLOCKCHAIN_RPC_URL = os.getenv("BLOCKCHAIN_RPC_URL", "http://127.0.0.1:8546")
BLOCKCHAIN_CONTRACT_ADDRESS = os.getenv("BLOCKCHAIN_CONTRACT_ADDRESS", "")
BLOCKCHAIN_PRIVATE_KEY = os.getenv("BLOCKCHAIN_PRIVATE_KEY", "")
BLOCKCHAIN_TX_LOCK = threading.Lock()
AUDIT_WORKER_STOP = threading.Event()
AUDIT_WORKER_THREAD = None
CONTRACT_ABI = [
    {
        "inputs": [{"name": "eventId", "type": "uint256"}],
        "name": "auditExists", "outputs": [{"name": "", "type": "bool"}],
        "stateMutability": "view", "type": "function",
    },
    {
        "inputs": [{"internalType": "address", "name": "account", "type": "address"}],
        "name": "getRole",
        "outputs": [{"internalType": "enum AccessAndAudit.Role", "name": "", "type": "uint8"}],
        "stateMutability": "view",
        "type": "function"
    },
    {
        "inputs": [
            {"internalType": "uint256", "name": "eventId", "type": "uint256"},
            {"internalType": "bytes32", "name": "userIdHash", "type": "bytes32"},
            {"internalType": "string", "name": "action", "type": "string"},
            {"internalType": "string", "name": "resource", "type": "string"},
            {"internalType": "uint256", "name": "timestamp", "type": "uint256"},
            {"internalType": "string", "name": "result", "type": "string"},
            {"internalType": "bytes32", "name": "dataHash", "type": "bytes32"}
        ],
        "name": "recordAudit",
        "outputs": [],
        "stateMutability": "nonpayable",
        "type": "function"
    },
    {
        "anonymous": False,
        "inputs": [
            {"indexed": True, "internalType": "uint256", "name": "eventId", "type": "uint256"},
            {"indexed": True, "internalType": "bytes32", "name": "userIdHash", "type": "bytes32"},
            {"indexed": True, "internalType": "address", "name": "actor", "type": "address"},
            {"indexed": False, "internalType": "string", "name": "action", "type": "string"},
            {"indexed": False, "internalType": "string", "name": "resource", "type": "string"},
            {"indexed": False, "internalType": "uint256", "name": "timestamp", "type": "uint256"},
            {"indexed": False, "internalType": "string", "name": "result", "type": "string"},
            {"indexed": False, "internalType": "bytes32", "name": "dataHash", "type": "bytes32"}
        ],
        "name": "AuditRecorded",
        "type": "event"
    },
    {
        "inputs": [
            {"internalType": "uint256", "name": "eventId", "type": "uint256"},
            {"internalType": "bytes32", "name": "expectedDataHash", "type": "bytes32"}
        ],
        "name": "verifyAudit",
        "outputs": [{"internalType": "bool", "name": "", "type": "bool"}],
        "stateMutability": "view",
        "type": "function"
    }
]

app = FastAPI(title="Blockchain Access Audit API", version="1.0.0")


def connect() -> sqlite3.Connection:
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def use_firestore() -> bool:
    return DATABASE_BACKEND == "firestore"


def firestore_store():
    try:
        from . import firestore_store as store
    except ImportError:
        import firestore_store as store
    return store


def hash_password(password: str) -> str:
    iterations = 310_000
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), iterations
    ).hex()
    return f"pbkdf2_sha256${iterations}${salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    if not stored.startswith("pbkdf2_sha256$"):
        return hmac.compare_digest(password, stored)
    try:
        _, iterations, salt, expected = stored.split("$", 3)
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt), int(iterations)
        ).hex()
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def request_ip(request: Request) -> str:
    # Uvicorn resolves forwarded client IPs here only from trusted proxies.
    return request.client.host if request.client else "unknown"


def verify_wallet_role(wallet_address: str, role: str) -> None:
    if not Web3.is_address(wallet_address):
        raise HTTPException(401, "Connect a valid MetaMask wallet before signing in")
    if not BLOCKCHAIN_ENABLED:
        return
    if not BLOCKCHAIN_CONTRACT_ADDRESS:
        raise HTTPException(503, "Thiếu BLOCKCHAIN_CONTRACT_ADDRESS")
    web3 = Web3(Web3.HTTPProvider(BLOCKCHAIN_RPC_URL))
    if not web3.is_connected():
        raise HTTPException(503, "Không kết nối được Blockchain RPC")
    contract_address = Web3.to_checksum_address(BLOCKCHAIN_CONTRACT_ADDRESS)
    if not web3.eth.get_code(contract_address):
        raise HTTPException(
            503,
            "No smart contract is deployed at BLOCKCHAIN_CONTRACT_ADDRESS on the configured RPC. Redeploy after restarting Ganache and update the address.",
        )
    contract = web3.eth.contract(
        address=contract_address,
        abi=CONTRACT_ABI,
    )
    try:
        on_chain_role = contract.functions.getRole(
            Web3.to_checksum_address(wallet_address)
        ).call()
    except BadFunctionCallOutput as error:
        raise HTTPException(
            503,
            "Could not read getRole from the configured contract. Check that BLOCKCHAIN_CONTRACT_ADDRESS points to the deployed AccessAndAudit contract.",
        ) from error
    except Exception as error:
        raise HTTPException(503, "Could not verify wallet role on blockchain; RPC unavailable") from error
    if on_chain_role != ROLE_IDS[role]:
        raise HTTPException(403, "Wallet role does not match this application account")


def init_db() -> None:
    if use_firestore():
        firestore_store().initialize()
        return
    connection = connect()
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            user_id TEXT PRIMARY KEY,
            full_name TEXT NOT NULL,
            role TEXT NOT NULL,
            password TEXT NOT NULL,
            wallet_address TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(user_id)
        );
        CREATE TABLE IF NOT EXISTS accounts (
            account_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            balance REAL NOT NULL DEFAULT 0,
            FOREIGN KEY (user_id) REFERENCES users(user_id)
        );
        CREATE TABLE IF NOT EXISTS transactions (
            transaction_id INTEGER PRIMARY KEY AUTOINCREMENT,
            from_account TEXT NOT NULL,
            to_account TEXT NOT NULL,
            amount REAL NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS transfer_requests (
            idempotency_key TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            request_hash TEXT NOT NULL,
            transaction_id INTEGER NOT NULL,
            event_id INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS audit_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            role TEXT NOT NULL,
            action TEXT NOT NULL,
            resource TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            source_ip TEXT NOT NULL,
            result TEXT NOT NULL,
            risk_level TEXT NOT NULL,
            data_hash TEXT NOT NULL,
            hash_version INTEGER NOT NULL DEFAULT 1,
            blockchain_tx_hash TEXT,
            blockchain_block_number INTEGER,
            blockchain_log_index INTEGER,
            details TEXT NOT NULL
        );
        """
    )
    user_columns = {row[1] for row in connection.execute("PRAGMA table_info(users)")}
    if "wallet_address" not in user_columns:
        connection.execute(
            "ALTER TABLE users ADD COLUMN wallet_address TEXT NOT NULL DEFAULT ''"
        )
    columns = {row[1] for row in connection.execute("PRAGMA table_info(audit_events)")}
    if "hash_version" not in columns:
        connection.execute(
            "ALTER TABLE audit_events ADD COLUMN hash_version INTEGER NOT NULL DEFAULT 1"
        )
    if "blockchain_tx_hash" not in columns:
        connection.execute("ALTER TABLE audit_events ADD COLUMN blockchain_tx_hash TEXT")
    if "blockchain_block_number" not in columns:
        connection.execute("ALTER TABLE audit_events ADD COLUMN blockchain_block_number INTEGER")
    if "blockchain_log_index" not in columns:
        connection.execute("ALTER TABLE audit_events ADD COLUMN blockchain_log_index INTEGER")
    session_columns = {row[1] for row in connection.execute("PRAGMA table_info(sessions)")}
    if "expires_at" not in session_columns:
        connection.execute("ALTER TABLE sessions ADD COLUMN expires_at TEXT NOT NULL DEFAULT ''")
    connection.commit()
    connection.close()


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_filter_time(value: str) -> str:
    try:
        normalized = value.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")
    except ValueError as error:
        raise HTTPException(400, "Thời gian lọc phải theo định dạng ISO 8601") from error


def get_current_user(authorization: str | None) -> dict[str, str]:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Bearer session token is required")
    token = authorization.removeprefix("Bearer ").strip()
    if use_firestore():
        user = firestore_store().get_session(token)
        if user is None:
            raise HTTPException(401, "Session token is invalid")
        try:
            expired = datetime.fromisoformat(user["expires_at"]) <= datetime.now(timezone.utc)
        except (TypeError, ValueError):
            expired = True
        if expired:
            firestore_store().delete_session(token)
            raise HTTPException(401, "Session has expired; sign in again")
        return {key: str(user[key]) for key in (
            "user_id", "full_name", "role", "wallet_address", "expires_at"
        )}
    connection = connect()
    user = connection.execute(
        """SELECT users.user_id, users.full_name, users.role, users.wallet_address, sessions.expires_at
        FROM sessions JOIN users USING (user_id) WHERE sessions.token = ?""",
        (token,),
    ).fetchone()
    connection.close()
    if user is None:
        raise HTTPException(401, "Session token is invalid")
    try:
        expired = datetime.fromisoformat(user["expires_at"]) <= datetime.now(timezone.utc)
    except (TypeError, ValueError):
        expired = True
    if expired:
        with connect() as cleanup:
            cleanup.execute("DELETE FROM sessions WHERE token = ?", (token,))
        raise HTTPException(401, "Session has expired; sign in again")
    return dict(user)


def ensure_user_access(current_user: dict[str, str], user_id: str) -> None:
    if current_user["user_id"] != user_id and current_user["role"] not in {"ADMIN", "STAFF"}:
        raise HTTPException(403, "Không có quyền truy cập tài khoản này")


def legacy_event_data_hash(user_id: str, action: str, resource: str,
                           details: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"userId": user_id, "action": action, "resource": resource, "details": details},
        sort_keys=True,
        separators=(",", ":"),
    )
    return sha256(canonical)


def event_data_hash(event: dict[str, Any]) -> str:
    canonical = json.dumps(
        {
            "eventId": event["eventId"],
            "userId": event["userId"],
            "role": event["role"],
            "action": event["action"],
            "resource": event["resource"],
            "timestamp": event["timestamp"],
            "sourceIp": event["sourceIp"],
            "result": event["result"],
            "riskLevel": event["riskLevel"],
            "details": event["details"],
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return sha256(canonical)


def event_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    details = row["details"]
    if isinstance(details, str):
        details = json.loads(details)
    return {
        "eventId": row["event_id"],
        "userId": row["user_id"],
        "role": row["role"],
        "action": row["action"],
        "resource": row["resource"],
        "timestamp": row["timestamp"],
        "sourceIp": row["source_ip"],
        "result": row["result"],
        "riskLevel": row["risk_level"],
        "dataHash": row["data_hash"],
        "hashVersion": row["hash_version"],
        "blockchainTxHash": row["blockchain_tx_hash"],
        "blockchainBlockNumber": row["blockchain_block_number"],
        "blockchainLogIndex": row["blockchain_log_index"],
        "blockchainStatus": dict(row).get("blockchain_status", "recorded" if row["blockchain_tx_hash"] else "offchain"),
        "anchorError": dict(row).get("anchor_error"),
        "anchorAttempts": dict(row).get("anchor_attempts", 0),
        "details": details,
    }


def validate_balance_event(row: dict[str, Any]) -> dict[str, Any]:
    event = event_dict(row)
    is_baseline = event["action"] == "ADMIN_ACCESS" and event["details"].get("kind") == "BALANCE_BASELINE"
    if (event["hashVersion"] < 2 or event_data_hash(event) != event["dataHash"]
            or (event["action"] != "TRANSFER" and not is_baseline) or event["result"] != "SUCCESS"):
        raise ValueError("Invalid balance checkpoint audit event; transfer rejected")
    return event


def chain_reader(wallet_address=None):
    if not BLOCKCHAIN_CONTRACT_ADDRESS:
        raise HTTPException(503, "Blockchain contract is not configured")
    web3 = Web3(Web3.HTTPProvider(BLOCKCHAIN_RPC_URL, request_kwargs={"timeout": 15}))
    if not web3.is_connected():
        raise HTTPException(503, "Blockchain RPC unavailable; integrity has not been verified")
    if wallet_address is None:
        if not BLOCKCHAIN_PRIVATE_KEY:
            raise HTTPException(503, "Backend blockchain signer is not configured")
        wallet_address = web3.eth.account.from_key(BLOCKCHAIN_PRIVATE_KEY).address
    contract = web3.eth.contract(address=Web3.to_checksum_address(BLOCKCHAIN_CONTRACT_ADDRESS), abi=CONTRACT_ABI)
    return contract, {"from": Web3.to_checksum_address(wallet_address)}


def read_chain_audit(event_id, data_hash, reader):
    """Read contract storage even when Firestore's tx/status metadata was removed."""
    contract, caller = reader
    try:
        if not contract.functions.auditExists(int(event_id)).call():
            return None
        return bool(contract.functions.verifyAudit(int(event_id), bytes.fromhex(data_hash)).call(caller))
    except Exception as error:
        raise HTTPException(503, "Could not verify audit on blockchain; retry when RPC is available") from error


def prepare_balance_checkpoints(store, accounts, incident=None):
    """RPC checks precede the transaction; its callback revalidates these exact events."""
    proofs, checked = {}, {}
    reader = chain_reader() if BLOCKCHAIN_ENABLED else None
    for account in accounts:
        account_id = account["account_id"]
        try:
            checkpoint_id = int(account["balance_audit_event_id"])
            if checkpoint_id not in checked:
                row = store.get_audit_event(checkpoint_id)
                if not row or int(row["event_id"]) != checkpoint_id:
                    raise ValueError("Checkpoint audit event is missing")
                event = validate_balance_event(row)
                if reader is not None:
                    anchored = read_chain_audit(checkpoint_id, event["dataHash"], reader)
                    if anchored is None:
                        if event.get("blockchainStatus") == "failed":
                            raise HTTPException(409, "CHECKPOINT_FAILED: audit anchoring failed; an Admin must review and reconcile the account before approving a new baseline")
                        raise HTTPException(409, "CHECKPOINT_PENDING: wait for blockchain confirmation before another transfer")
                    if not anchored:
                        raise HTTPException(409, "CHECKPOINT_TAMPERED: audit hash differs from blockchain; transfer blocked")
                checked[checkpoint_id] = event
            event = checked[checkpoint_id]
            matches = [s for s in event["details"].get("balanceSnapshots", []) if s.get("accountId") == account_id]
            if len(matches) != 1:
                raise ValueError("Checkpoint has no unique snapshot for this account")
            expected = float(matches[0]["after"])
            if not math.isfinite(expected) or expected < 0:
                raise ValueError("Checkpoint snapshot has an invalid balance")
            if account.get("balance") != expected or account.get("audited_balance") != expected:
                if incident is not None and reader is not None:
                    incident["restrictedAccount"] = {"accountId": account_id, "eventId": checkpoint_id}
                raise ValueError("Current balance differs from the checkpoint snapshot")
            proofs[account_id] = {"eventId": checkpoint_id, "dataHash": event["dataHash"]}
        except (KeyError, TypeError, ValueError, OverflowError) as error:
            raise HTTPException(409, f"BALANCE_CHECKPOINT_INVALID: {account_id}: {error}. Reconcile the account before transfers") from error
    return proofs


def build_balance_baseline(admin, account_id, balance, reason, source_ip="unknown", previous_id=None,
                           incident_id=None):
    event = {
        "eventId": firestore_store().reserve_id("audit_event_id"),
        "userId": admin["user_id"], "role": "ADMIN", "action": "ADMIN_ACCESS",
        "resource": account_id, "timestamp": now(), "sourceIp": source_ip,
        "result": "SUCCESS", "riskLevel": "UNASSESSED", "hashVersion": 2,
        "blockchainTxHash": None, "blockchainBlockNumber": None, "blockchainLogIndex": None,
        "blockchainStatus": "pending" if BLOCKCHAIN_ENABLED else "offchain",
        "details": {"kind": "BALANCE_BASELINE", "reason": reason, "previousEventId": previous_id,
                    "balanceSnapshots": [{"accountId": account_id, "after": balance}]},
    }
    if incident_id is not None:
        event["details"].update(kind="BALANCE_RESTORED", blockedEventId=incident_id)
    event["dataHash"] = event_data_hash(event)
    mapping = {
        "event_id": "eventId", "user_id": "userId", "role": "role", "action": "action",
        "resource": "resource", "timestamp": "timestamp", "source_ip": "sourceIp",
        "result": "result", "risk_level": "riskLevel", "data_hash": "dataHash", "hash_version": "hashVersion",
        "blockchain_tx_hash": "blockchainTxHash", "blockchain_block_number": "blockchainBlockNumber",
        "blockchain_log_index": "blockchainLogIndex", "blockchain_status": "blockchainStatus", "details": "details",
    }
    row = {stored: event[public] for stored, public in mapping.items()}
    row["anchor_due_at"] = now()
    if row["blockchain_status"] == "pending":
        row["anchor_signature"] = outbox_seal(event["dataHash"])
    return event, row


def outbox_seal(data_hash):
    secret = os.getenv("AUDIT_SIGNING_SECRET") or BLOCKCHAIN_PRIVATE_KEY
    if not secret:
        raise HTTPException(503, "An audit signing secret or blockchain signer is required")
    message = f"audit-outbox-v1:{BLOCKCHAIN_CONTRACT_ADDRESS.lower()}:{data_hash}"
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


def authentic_outbox_event(row):
    return hmac.compare_digest(str(row.get("anchor_signature", "")), outbox_seal(row["data_hash"]))


def send_signed_transaction(
    web3: Web3,
    account: Any,
    build_transaction: Callable[[int], dict[str, Any]],
    on_submitted: Callable[[str], None] | None = None,
) -> tuple[Any, Any]:
    with BLOCKCHAIN_TX_LOCK:
        for _ in range(3):
            nonce = web3.eth.get_transaction_count(account.address, "pending")
            confirmed_nonce = web3.eth.get_transaction_count(account.address, "latest")
            if nonce != confirmed_nonce:
                raise HTTPException(
                    503,
                    "Blockchain signer has a pending transaction or inconsistent RPC nonce. "
                    "Wait for confirmation and ensure only one backend uses this signer.",
                )
            transaction = build_transaction(nonce)
            signed = account.sign_transaction(transaction)
            try:
                transaction_hash = web3.eth.send_raw_transaction(signed.raw_transaction)
            except Web3RPCError as error:
                if any(message in str(error).lower() for message in (
                    "gapped-nonce", "in-flight transaction", "inflight", "nonce too low",
                )):
                    raise HTTPException(
                        503,
                        "Sepolia rejected the signer nonce. Wait for pending transactions "
                        "to confirm, use a consistent RPC endpoint, and ensure only one "
                        "backend uses this signer.",
                    ) from error
                if "replacement transaction underpriced" not in str(error).lower():
                    raise
                if web3.eth.get_transaction_count(account.address, "pending") <= nonce:
                    raise HTTPException(
                        503,
                        "Blockchain signer nonce is occupied by a pending transaction. "
                        "Ensure only one backend instance uses this signer and resolve "
                        "the pending Sepolia transaction before retrying.",
                    ) from error
                continue
            if on_submitted:
                on_submitted(transaction_hash.hex())
            try:
                # Delegated signers must not queue another transaction while this
                # one is still pending. Keep the process lock through confirmation.
                receipt = web3.eth.wait_for_transaction_receipt(transaction_hash)
            except TimeExhausted as error:
                raise HTTPException(
                    503,
                    f"Blockchain confirmation timed out; transaction may still be pending: "
                    f"{transaction_hash.hex()}. Check its status before retrying.",
                ) from error
            return transaction_hash, receipt
        raise HTTPException(
            503,
            "Blockchain signer nonce kept changing; retry the request after pending "
            "transactions are confirmed.",
        )


def record_on_blockchain(event: dict[str, Any], on_submitted=None) -> dict[str, Any] | None:
    if not BLOCKCHAIN_ENABLED:
        return None
    if not BLOCKCHAIN_CONTRACT_ADDRESS or not BLOCKCHAIN_PRIVATE_KEY:
        raise HTTPException(503, "Thiếu BLOCKCHAIN_CONTRACT_ADDRESS hoặc BLOCKCHAIN_PRIVATE_KEY")

    web3 = Web3(Web3.HTTPProvider(BLOCKCHAIN_RPC_URL))
    if not web3.is_connected():
        raise HTTPException(503, "Không kết nối được Blockchain RPC")

    account = web3.eth.account.from_key(BLOCKCHAIN_PRIVATE_KEY)
    contract = web3.eth.contract(
        address=Web3.to_checksum_address(BLOCKCHAIN_CONTRACT_ADDRESS),
        abi=CONTRACT_ABI,
    )
    audit_call = contract.functions.recordAudit(
        event["eventId"],
        bytes.fromhex(sha256(event["userId"])),
        event["action"],
        event["resource"],
        int(datetime.fromisoformat(event["timestamp"]).timestamp()),
        event["result"],
        bytes.fromhex(event["dataHash"]),
    )
    submitted_hash = event.get("submittedTxHash")
    if submitted_hash:
        # Resume confirmation after a worker restart without broadcasting again.
        transaction_hash = Web3.to_bytes(hexstr=submitted_hash)
        if on_submitted is None:
            receipt = web3.eth.wait_for_transaction_receipt(transaction_hash)
        else:
            try:
                receipt = web3.eth.get_transaction_receipt(transaction_hash)
            except TransactionNotFound:
                transaction_hash, receipt = recover_audit_submission(
                    web3, account, contract, audit_call, event, transaction_hash, on_submitted
                )
    elif on_submitted is not None and contract.functions.auditExists(event["eventId"]).call():
        transaction_hash, receipt = recover_audit_submission(
            web3, account, contract, audit_call, event, None, on_submitted
        )
    else:
        transaction_hash, receipt = submit_audit_transaction(web3, account, audit_call, on_submitted)
    if receipt.status != 1:
        raise HTTPException(502, f"Blockchain rejected Audit Event; tx={transaction_hash.hex()}")
    recorded_logs = contract.events.AuditRecorded().process_receipt(receipt)
    matching_logs = [log for log in recorded_logs if int(log["args"]["eventId"]) == event["eventId"]]
    if len(matching_logs) != 1:
        raise HTTPException(502, "Expected exactly one AuditRecorded event in receipt")
    return {
        "txHash": transaction_hash.hex(), "blockNumber": int(receipt.blockNumber),
        "logIndex": int(matching_logs[0]["logIndex"]),
    }


def recover_audit_submission(web3, account, contract, audit_call, event, original_hash, on_submitted):
    with BLOCKCHAIN_TX_LOCK:
        event_id = event["eventId"]
        expected_hash = bytes.fromhex(event["dataHash"])
        if contract.functions.auditExists(event_id).call():
            if not contract.functions.verifyAudit(event_id, expected_hash).call({"from": account.address}):
                raise HTTPException(409, "Existing on-chain audit hash differs from the signed outbox event")
            latest_block = web3.eth.block_number
            logs = contract.events.AuditRecorded().get_logs(
                from_block=max(0, latest_block - 1999), to_block=latest_block,
                argument_filters={"eventId": event_id},
            )
            if len(logs) != 1:
                raise HTTPException(503, "Audit is on-chain; receipt is outside the recent recovery window or unavailable")
            tx_hash = logs[0]["transactionHash"]
            return tx_hash, web3.eth.get_transaction_receipt(tx_hash)

        original = None
        if original_hash is not None:
            try:
                original = web3.eth.get_transaction(original_hash)
            except TransactionNotFound:
                pass
        latest = web3.eth.get_transaction_count(account.address, "latest")
        pending = web3.eth.get_transaction_count(account.address, "pending")
        if original is not None:
            expected = audit_call.build_transaction({
                "from": account.address, "nonce": original["nonce"], "gas": original["gas"],
                "chainId": web3.eth.chain_id, "gasPrice": original["gasPrice"],
            })
            if (
                original["blockNumber"] is not None or original["nonce"] != latest
                or original["from"] != account.address or original["to"] != contract.address
                or original["value"] != 0 or original["type"] != 0
                or Web3.to_bytes(hexstr=expected["data"]) != bytes(original["input"])
            ):
                raise HTTPException(503, "Previous audit transaction cannot be safely repriced")
            expected["gasPrice"] = max((original["gasPrice"] * 125 + 99) // 100, 2 * web3.eth.gas_price)
            if expected["gas"] * expected["gasPrice"] > 10**15:
                raise HTTPException(503, "Audit replacement exceeds the 0.001 ETH fee cap")
            signed = account.sign_transaction(expected)
            tx_hash = web3.eth.send_raw_transaction(signed.raw_transaction)
            on_submitted(tx_hash.hex())
            return tx_hash, web3.eth.wait_for_transaction_receipt(tx_hash)
        if latest != pending:
            raise HTTPException(503, "Previous audit hash is unavailable and the signer still has a pending nonce")

    # Recheck simulation and nonce after releasing the lock. The old hash
    # remains in Firestore until the RPC accepts the new submission.
    return submit_audit_transaction(web3, account, audit_call, on_submitted)


def submit_audit_transaction(web3, account, audit_call, on_submitted=None):
    try:
        # Simulate first so Solidity revert reasons (for example a duplicate
        # event ID or missing signer role) are visible before spending gas.
        audit_call.call({"from": account.address})
        estimated_gas = audit_call.estimate_gas({"from": account.address})
    except Exception as error:
        raise HTTPException(
            502, f"Sepolia rejected audit simulation: {str(error)[:400]}"
        ) from error
    # Leave room for the fee to rise before an audit transaction is included.
    gas_price = 2 * web3.eth.gas_price
    # Use the pending nonce so an earlier unmined transaction cannot cause a
    # replacement-underpriced error. The lock prevents concurrent requests in
    # this Render process from building transactions with the same nonce.
    return send_signed_transaction(
        web3,
        account,
        lambda nonce: audit_call.build_transaction({
            "from": account.address,
            "nonce": nonce,
            "chainId": web3.eth.chain_id,
            "gas": max(50000, estimated_gas * 120 // 100),
            "gasPrice": gas_price,
        }),
        on_submitted=on_submitted,
    )


def add_event(connection: sqlite3.Connection | None, user_id: str, action: str,
              resource: str, result: str, details: dict[str, Any],
              source_ip: str = "127.0.0.1", *,
              role_override: str | None = None,
              record_blockchain: bool = True,
              risk_level: str = "UNASSESSED", restricted_account=None) -> dict[str, Any]:
    if use_firestore():
        store = firestore_store()
        user = store.get_user(user_id) if role_override is None else None
        if role_override is None and user is None:
            raise HTTPException(404, "Không tìm thấy user")
        role = role_override if role_override is not None else user["role"]
        if role not in AUDIT_ROLES or action not in ACTIONS:
            raise HTTPException(400, "Role hoặc action không hợp lệ")
        event = {
            "eventId": store.reserve_id("audit_event_id"), "userId": user_id,
            "role": role, "action": action, "resource": resource,
            "timestamp": now(), "sourceIp": source_ip or "unknown",
            "result": result, "riskLevel": risk_level, "dataHash": "",
            "hashVersion": 2, "blockchainTxHash": None,
            "blockchainBlockNumber": None, "blockchainLogIndex": None,
            "details": details,
        }
        event["dataHash"] = event_data_hash(event)
        event["blockchainStatus"] = "pending" if BLOCKCHAIN_ENABLED and record_blockchain else "offchain"
        row = {
            "event_id": event["eventId"], "user_id": event["userId"],
            "role": event["role"], "action": event["action"],
            "resource": event["resource"], "timestamp": event["timestamp"],
            "source_ip": event["sourceIp"], "result": event["result"],
            "risk_level": event["riskLevel"], "data_hash": event["dataHash"],
            "hash_version": event["hashVersion"],
            "blockchain_tx_hash": event["blockchainTxHash"],
            "blockchain_block_number": event["blockchainBlockNumber"],
            "blockchain_log_index": event["blockchainLogIndex"],
            "details": details,
            "blockchain_status": event["blockchainStatus"],
            "anchor_due_at": now(),
            "anchor_signature": outbox_seal(event["dataHash"]) if event["blockchainStatus"] == "pending" else None,
        }
        if restricted_account:
            store.save_transfer_incident(restricted_account, row)
        else:
            store.save_audit_event(event["eventId"], row, merge=False)
        return event
    user = (
        connection.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if role_override is None else None
    )
    if role_override is None and user is None:
        raise HTTPException(404, "Không tìm thấy user")
    role = role_override if role_override is not None else user["role"]
    if role not in AUDIT_ROLES or action not in ACTIONS:
        raise HTTPException(400, "Role hoặc action không hợp lệ")
    timestamp = now()
    source_ip = source_ip or "unknown"
    cursor = connection.execute(
        """INSERT INTO audit_events
        (user_id, role, action, resource, timestamp, source_ip, result, risk_level,
         data_hash, hash_version, blockchain_tx_hash, blockchain_block_number,
         blockchain_log_index, details)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (user_id, role, action, resource, timestamp, source_ip,
         result, risk_level, "0" * 64, 2, None, None, None, json.dumps(details)),
    )
    event = {
        "eventId": cursor.lastrowid, "userId": user_id, "role": role,
        "action": action, "resource": resource, "timestamp": timestamp,
        "sourceIp": source_ip, "result": result, "riskLevel": risk_level,
        "dataHash": "", "hashVersion": 2, "blockchainTxHash": None,
        "blockchainBlockNumber": None, "blockchainLogIndex": None, "details": details,
    }
    data_hash = event_data_hash(event)
    connection.execute(
        "UPDATE audit_events SET data_hash = ? WHERE event_id = ?",
        (data_hash, cursor.lastrowid),
    )
    event["dataHash"] = data_hash
    transaction_hash = None
    if record_blockchain:
        try:
            transaction_hash = record_on_blockchain(event)
        except Exception:
            connection.rollback()
            raise
    if transaction_hash:
        connection.execute(
            """UPDATE audit_events SET blockchain_tx_hash = ?,
            blockchain_block_number = ?, blockchain_log_index = ? WHERE event_id = ?""",
            (transaction_hash["txHash"], transaction_hash["blockNumber"],
             transaction_hash["logIndex"], cursor.lastrowid),
        )
        event["blockchainTxHash"] = transaction_hash["txHash"]
        event["blockchainBlockNumber"] = transaction_hash["blockNumber"]
        event["blockchainLogIndex"] = transaction_hash["logIndex"]
    return event


@app.on_event("startup")
def startup() -> None:
    init_db()
    global AUDIT_WORKER_THREAD
    if use_firestore() and BLOCKCHAIN_ENABLED and not (AUDIT_WORKER_THREAD and AUDIT_WORKER_THREAD.is_alive()):
        AUDIT_WORKER_STOP.clear()
        AUDIT_WORKER_THREAD = threading.Thread(target=audit_worker, daemon=True, name="audit-anchor")
        AUDIT_WORKER_THREAD.start()


def audit_worker():
    import logging
    from .audit_queue import ANCHOR_POLL_SECONDS, process_batch
    logger = logging.getLogger("uvicorn.error")
    logger.info("Audit anchor worker started; idle poll interval %d seconds", ANCHOR_POLL_SECONDS)
    delay = 0
    while not AUDIT_WORKER_STOP.wait(delay):
        delay = ANCHOR_POLL_SECONDS
        try:
            full_batch = process_batch(
                firestore_store(), record_on_blockchain, event_dict, event_data_hash, authenticate=authentic_outbox_event,
            )
            if full_batch:
                delay = 0
        except Exception:
            logger.exception("Audit anchor worker failed; retrying in %d seconds", ANCHOR_POLL_SECONDS)


@app.on_event("shutdown")
def stop_audit_worker():
    AUDIT_WORKER_STOP.set()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/me")
def me(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    current_user = get_current_user(authorization)
    return {
        "user": {
            "user_id": current_user["user_id"],
            "full_name": current_user["full_name"],
            "role": current_user["role"],
            "walletAddress": current_user["wallet_address"],
        },
        "expiresAt": current_user["expires_at"],
    }


@app.post("/api/login")
def login(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    connection = None if use_firestore() else connect()
    if use_firestore():
        user = firestore_store().get_user(payload.get("userId", ""))
    else:
        user = connection.execute(
            "SELECT user_id, full_name, role, password, wallet_address FROM users WHERE user_id = ?",
            (payload.get("userId"),),
        ).fetchone()
    def record_login_failure(reason: str) -> None:
        attempted_user_id = str(payload.get("userId") or "").strip()[:128]
        event_user_id = str(user["user_id"]) if user is not None else "unauthenticated"
        event_role = user["role"] if user is not None and user["role"] in ROLES else "ANONYMOUS"
        try:
            add_event(
                connection, event_user_id, "LOGIN", "banking-session", "FAILURE",
                {"reason": reason, "attemptedUserId": attempted_user_id},
                request_ip(request), role_override=event_role, record_blockchain=False,
            )
            if connection is not None:
                connection.commit()
        finally:
            if connection is not None:
                connection.close()
    if user is None or not verify_password(payload.get("password", ""), user["password"]):
        record_login_failure("INVALID_CREDENTIALS")
        raise HTTPException(401, "Thông tin đăng nhập không đúng")
    wallet_address = str(payload.get("walletAddress", ""))
    if not user["wallet_address"] or wallet_address.lower() != user["wallet_address"].lower():
        record_login_failure("WALLET_MISMATCH")
        raise HTTPException(403, "Connected wallet is not assigned to this user")
    try:
        verify_wallet_role(wallet_address, user["role"])
    except Exception:
        if connection is not None:
            connection.close()
        raise
    if not user["password"].startswith("pbkdf2_sha256$"):
        upgraded_password = hash_password(payload["password"])
        if use_firestore():
            firestore_store().save_user(user["user_id"], {"password": upgraded_password})
        else:
            connection.execute(
                "UPDATE users SET password = ? WHERE user_id = ?",
                (upgraded_password, user["user_id"]),
            )
    session_token = secrets.token_urlsafe(32)
    created_at = now()
    expires_at = (datetime.now(timezone.utc) + timedelta(hours=8)).isoformat(timespec="seconds")
    if use_firestore():
        firestore_store().save_session(session_token, {
            "user_id": user["user_id"], "created_at": created_at,
            "expires_at": expires_at,
        })
    else:
        connection.execute(
            "INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
            (session_token, user["user_id"], created_at, expires_at),
        )
    audit = add_event(
        connection, user["user_id"], "LOGIN", "banking-session", "SUCCESS", {},
        request_ip(request),
    )
    if connection is not None:
        connection.commit()
        connection.close()
    return {
        "user": {
            "user_id": user["user_id"], "full_name": user["full_name"],
            "role": user["role"], "walletAddress": wallet_address,
        },
        "sessionToken": session_token,
        "expiresAt": expires_at,
        "audit": audit,
    }


@app.post("/api/logout")
def logout(
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    current_user = get_current_user(authorization)
    token = authorization.removeprefix("Bearer ").strip()
    if use_firestore():
        add_event(None, current_user["user_id"], "LOGOUT", "banking-session", "SUCCESS", {}, request_ip(request))
        firestore_store().delete_session(token)
    else:
        connection = connect()
        add_event(
            connection, current_user["user_id"], "LOGOUT", "banking-session", "SUCCESS", {},
            request_ip(request),
        )
        connection.execute("DELETE FROM sessions WHERE token = ?", (token,))
        connection.commit()
        connection.close()
    return {"status": "logged_out"}


@app.patch("/api/profile")
def change_profile(
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    current_user = get_current_user(authorization)
    full_name = str(payload.get("fullName", "")).strip()
    if not full_name or len(full_name) > 100:
        raise HTTPException(400, "Tên hiển thị phải có từ 1 đến 100 ký tự")
    if use_firestore():
        connection = None
        user = firestore_store().get_user(current_user["user_id"])
        old_name = user["full_name"]
        firestore_store().save_user(current_user["user_id"], {"full_name": full_name})
    else:
        connection = connect()
        old_name = connection.execute(
            "SELECT full_name FROM users WHERE user_id = ?", (current_user["user_id"],)
        ).fetchone()["full_name"]
        connection.execute(
            "UPDATE users SET full_name = ? WHERE user_id = ?",
            (full_name, current_user["user_id"]),
        )
    audit = add_event(
        connection,
        current_user["user_id"],
        "CHANGE_PROFILE",
        "profile",
        "SUCCESS",
        {"oldFullName": old_name, "newFullName": full_name},
        request_ip(request),
    )
    if connection is not None:
        connection.commit()
        connection.close()
    return {"user": {**current_user, "full_name": full_name}, "audit": audit}


@app.post("/api/admin/access")
def admin_access(
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    current_user = get_current_user(authorization)
    if current_user["role"] != "ADMIN":
        raise HTTPException(403, "Chỉ ADMIN được truy cập khu vực quản trị")
    connection = None if use_firestore() else connect()
    audit = add_event(
        connection, current_user["user_id"], "ADMIN_ACCESS", "admin-console", "SUCCESS", {},
        request_ip(request),
    )
    if connection is not None:
        connection.commit()
        connection.close()
    return {"audit": audit}


@app.post("/api/admin/customers")
def create_customer(
    payload: dict[str, Any],
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    current_user = get_current_user(authorization)
    if current_user["role"] != "ADMIN":
        raise HTTPException(403, "Only ADMIN can create customer accounts")
    verify_wallet_role(current_user["wallet_address"], "ADMIN")

    user_id = str(payload.get("userId", "")).strip()
    full_name = str(payload.get("fullName", "")).strip()
    password = str(payload.get("password", ""))
    wallet_address = str(payload.get("walletAddress", "")).strip()
    account_id = str(payload.get("accountId", "")).strip()
    balance = payload.get("initialBalance", 0)
    if not user_id or len(user_id) > 64 or not user_id.replace("-", "").replace("_", "").isalnum():
        raise HTTPException(400, "User ID must use letters, numbers, hyphens, or underscores")
    if not full_name or len(full_name) > 100:
        raise HTTPException(400, "Full name must contain 1 to 100 characters")
    if len(password) < 8:
        raise HTTPException(400, "Password must be at least 8 characters")
    if not Web3.is_address(wallet_address):
        raise HTTPException(400, "Enter a valid wallet address")
    if not account_id or len(account_id) > 32:
        raise HTTPException(400, "Enter a valid account ID")
    if isinstance(balance, bool) or not isinstance(balance, (int, float)) or not 0 <= balance <= 1_000_000_000_000:
        raise HTTPException(400, "Initial balance must be a non-negative number")

    store = firestore_store() if use_firestore() else None
    if store is not None:
        if store.get_user(user_id) is not None:
            raise HTTPException(409, "User ID already exists")
        if store.get_account(account_id) is not None:
            raise HTTPException(409, "Account ID already exists")

    if BLOCKCHAIN_ENABLED:
        if not BLOCKCHAIN_CONTRACT_ADDRESS or not BLOCKCHAIN_PRIVATE_KEY:
            raise HTTPException(503, "Blockchain contract and admin private key must be configured")
        web3 = Web3(Web3.HTTPProvider(BLOCKCHAIN_RPC_URL))
        if not web3.is_connected():
            raise HTTPException(503, "Cannot connect to blockchain RPC")
        account = web3.eth.account.from_key(BLOCKCHAIN_PRIVATE_KEY)
        contract = web3.eth.contract(
            address=Web3.to_checksum_address(BLOCKCHAIN_CONTRACT_ADDRESS),
            abi=[{
                "inputs": [
                    {"internalType": "address", "name": "account", "type": "address"},
                    {"internalType": "enum AccessAndAudit.Role", "name": "role", "type": "uint8"},
                    {"internalType": "bytes32", "name": "userIdHash", "type": "bytes32"},
                ],
                "name": "grantRole", "outputs": [], "stateMutability": "nonpayable", "type": "function",
            }, {
                "inputs": [{"internalType": "address", "name": "account", "type": "address"}],
                "name": "getRole",
                "outputs": [{"internalType": "enum AccessAndAudit.Role", "name": "", "type": "uint8"}],
                "stateMutability": "view", "type": "function",
            }],
        )
        if contract.functions.getRole(account.address).call() != ROLE_IDS["ADMIN"]:
            raise HTTPException(503, "BLOCKCHAIN_PRIVATE_KEY must belong to an ADMIN wallet on this contract")
        try:
            tx_hash, receipt = send_signed_transaction(
                web3,
                account,
                lambda nonce: contract.functions.grantRole(
                    Web3.to_checksum_address(wallet_address), ROLE_IDS["CUSTOMER"],
                    bytes.fromhex(sha256(user_id)),
                ).build_transaction({
                    "from": account.address,
                    "nonce": nonce,
                    "chainId": web3.eth.chain_id,
                    "gas": 200000,
                    "gasPrice": web3.eth.gas_price,
                }),
            )
            if receipt.status != 1:
                raise HTTPException(502, "Blockchain rejected customer role assignment")
        except HTTPException:
            raise
        except Exception as error:
            raise HTTPException(502, f"Could not assign customer role: {error}") from error

    user = {
        "user_id": user_id, "full_name": full_name, "role": "CUSTOMER",
        "password": hash_password(password), "wallet_address": Web3.to_checksum_address(wallet_address),
    }
    account_row = {
        "account_id": account_id, "user_id": user_id, "balance": float(balance),
        "audited_balance": float(balance),
        "opening_balance": float(balance),
    }
    if use_firestore():
        try:
            baseline, baseline_row = build_balance_baseline(current_user, account_id, float(balance), "Admin approved opening balance")
            account_row["balance_audit_event_id"] = baseline["eventId"]
            store.create_customer(user, account_row, baseline_row)
        except Exception as error:
            raise HTTPException(409, f"Could not create customer; check for duplicate IDs: {error}") from error
    else:
        connection = connect()
        try:
            connection.execute(
                "INSERT INTO users (user_id, full_name, role, password, wallet_address) VALUES (?, ?, ?, ?, ?)",
                (user_id, full_name, "CUSTOMER", user["password"], user["wallet_address"]),
            )
            connection.execute(
                "INSERT INTO accounts (account_id, user_id, balance) VALUES (?, ?, ?)",
                (account_id, user_id, float(balance)),
            )
            connection.commit()
        except sqlite3.IntegrityError as error:
            connection.rollback()
            raise HTTPException(409, "User ID or account ID already exists") from error
        finally:
            connection.close()

    return {"user": {"user_id": user_id, "full_name": full_name, "role": "CUSTOMER"}, "account": account_row,
            "audit": baseline if use_firestore() else None}


@app.post("/api/admin/accounts/{account_id}/checkpoint")
def establish_balance_checkpoint(account_id: str, payload: dict[str, Any], request: Request,
                                 authorization: str | None = Header(default=None)):
    admin = get_current_user(authorization)
    if admin["role"] != "ADMIN":
        raise HTTPException(403, "Only ADMIN can approve a balance baseline")
    verify_wallet_role(admin["wallet_address"], "ADMIN")
    if not use_firestore():
        raise HTTPException(400, "Balance baselines are supported by the Firestore backend")
    amount, reason = payload.get("approvedBalance"), str(payload.get("reason", "")).strip()
    if (payload.get("confirm") is not True or isinstance(amount, bool)
            or not isinstance(amount, (int, float)) or not math.isfinite(amount) or amount < 0
            or not 10 <= len(reason) <= 500):
        raise HTTPException(400, "Confirm an approved balance and provide a reconciliation reason (10-500 characters)")
    store = firestore_store()
    account = store.get_account(account_id)
    if account is None:
        raise HTTPException(404, "Account does not exist")
    if float(account["balance"]) != float(amount):
        raise HTTPException(409, "Approved balance differs from the current balance; reconcile the account first")
    event, row = build_balance_baseline(admin, account_id, float(amount), reason, request_ip(request), account.get("balance_audit_event_id"))
    try:
        store.establish_checkpoint(account, row)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    return {"audit": event, "message": "Admin-approved baseline saved; wait for blockchain confirmation before transferring"}


@app.api_route("/api/audit/logs/{event_id}/reconcile", methods=["GET", "POST"])
def reconcile_transfer_incident(event_id: int, request: Request, payload: dict[str, Any] | None = None,
                                authorization: str | None = Header(default=None)):
    reviewer = get_current_user(authorization)
    allowed = ("ADMIN",) if request.method == "POST" else ("ADMIN", "AUDITOR")
    if reviewer["role"] not in allowed:
        raise HTTPException(403, "Insufficient permission to review this incident")
    if not use_firestore() or not BLOCKCHAIN_ENABLED:
        raise HTTPException(409, "Reconciliation requires blockchain verification")
    store = firestore_store()
    row = store.get_audit_event(event_id)
    incident = (row or {}).get("details", {}).get("restrictedAccount")
    if not incident or row.get("action") != "TRANSFER" or row.get("result") != "BLOCKED":
        raise HTTPException(404, "Transfer incident not found")
    account_id = incident["accountId"]
    account = store.get_account(account_id)
    if not account or account.get("transfer_review_event_id") != event_id:
        raise HTTPException(409, "This incident is no longer the account's active restriction")
    checkpoint_id = account.get("balance_audit_event_id")
    try:
        checkpoint = validate_balance_event(store.get_audit_event(checkpoint_id) or {})
        snapshots = [item for item in checkpoint["details"]["balanceSnapshots"] if item["accountId"] == account_id]
        balance = float(snapshots[0]["after"]) if len(snapshots) == 1 else -1
        if checkpoint["eventId"] != checkpoint_id or not math.isfinite(balance) or balance < 0:
            raise ValueError("Invalid balance snapshot")
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise HTTPException(409, "Checkpoint invalid; reconcile using an approved replacement baseline") from error
    if read_chain_audit(checkpoint_id, checkpoint["dataHash"], chain_reader()) is not True:
        raise HTTPException(409, "Checkpoint is not verified on-chain; check anchoring or approve a replacement baseline")
    preview = {"accountId": account_id, "currentBalance": account.get("balance"),
               "verifiedBalance": balance, "checkpointId": checkpoint_id}
    if request.method == "GET":
        return preview
    verify_wallet_role(reviewer["wallet_address"], "ADMIN")
    payload = payload or {}
    reason = str(payload.get("reason", "")).strip()
    if (not 10 <= len(reason) <= 500 or payload.get("checkpointId") != checkpoint_id
            or payload.get("currentBalance") != preview["currentBalance"]):
        raise HTTPException(409, "Refresh the review and provide a reconciliation reason (10-500 characters)")
    event, recovery_row = build_balance_baseline(
        reviewer, account_id, balance, reason, request_ip(request), checkpoint_id, incident_id=event_id,
    )
    try:
        store.restore_transfer_account(account, checkpoint, recovery_row, validate_balance_event)
    except (KeyError, TypeError, ValueError) as error:
        raise HTTPException(409, "Account or checkpoint changed during review; verify again") from error
    return {"audit": event, "message": "Balance restored and transfer restriction released"}


@app.get("/api/accounts/{account_id}/integrity")
def account_integrity(account_id: str, authorization: str | None = Header(default=None)):
    user = get_current_user(authorization)
    if not use_firestore():
        raise HTTPException(400, "Account checkpoints require the Firestore backend")
    store = firestore_store()
    account = store.get_account(account_id)
    if account is None:
        raise HTTPException(404, "Account does not exist")
    if user["role"] not in {"ADMIN", "STAFF", "AUDITOR"} and account["user_id"] != user["user_id"]:
        raise HTTPException(403, "Cannot verify another customer's account")
    try:
        prepare_balance_checkpoints(store, [account])
    except HTTPException as error:
        if error.status_code != 409:
            raise
        return {"verified": False, "accountId": account_id,
                "integrityStatus": "PENDING" if str(error.detail).startswith("CHECKPOINT_PENDING") else "ANCHOR_FAILED" if str(error.detail).startswith("CHECKPOINT_FAILED") else "MISMATCH",
                "message": error.detail}
    return {"verified": True, "accountId": account_id,
            "integrityStatus": "ONCHAIN_MATCH" if BLOCKCHAIN_ENABLED else "LOCAL_ONLY",
            "message": "Current balance matches the blockchain-verified checkpoint" if BLOCKCHAIN_ENABLED else "Local checkpoint matches; blockchain verification disabled"}


@app.get("/api/accounts/{user_id}")
def accounts(
    user_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    current_user = get_current_user(authorization)
    ensure_user_access(current_user, user_id)
    if use_firestore():
        connection = None
        if firestore_store().get_user(user_id) is None:
            raise HTTPException(404, "Không tìm thấy user")
        rows = firestore_store().list_accounts(user_id)
    else:
        connection = connect()
        if connection.execute("SELECT 1 FROM users WHERE user_id = ?", (user_id,)).fetchone() is None:
            connection.close()
            raise HTTPException(404, "Không tìm thấy user")
        rows = connection.execute("SELECT account_id, balance FROM accounts WHERE user_id = ?", (user_id,)).fetchall()
    add_event(connection, user_id, "VIEW_ACCOUNT", "account", "SUCCESS", {}, request_ip(request))
    if connection is not None:
        connection.commit()
        connection.close()
    return {"accounts": [dict(row) for row in rows]}


@app.get("/api/beneficiaries/{account_id}")
def beneficiary(account_id: str, authorization: str | None = Header(default=None)) -> dict[str, str]:
    get_current_user(authorization)
    if use_firestore():
        row = firestore_store().get_beneficiary(account_id.strip())
    else:
        connection = connect()
        row = connection.execute(
            """SELECT accounts.account_id, users.full_name
            FROM accounts JOIN users USING (user_id) WHERE accounts.account_id = ?""",
            (account_id.strip(),),
        ).fetchone()
        connection.close()
    if row is None:
        raise HTTPException(404, "Không tìm thấy tài khoản thụ hưởng")
    return {
        "accountId": row["account_id"],
        "accountName": row["full_name"],
        "bankName": "Bancollect Bank",
    }


@app.get("/api/transactions/{user_id}")
def transactions(
    user_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    current_user = get_current_user(authorization)
    ensure_user_access(current_user, user_id)
    if use_firestore():
        connection = None
        rows = firestore_store().list_user_transactions(user_id)
    else:
        connection = connect()
        rows = connection.execute(
            """SELECT * FROM transactions WHERE from_account IN
            (SELECT account_id FROM accounts WHERE user_id = ?) OR to_account IN
            (SELECT account_id FROM accounts WHERE user_id = ?) ORDER BY created_at DESC""",
            (user_id, user_id),
        ).fetchall()
    add_event(connection, user_id, "VIEW_TRANSACTION", "transactions", "SUCCESS", {}, request_ip(request))
    if connection is not None:
        connection.commit()
        connection.close()
    return {"transactions": [dict(row) for row in rows]}


def transfer_request_hash(user_id: str, source_id: str, target_id: str, amount: float) -> str:
    return sha256(json.dumps(
        [user_id, source_id, target_id, float(amount)], separators=(",", ":")
    ))


def transfer_replay_response(
    transaction_id: int,
    event_id: int,
    *,
    store: Any = None,
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    if store is not None:
        transaction_record = store.get_transaction(transaction_id)
        audit_record = store.get_audit_event(event_id)
    else:
        transaction_record = connection.execute(
            "SELECT * FROM transactions WHERE transaction_id = ?", (transaction_id,)
        ).fetchone()
        audit_record = connection.execute(
            "SELECT * FROM audit_events WHERE event_id = ?", (event_id,)
        ).fetchone()
    if transaction_record is None or audit_record is None:
        raise HTTPException(500, "Stored idempotent transfer result is incomplete")
    return {
        "transaction": {
            "transactionId": transaction_id,
            "status": transaction_record["status"],
            "createdAt": transaction_record["created_at"],
        },
        "audit": event_dict(audit_record),
        "idempotentReplay": True,
    }


def blocked_transfer_reason(error):
    detail = str(error.detail)
    lower = detail.lower()
    for code, category, risk in (
        ("CHECKPOINT_PENDING", "WAITING", "LOW"),
        ("CHECKPOINT_FAILED", "OPERATIONAL", "MEDIUM"),
        ("CHECKPOINT_TAMPERED", "INTEGRITY", "HIGH"),
        ("BALANCE_CHECKPOINT_INVALID", "INTEGRITY", "HIGH"),
        ("ACCOUNT_REVIEW_REQUIRED", "INTEGRITY", "HIGH"),
    ):
        if detail.startswith(code):
            return code, category, risk
    if error.status_code == 503:
        return "BLOCKCHAIN_UNAVAILABLE", "INFRASTRUCTURE", "LOW"
    if error.status_code == 403:
        return "ACCESS_DENIED", "ACCESS_CONTROL", "HIGH"
    if "changed" in lower:
        return "CHECKPOINT_CHANGED", "CONCURRENCY", "LOW"
    if "checkpoint" in lower:
        return "BALANCE_CHECKPOINT_INVALID", "INTEGRITY", "HIGH"
    if "idempotency" in lower:
        return "IDEMPOTENCY_CONFLICT", "VALIDATION", "LOW"
    return "TRANSFER_REJECTED", "VALIDATION", "LOW"


def audit_blocked_transfer(user, payload, request, error, context):
    code, category, risk = blocked_transfer_reason(error)
    amount = payload.get("amount")
    amount = amount if isinstance(amount, (int, float)) and not isinstance(amount, bool) and math.isfinite(amount) else None
    # Allowlist fields: never persist arbitrary request bodies, tokens or passwords.
    details = {
        "reasonCode": code, "category": category, "httpStatus": error.status_code,
        "reason": {
            "CHECKPOINT_PENDING": "Waiting for checkpoint confirmation on blockchain",
            "CHECKPOINT_FAILED": "Checkpoint anchoring failed; Admin review required",
            "CHECKPOINT_TAMPERED": "Checkpoint hash differs from immutable blockchain evidence",
            "BALANCE_CHECKPOINT_INVALID": "Balance checkpoint is missing, invalid or does not match",
            "ACCOUNT_REVIEW_REQUIRED": "An Admin must resolve the account balance incident",
            "BLOCKCHAIN_UNAVAILABLE": "Cannot verify integrity while blockchain RPC is unavailable",
            "ACCESS_DENIED": "Actor is not allowed to transfer from the requested account",
            "CHECKPOINT_CHANGED": "Checkpoint changed while the request was being verified",
            "IDEMPOTENCY_CONFLICT": "Request key was reused for different transfer data",
            "TRANSFER_REJECTED": "Transfer request failed validation",
        }[code],
        "requestedAmount": amount,
        "attemptedUserId": str(payload.get("userId", ""))[:128],
        "toAccount": str(payload.get("toAccount", ""))[:128],
        "checkpoints": context.get("checkpoints", []),
        "transactionCreated": False,
    }
    if context.get("restrictedAccount"):
        details["restrictedAccount"] = context["restrictedAccount"]
    connection = None if use_firestore() else connect()
    try:
        event = add_event(
            connection, user["user_id"], "TRANSFER", details["toAccount"] or "transfer-request",
            "BLOCKED", details, request_ip(request), role_override=user["role"],
            record_blockchain=False, risk_level=risk, restricted_account=context.get("restrictedAccount"),
        )
        if connection is not None:
            connection.commit()
        return event
    finally:
        if connection is not None:
            connection.close()


@app.post("/api/transactions/transfer")
def transfer(
    payload: dict[str, Any],
    request: Request,
    authorization: str | None = Header(default=None),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    current_user = get_current_user(authorization)
    context = {}
    try:
        return execute_transfer(payload, request, current_user, idempotency_key, context)
    except HTTPException as error:
        try:
            event = audit_blocked_transfer(current_user, payload, request, error, context)
            error.headers = {**(error.headers or {}), "X-Audit-Recorded": "true", "X-Audit-Event-Id": str(event["eventId"])}
        except Exception:
            import logging
            logging.getLogger(__name__).exception("Could not persist blocked-transfer audit")
            error.headers = {**(error.headers or {}), "X-Audit-Recorded": "false"}
        raise


def execute_transfer(payload, request, current_user, idempotency_key, context):
    user_id, target_id, amount = payload.get("userId"), payload.get("toAccount"), payload.get("amount")
    if user_id:
        ensure_user_access(current_user, user_id)
    if (not user_id or not target_id or isinstance(amount, bool)
            or not isinstance(amount, (int, float)) or not math.isfinite(amount) or amount <= 0):
        raise HTTPException(400, "userId, toAccount và amount hợp lệ là bắt buộc")
    if not idempotency_key or not 16 <= len(idempotency_key) <= 128:
        raise HTTPException(400, "A 16–128 character Idempotency-Key header is required")
    idempotency_doc_id = sha256(f"{current_user['user_id']}:{idempotency_key}")
    if use_firestore():
        store = firestore_store()
        accounts_for_user = store.list_accounts(user_id)
        source = accounts_for_user[0] if accounts_for_user else None
        target = store.get_account(target_id)
        if source is None or target is None:
            raise HTTPException(400, "Source or destination account does not exist")
        context["checkpoints"] = [
            {"accountId": account["account_id"], "eventId": account.get("balance_audit_event_id")}
            for account in (source, target)
        ]
        if source["account_id"] == target_id:
            raise HTTPException(400, "Không thể chuyển tiền vào tài khoản nguồn")
        request_hash = transfer_request_hash(current_user["user_id"], source["account_id"], target_id, amount)
        existing_request = store.get_transfer_request(idempotency_doc_id)
        if existing_request:
            if existing_request.get("request_hash") != request_hash:
                raise HTTPException(409, "Idempotency-Key was already used for a different transfer")
            return transfer_replay_response(
                int(existing_request["transaction_id"]), int(existing_request["event_id"]), store=store
            )
        for account in (source, target):
            if account.get("transfer_review_event_id") is not None:
                raise HTTPException(409, "ACCOUNT_REVIEW_REQUIRED: an Admin must reconcile the account")
        checkpoint_proofs = prepare_balance_checkpoints(store, [source, target], incident=context)
        created_at = now()
        reserved_ids = store.reserve_ids("transaction_id", "audit_event_id")
        transaction_id = reserved_ids["transaction_id"]
        event_id = reserved_ids["audit_event_id"]
        transaction_row = {
            "transaction_id": transaction_id, "from_account": source["account_id"],
            "to_account": target_id, "amount": amount, "status": "SUCCESS",
            "created_at": created_at,
        }
        event = {
            "eventId": event_id, "userId": user_id, "role": current_user["role"],
            "action": "TRANSFER", "resource": target_id, "timestamp": created_at,
            "sourceIp": request_ip(request) or "unknown", "result": "SUCCESS",
            "riskLevel": "UNASSESSED", "dataHash": "", "hashVersion": 2,
            "blockchainTxHash": None, "blockchainBlockNumber": None,
            "blockchainLogIndex": None,
            "details": {
                "transactionId": transaction_id,
                "amount": amount,
                "balanceSnapshots": [
                    {
                        "accountId": source["account_id"],
                        "before": float(source.get("balance", 0)),
                        "after": float(source.get("balance", 0)) - amount,
                        "previousEventId": checkpoint_proofs[source["account_id"]]["eventId"],
                        "previousDataHash": checkpoint_proofs[source["account_id"]]["dataHash"],
                    },
                    {
                        "accountId": target_id,
                        "before": float(target.get("balance", 0)),
                        "after": float(target.get("balance", 0)) + amount,
                        "previousEventId": checkpoint_proofs[target_id]["eventId"],
                        "previousDataHash": checkpoint_proofs[target_id]["dataHash"],
                    },
                ],
            },
        }
        event["dataHash"] = event_data_hash(event)
        stored_event = {
            "event_id": event_id, "user_id": user_id, "role": event["role"],
            "action": event["action"], "resource": event["resource"],
            "timestamp": event["timestamp"], "source_ip": event["sourceIp"],
            "result": event["result"], "risk_level": event["riskLevel"],
            "data_hash": event["dataHash"], "hash_version": 2,
            "blockchain_tx_hash": None, "blockchain_block_number": None,
            "blockchain_log_index": None, "details": event["details"],
            "blockchain_status": "pending" if BLOCKCHAIN_ENABLED else "offchain",
            "anchor_due_at": now(),
            "anchor_signature": outbox_seal(event["dataHash"]) if BLOCKCHAIN_ENABLED else None,
        }
        try:
            atomic_result = store.transfer_atomic(
                user_id=user_id, source_id=source["account_id"], target_id=target_id,
                amount=amount,
                expected_source_balance=float(source.get("balance", 0)),
                expected_target_balance=float(target.get("balance", 0)),
                transaction_id=transaction_id,
                transaction_row=transaction_row, event=stored_event,
                idempotency_key=idempotency_doc_id, request_hash=request_hash,
                validate_checkpoint=validate_balance_event,
                checkpoint_proofs=checkpoint_proofs,
            )
        except PermissionError as error:
            raise HTTPException(403, str(error)) from error
        except ValueError as error:
            if str(error).startswith("ACCOUNT_REVIEW_REQUIRED"):
                raise HTTPException(409, str(error)) from error
            status_code = 409 if any(
                marker in str(error).lower()
                for marker in ("idempotency key", "balance checkpoint", "audited checkpoint")
            ) else 400
            raise HTTPException(status_code, str(error)) from error

        if atomic_result["duplicate"]:
            return transfer_replay_response(
                atomic_result["transaction_id"], atomic_result["event_id"], store=store
            )

        event["blockchainStatus"] = stored_event["blockchain_status"]
        return {
            "transaction": {
                "transactionId": transaction_id, "status": "SUCCESS",
                "createdAt": created_at,
            },
            "audit": event,
        }
    connection = connect()
    connection.execute("BEGIN IMMEDIATE")
    source = connection.execute("SELECT * FROM accounts WHERE user_id = ?", (user_id,)).fetchone()
    target = connection.execute("SELECT * FROM accounts WHERE account_id = ?", (target_id,)).fetchone()
    if source is None or target is None:
        connection.close()
        raise HTTPException(400, "Tài khoản đích không tồn tại hoặc số dư không đủ")
    if source["account_id"] == target_id:
        connection.close()
        raise HTTPException(400, "Không thể chuyển tiền vào tài khoản nguồn")
    request_hash = transfer_request_hash(current_user["user_id"], source["account_id"], target_id, amount)
    existing_request = connection.execute(
        "SELECT * FROM transfer_requests WHERE idempotency_key = ?", (idempotency_doc_id,)
    ).fetchone()
    if existing_request:
        if existing_request["request_hash"] != request_hash:
            connection.rollback()
            connection.close()
            raise HTTPException(409, "Idempotency-Key was already used for a different transfer")
        response = transfer_replay_response(
            existing_request["transaction_id"], existing_request["event_id"], connection=connection
        )
        connection.close()
        return response
    if source["balance"] < amount:
        connection.rollback()
        connection.close()
        raise HTTPException(400, "Insufficient balance")
    created_at = now()
    connection.execute("UPDATE accounts SET balance = balance - ? WHERE account_id = ?", (amount, source["account_id"]))
    connection.execute("UPDATE accounts SET balance = balance + ? WHERE account_id = ?", (amount, target_id))
    cursor = connection.execute(
        "INSERT INTO transactions (from_account, to_account, amount, status, created_at) VALUES (?, ?, ?, ?, ?)",
        (source["account_id"], target_id, amount, "SUCCESS", created_at),
    )
    audit = add_event(
        connection, user_id, "TRANSFER", target_id, "SUCCESS",
        {"transactionId": cursor.lastrowid, "amount": amount}, request_ip(request),
    )
    connection.execute(
        "INSERT INTO transfer_requests (idempotency_key, user_id, request_hash, transaction_id, event_id) "
        "VALUES (?, ?, ?, ?, ?)",
        (idempotency_doc_id, current_user["user_id"], request_hash, cursor.lastrowid, audit["eventId"]),
    )
    connection.commit()
    connection.close()
    return {"transaction": {"transactionId": cursor.lastrowid, "status": "SUCCESS", "createdAt": created_at}, "audit": audit}


@app.get("/api/events")
@app.get("/api/audit/logs")
def events(
    authorization: str | None = Header(default=None),
    user_id: str | None = Query(default=None, alias="userId"),
    source_ip: str | None = Query(default=None, alias="sourceIp"),
    role: str | None = None,
    action: str | None = None,
    result: str | None = None,
    from_time: str | None = Query(default=None, alias="from"),
    to_time: str | None = Query(default=None, alias="to"),
    blockchain_status: str | None = Query(default=None, alias="blockchainStatus"),
    limit: int = Query(default=50, ge=1, le=100),
    cursor: int | None = Query(default=None, ge=1),
) -> dict[str, Any]:
    current_user = get_current_user(authorization)
    if current_user["role"] not in {"ADMIN", "STAFF", "AUDITOR"}:
        raise HTTPException(403, "Chỉ ADMIN, STAFF hoặc AUDITOR được xem audit logs")
    if use_firestore():
        stored_records, next_cursor = firestore_store().list_audit_events(limit=limit, cursor=cursor)
        records = [event_dict(row) for row in stored_records]
        if user_id:
            records = [row for row in records if row["userId"] == user_id]
        if source_ip:
            records = [row for row in records if row["sourceIp"] == source_ip]
        if role:
            records = [row for row in records if row["role"] == role.upper()]
        if action:
            records = [row for row in records if row["action"] == action.upper()]
        if result:
            records = [row for row in records if row["result"] == result.upper()]
        if from_time:
            lower = normalize_filter_time(from_time)
            records = [row for row in records if row["timestamp"] >= lower]
        if to_time:
            upper = normalize_filter_time(to_time)
            records = [row for row in records if row["timestamp"] <= upper]
        if blockchain_status == "recorded":
            records = [row for row in records if row["blockchainTxHash"]]
        elif blockchain_status == "offchain":
            records = [row for row in records if not row["blockchainTxHash"]]
        elif blockchain_status:
            raise HTTPException(400, "blockchainStatus phải là recorded hoặc offchain")
        return {"count": len(records), "events": records, "logs": records, "nextCursor": next_cursor}

    filters = []
    parameters: list[Any] = []
    for column, value in (
        ("user_id", user_id), ("source_ip", source_ip),
        ("role", role.upper() if role else None),
        ("action", action.upper() if action else None),
        ("result", result.upper() if result else None),
    ):
        if value:
            filters.append(f"{column} = ?")
            parameters.append(value)
    if from_time:
        filters.append("timestamp >= ?")
        parameters.append(normalize_filter_time(from_time))
    if to_time:
        filters.append("timestamp <= ?")
        parameters.append(normalize_filter_time(to_time))
    if blockchain_status == "recorded":
        filters.append("blockchain_tx_hash IS NOT NULL")
    elif blockchain_status == "offchain":
        filters.append("blockchain_tx_hash IS NULL")
    elif blockchain_status:
        raise HTTPException(400, "blockchainStatus phải là recorded hoặc offchain")
    if cursor is not None:
        filters.append("event_id < ?")
        parameters.append(cursor)
    where_clause = f"WHERE {' AND '.join(filters)}" if filters else ""
    connection = connect()
    rows = connection.execute(
        f"SELECT * FROM audit_events {where_clause} ORDER BY event_id DESC LIMIT ?",
        [*parameters, limit],
    ).fetchall()
    connection.close()
    records = [event_dict(row) for row in rows]
    next_cursor = records[-1]["eventId"] if len(records) == limit else None
    return {"count": len(records), "events": records, "logs": records, "nextCursor": next_cursor}


@app.get("/api/audit/my-logs")
def my_audit_logs(
    authorization: str | None = Header(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    cursor: int | None = Query(default=None, ge=1),
) -> dict[str, Any]:
    current_user = get_current_user(authorization)
    if use_firestore():
        stored_records, next_cursor = firestore_store().list_user_audit_events(
            current_user["user_id"], limit=limit, cursor=cursor
        )
        records = [event_dict(row) for row in stored_records]
        return {"count": len(records), "events": records, "nextCursor": next_cursor}
    connection = connect()
    rows = connection.execute(
        "SELECT * FROM audit_events WHERE user_id = ? AND (? IS NULL OR event_id < ?) ORDER BY event_id DESC LIMIT ?",
        (current_user["user_id"], cursor, cursor, limit),
    ).fetchall()
    connection.close()
    records = [event_dict(row) for row in rows]
    next_cursor = records[-1]["eventId"] if len(records) == limit else None
    return {"count": len(records), "events": records, "nextCursor": next_cursor}


@app.get("/api/audit/logs/{event_id}")
def audit_detail(
    event_id: int,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    current_user = get_current_user(authorization)
    if use_firestore():
        row = firestore_store().get_audit_event(event_id)
        if row is None:
            raise HTTPException(404, "Không tìm thấy Audit Event")
        if current_user["role"] not in {"ADMIN", "STAFF", "AUDITOR"} and row["user_id"] != current_user["user_id"]:
            raise HTTPException(403, "Không có quyền xem Audit Event này")
        return {"event": event_dict(row)}
    connection = connect()
    row = connection.execute(
        "SELECT * FROM audit_events WHERE event_id = ?", (event_id,)
    ).fetchone()
    connection.close()
    if row is None:
        raise HTTPException(404, "Không tìm thấy Audit Event")
    if current_user["role"] not in {"ADMIN", "STAFF", "AUDITOR"} and row["user_id"] != current_user["user_id"]:
        raise HTTPException(403, "Không có quyền xem Audit Event này")
    return {"event": event_dict(row)}


@app.post("/api/verify-integrity")
def verify_integrity(
    payload: dict[str, Any],
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    current_user = get_current_user(authorization)
    if current_user["role"] not in {"ADMIN", "STAFF", "AUDITOR", "CUSTOMER"}:
        raise HTTPException(403, "Không có quyền xác minh audit")
    event_id = payload.get("eventId")
    if use_firestore():
        row = firestore_store().get_audit_event(int(event_id)) if event_id is not None else None
    else:
        connection = connect()
        row = connection.execute("SELECT * FROM audit_events WHERE event_id = ?", (event_id,)).fetchone()
        connection.close()
    if row is None:
        return {"verified": False, "message": "Không tìm thấy Audit Event"}
    if current_user["role"] == "CUSTOMER" and row["user_id"] != current_user["user_id"]:
        raise HTTPException(403, "Không có quyền xác minh Audit Event của tài khoản khác")
    details = row["details"] if isinstance(row["details"], dict) else json.loads(row["details"])
    if row["hash_version"] >= 2:
        recalculated_hash = event_data_hash(event_dict(row))
    else:
        recalculated_hash = legacy_event_data_hash(
            row["user_id"], row["action"], row["resource"], details
        )
    database_match = recalculated_hash == row["data_hash"]
    on_chain_match: bool | None = None
    if BLOCKCHAIN_ENABLED:
        on_chain_match = read_chain_audit(
            event_id, recalculated_hash, chain_reader(current_user["wallet_address"])
        )
    balance_match: bool | None = None
    transaction_match: bool | None = None
    event = event_dict(row)
    snapshots = details.get("balanceSnapshots", [])
    transaction_id = details.get("transactionId")
    if database_match and event["action"] == "TRANSFER" and transaction_id is not None:
        try:
            transaction_id = int(transaction_id)
            if use_firestore():
                transaction_record = firestore_store().get_transaction(transaction_id)
            else:
                connection = connect()
                transaction_record = connection.execute(
                    "SELECT * FROM transactions WHERE transaction_id = ?", (transaction_id,)
                ).fetchone()
                connection.close()
            transaction_match = transaction_record is not None
            if transaction_record is not None:
                expected_amount = float(details["amount"])
                actual_amount = float(transaction_record["amount"])
                transaction_match = (
                    int(transaction_record["transaction_id"]) == transaction_id
                    and math.isclose(actual_amount, expected_amount, rel_tol=1e-9, abs_tol=1e-6)
                    and transaction_record["to_account"] == event["resource"]
                    and transaction_record["status"] == event["result"]
                )
                if snapshots:
                    if len(snapshots) != 2:
                        transaction_match = False
                    else:
                        transaction_match = transaction_match and (
                            transaction_record["from_account"] == snapshots[0]["accountId"]
                            and transaction_record["to_account"] == snapshots[1]["accountId"]
                            and math.isclose(
                                float(snapshots[0]["before"]) - float(snapshots[0]["after"]),
                                expected_amount, rel_tol=1e-9, abs_tol=1e-6,
                            )
                            and math.isclose(
                                float(snapshots[1]["after"]) - float(snapshots[1]["before"]),
                                expected_amount, rel_tol=1e-9, abs_tol=1e-6,
                            )
                        )
        except (KeyError, TypeError, ValueError):
            transaction_match = False
    if use_firestore() and database_match and snapshots:
        store = firestore_store()
        # Older valid events should not fail after later transfers update the accounts.
        accounts = [store.get_account(str(item["accountId"])) for item in snapshots]
        applicable = 0
        balance_match = True
        for item, account in zip(snapshots, accounts):
            if account is None:
                balance_match = False
                break
            if account.get("balance_audit_event_id") != int(event_id):
                continue  # A later transfer can legitimately supersede this snapshot.
            applicable += 1
            try:
                expected = float(item["after"])
                if (not math.isfinite(expected) or float(account["balance"]) != expected
                        or float(account["audited_balance"]) != expected):
                    balance_match = False
                    break
            except (KeyError, TypeError, ValueError):
                balance_match = False
                break
        if applicable == 0 and balance_match:
            balance_match = None
    verified = (
        database_match
        and (on_chain_match is not False)
        and (balance_match is not False)
        and (transaction_match is not False)
    )
    if not database_match:
        message = "Audit data was changed: the hash does not match"
    elif on_chain_match is False:
        message = "Audit data/hash differs from immutable blockchain evidence"
    elif transaction_match is False:
        message = "Audit hash matches, but the transaction record differs from its audit event"
    elif balance_match is False:
        message = "Audit hash matches, but current balance differs from its verified checkpoint"
    elif verified and on_chain_match:
        message = (
            "Hash, current account balances, and blockchain match"
            if balance_match else "Hash matches Firestore and blockchain"
        )
    elif verified:
        message = (
            "Hash and current account balances match; event is off-chain"
            if balance_match else "Hash matches the off-chain audit data"
        )
    else:
        message = "Audit data was changed: the hash does not match"
    if verified and on_chain_match is not True and event.get("blockchainStatus") == "pending":
        message = "Local audit checks passed; blockchain anchoring is pending, no on-chain verification yet"
    elif verified and on_chain_match is not True and event.get("blockchainStatus") == "failed":
        message = "Local audit checks passed; blockchain anchoring failed, no on-chain verification yet"
    return {
        "verified": verified,
        "integrityStatus": "MISMATCH" if not verified else "ONCHAIN_MATCH" if on_chain_match is True else "PENDING" if event.get("blockchainStatus") == "pending" else "LOCAL_ONLY",
        "auditHashMatch": database_match,
        "balanceScope": "current checkpoint" if balance_match is not None else "not checked / superseded",
        "message": message,
        "balanceMatch": balance_match,
        "transactionMatch": transaction_match,
        "storedHash": row["data_hash"],
        "recalculatedHash": recalculated_hash,
        "onChainVerified": on_chain_match,
        "event": event,
    }


# Wrap the complete FastAPI app so CORS headers are also added to unhandled
# error responses. Otherwise browsers hide a server-side 500 as "Failed to fetch".
app = CORSMiddleware(
    app=app,
    allow_origins=[
        origin.strip()
        for origin in os.getenv(
            "CORS_ORIGINS",
            "http://localhost:5500,http://127.0.0.1:5500,https://tieuluanchuyennganh-551bf.web.app,https://tieuluanchuyennganh-551bf.firebaseapp.com",
        ).split(",")
        if origin.strip()
    ],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Audit-Recorded", "X-Audit-Event-Id"],
)
