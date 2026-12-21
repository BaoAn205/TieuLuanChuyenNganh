# System Architecture

## Request and audit flow

```text
Browser UI + MetaMask
  -> FastAPI password/session + wallet binding
  -> contract getRole(wallet) role check
  -> Firestore transaction or document write + canonical Audit Event
  -> dataHash = SHA-256(canonical event JSON)
  -> For eligible events, the backend worker signs recordAudit transaction
  -> Ethereum Sepolia via Web3.py
  -> Audit Dashboard verifies off-chain fields against dataHash and contract
```

The banking UI is a simulation. No external bank, card processor, real payment rail, or real funds are involved. The signer spends test ETH on Sepolia.

## Storage boundaries

### Cloud Firestore (off-chain)

Stores demo users, salted password hashes, sessions, account balances, simulated transactions, full audit rows, transaction hashes, block numbers and log indexes. Audit details stay off-chain.

### Smart contract (on-chain)

`AccessAndAudit.sol` stores `eventId`, a SHA-256 user ID hash, action, resource, timestamp, result, `dataHash`, and the transaction actor. It does not store passwords, account balances, names, or transaction details.

## Audit hash format

New records use hash version 2. The canonical JSON includes:

- `eventId`, `userId`, `role`, `action`, `resource`
- `timestamp`, `sourceIp`, `result`, `riskLevel`
- `details`

Keys are sorted and JSON separators are compact before SHA-256. `dataHash`, `blockchainTxHash`, and the internal hash version are excluded from the canonical payload. Existing rows are migrated as version 1 and continue to use the legacy canonical fields (`userId`, `action`, `resource`, `details`) so old records are not incorrectly reported as tampered.

The API recomputes the event hash. With blockchain enabled it checks contract storage even if receipt metadata is missing. Verification can also compare the linked transaction and current checkpoint balances. A superseded snapshot cannot establish today’s balance.

The Firestore worker prioritizes successful transfers and baselines within the due window. Confirmation order may differ from event ID order. Receipt metadata links the matching AuditRecorded log to the Firestore event. See [worker configuration](../backend/README.md).

## Access control

The contract defines `ADMIN`, `STAFF`, `AUDITOR`, and `CUSTOMER`; only ADMIN can grant/revoke roles, ADMIN/STAFF can record audit, and ADMIN/STAFF/AUDITOR can read audit. Customer can read only its own audit through `getMyAudit`.

Login requires the MetaMask address assigned to the selected user and, when blockchain is enabled, verifies its contract role before creating a session. The backend still writes audit records through one configured signer, so the on-chain `actor` is the backend signer rather than the end user's wallet; user identity is represented by `userIdHash`.

The login request supplies an address without a signed challenge. The role check alone cannot establish control of the wallet.

## Runtime configuration

[Backend setup](../backend/README.md) describes Firestore, the Sepolia RPC and signer. SQLite and Ganache are used for isolated integration tests. [Contract setup](../blockchain/README.md) describes Hardhat and deployment.
