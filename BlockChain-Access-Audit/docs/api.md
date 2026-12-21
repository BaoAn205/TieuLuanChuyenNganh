# API Reference

Base URL: `http://127.0.0.1:8000`. Protected endpoints require `Authorization: Bearer <sessionToken>`. Sessions expire after 8 hours. Passwords are stored as PBKDF2-SHA256 hashes; existing plaintext demo passwords are upgraded after a successful login. Login also requires the assigned MetaMask wallet and, with blockchain enabled, verifies its role against the configured contract.

## Endpoints

| Method | Path | Access | Description |
| --- | --- | --- | --- |
| `GET` | `/health` | Public | API health |
| `POST` | `/api/login` | Public | Verify credentials and create session; audit success, invalid credentials and mismatched wallet |
| `POST` | `/api/logout` | Authenticated | Audit `LOGOUT`, revoke current session |
| `PATCH` | `/api/profile` | Authenticated | Update own display name, audit `CHANGE_PROFILE` |
| `GET` | `/api/accounts/{user_id}` | Own user; ADMIN/STAFF may access another user | Return account(s), audit `VIEW_ACCOUNT` |
| `GET` | `/api/accounts/{account_id}/integrity` | Account owner or ADMIN/STAFF/AUDITOR | Check current balance against a checkpoint verified directly on-chain |
| `POST` | `/api/admin/accounts/{account_id}/checkpoint` | ADMIN only | Approve a reconciled current balance as a new, audited baseline; does not change balance |
| `GET` | `/api/audit/logs/{event_id}/reconcile` | ADMIN or AUDITOR | Preview the active restriction and verified checkpoint |
| `POST` | `/api/audit/logs/{event_id}/reconcile` | ADMIN only | Restore verified balance and release the restriction |
| `GET` | `/api/beneficiaries/{account_id}` | Authenticated | Resolve recipient account name and bank |
| `GET` | `/api/transactions/{user_id}` | Own user; ADMIN/STAFF may access another user | Return simulated transactions, audit `VIEW_TRANSACTION` |
| `POST` | `/api/transactions/transfer` | Authenticated | Simulate an internal transfer and audit `TRANSFER` |
| `POST` | `/api/admin/access` | ADMIN only | Audit `ADMIN_ACCESS` |
| `POST` | `/api/admin/customers` | ADMIN only | Create customer and account; hash password and grant on-chain role when enabled |
| `GET` | `/api/me` | Authenticated | Restore current user/role after frontend reload |
| `GET` | `/api/audit/my-logs` | Authenticated | Return only events owned by current user |
| `GET` | `/api/audit/logs?userId=&sourceIp=&role=&action=&from=&to=&blockchainStatus=` | ADMIN/STAFF/AUDITOR | Filter audit list by user, source IP, role, action, time range, and chain status |
| `GET` | `/api/audit/logs/{event_id}` | Owner or ADMIN/STAFF/AUDITOR | Return one event, enforce owner isolation |
| `GET` | `/api/events` | ADMIN/STAFF/AUDITOR | Compatibility alias for audit logs |
| `POST` | `/api/verify-integrity` | Authenticated | Recompute hash and, when present, compare with on-chain hash |

## Request examples

Authenticated denied transfer requests preserve their original 400/403/409/503
status and detail, and return `X-Audit-Recorded:true` / `X-Audit-Event-Id` when
the off-chain `TRANSFER/BLOCKED` event was saved. A logging failure returns
`X-Audit-Recorded:false`; the transfer stays blocked. No token/password or raw
request body is copied into the audit. `/api/audit/logs?result=BLOCKED&action=TRANSFER`
filters these logs within each page. Verifying a BLOCKED event verifies the log's
integrity; it does not imply a transfer succeeded.

Login:

```json
{"userId":"<Firestore user ID>","password":"<password>","walletAddress":"0x..."}
```

Transfer:

```json
{"userId":"<signed-in user ID>","toAccount":"<recipient account ID>","amount":1000}
```

Verify:

```json
{"eventId":1}
```

## Response shapes

Successful login returns `user`, `sessionToken`, `expiresAt`, and the `LOGIN` audit event. A failed credential check returns the same generic HTTP `401` response, creates no session, and stores a `LOGIN` event with `result=FAILURE`, source IP, and attempted user ID (never the password). Unknown user IDs are represented by `userId=unauthenticated`, `role=ANONYMOUS`; known IDs use their account role. Failed attempts are stored off-chain to avoid creating an unbounded stream of blockchain transactions from unauthenticated requests. A correct password with an unassigned or mismatched wallet returns 403 and records off-chain `LOGIN/FAILURE` with `details.reason=WALLET_MISMATCH`. This address comparison does not prove wallet ownership. A transfer returns `transaction` and `audit`; the audit object includes `eventId`, `dataHash`, and `blockchainTxHash` which can be null until anchoring completes.

Audit logs return both `logs` and `events` arrays for compatibility. Each event includes `eventId`, `userId`, `role`, `action`, `resource`, `timestamp`, `sourceIp`, `result`, `riskLevel`, `dataHash`, `hashVersion`, `blockchainTxHash`, and `details`.

When the event is on-chain, it also includes `blockchainBlockNumber` and `blockchainLogIndex`; the receipt's `AuditRecorded` log is matched by event ID before saving. `/api/audit/logs` accepts `userId`, `sourceIp`, `role`, `action`, `from`, `to`, and `blockchainStatus=recorded|offchain` query parameters. In Firestore, filters apply after pagination (`limit` 1–100, default 50, use `nextCursor` as `cursor`). The `offchain` filter includes pending and failed records without a recorded hash. Customer access to audit listings is limited to `/api/audit/my-logs` and owned event detail.

Integrity verification returns `verified` (local/overall checks), `integrityStatus`, `auditHashMatch`, `balanceMatch`, `balanceScope`, `transactionMatch`, `onChainVerified`, and the event. `integrityStatus` is `ONCHAIN_MATCH`, `PENDING`, `LOCAL_ONLY`, or `MISMATCH`. Never infer an on-chain match from `verified` alone. Contract storage is checked even if Firestore's tx hash/status was removed; RPC failures return 503 rather than a false tampering verdict. Historical event checks do not claim to verify a current balance superseded by a newer event; use the account integrity endpoint for that.

In Firestore mode with blockchain enabled, transfers require both accounts' referenced checkpoints to match their balances and immutable contract hashes. Missing/pending checkpoints return 409; RPC failure returns 503. The Firestore transaction revalidates the proofs before writes. Transfers return a pending audit, and another transfer involving those balances must wait for anchoring.

Admin baseline request: `{"approvedBalance":10000,"reason":"Reconciled demo opening balance","confirm":true}`. The approved amount must equal the current balance. The endpoint stores a new audit and checkpoint pointer atomically. It neither repairs past transactions nor automatically decides the correct balance. Baseline authority is the authenticated Admin.

Reconciliation requires Firestore and blockchain verification. Use the active blocked event ID. Send the preview’s `checkpointId` and `currentBalance` unchanged plus a `reason` of 10–500 characters. The server obtains the restored amount from the verified snapshot. Refresh stale previews on 409. Baseline approval also requires a reason of 10–500 characters and does not clear a restriction.

The transfer and banking endpoints are for demonstration only; they do not move real money.
