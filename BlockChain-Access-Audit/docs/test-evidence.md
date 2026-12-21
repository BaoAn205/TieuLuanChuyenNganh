# Kết quả kiểm thử

## Lần chạy cục bộ trên mã nguồn backup2 (9db4f5e)

| Thư mục | Lệnh PowerShell | Kết quả |
| --- | --- | --- |
| `blockchain` | `npm.cmd test` | 15 bài Hardhat đạt |
| `backend` | `.\.venv-firestore\Scripts\python.exe -m pytest -p no:cacheprovider tests -q --tb=short` | 77 bài đạt, 6 cảnh báo |

Bộ backend gồm 10 bài tích hợp dùng SQLite tạm và Ganache. Các bài kiểm thử cục bộ không xác nhận trạng thái của Render, Firestore hay Sepolia. Xem [kịch bản thủ công](attack-demos.md) để đối chiếu trên môi trường demo.

## Kết quả lịch sử

Các số liệu dưới đây thuộc những phiên bản trước, không cộng vào kết quả trên.

### Phase 1 Test Evidence

Evidence captured from the local workspace on 2026-10-06. Automated results are from isolated Ganache instances created by the integration fixture.

### Automated checks

| Check | Command | Result |
| --- | --- | --- |
| Smart contract unit tests | `cd blockchain; npm test` | 15 passing |
| Backend/blockchain integration | `cd backend; .\.venv\Scripts\python.exe -m pytest tests -q` | 9 passed |
| Frontend script syntax | `node --check js/app.js`, `audit.js`, `wallet.js` | Exit code 0 |
| Workspace diagnostics | VS Code diagnostics for changed Python, HTML, CSS, JavaScript and TypeScript files | No errors found |

Integration scenarios cover login and wallet-role checks, invalid password without session creation, transfer/audit storage, transaction/block/log-index mapping, receipt event linkage, log filters, customer-only logs/detail isolation, logout/session expiry, and hash match/mismatch after SQLite tampering.

### Verification run: 2026-12-05

`backend/.venv/Scripts/python.exe -m pytest tests -q --tb=short`: **73 passed**.
63 isolated tests use mock Firestore/RPC; 10 integration tests deploy the actual
`AccessAndAudit` contract to a disposable Ganache node and use temporary SQLite.
No production Firestore reads/writes or Sepolia transactions were made.

Covered: balance-only and balance+audited-balance tampering; rehashed audit vs
immutable contract evidence; pending checkpoint rejection; concurrent checkpoint
changes between RPC verification and commit; retained chain proof when tx metadata
is removed; admin baseline authorization, including revoked on-chain role;
outbox hash/signature validation; RPC failure; session isolation and replay;
normal transfer/audit verification. JavaScript syntax checks and `git diff --check`
passed. Hosted browser flows have not been rerun after these changes.

Blocked-transfer coverage includes all reason categories, off-chain persistence,
absence of credentials in audit payloads, checkpoint links, original HTTP error
preservation, exposed event-ID response headers, result filtering, and failure
to persist an audit without allowing the transfer. A BLOCKED log's valid hash
does not imply the underlying transfer succeeded.

Live demonstration and recovery instructions: [attack-demos.md](attack-demos.md),
section "Demo checkpoint đối chiếu blockchain trên bản đã host".
