# Smart Contract và Ethereum Sepolia

Module này chứa Solidity contract, Hardhat configuration, scripts và unit tests. Contract đang được ứng dụng cấu hình sử dụng đã triển khai trên **Ethereum Sepolia**; không cần chạy Hardhat node hoặc Ganache để dùng bản web deployed.

## Contract đang cấu hình

| Thông tin | Giá trị |
| --- | --- |
| Mạng | Ethereum Sepolia |
| Chain ID | `11155111` (`0xaa36a7`) |
| RPC frontend (backend đặt riêng qua `BLOCKCHAIN_RPC_URL`) | `https://ethereum-sepolia-rpc.publicnode.com` |
| Contract | [`0xFf01dc0882f66fdb510b78f713460daE88Dd4b07`](https://sepolia.etherscan.io/address/0xFf01dc0882f66fdb510b78f713460daE88Dd4b07) |
| Solidity compiler | `0.8.34` |

Địa chỉ RPC là cấu hình public hiện tại, có thể thay bằng endpoint Sepolia khác. Contract address cần thống nhất giữa backend service environment và thông tin contract được công bố ở tài liệu.

## Vai trò

| Giá trị enum | Role | Quyền chính |
| ---: | --- | --- |
| 0 | `NONE` | Không có quyền |
| 1 | `ADMIN` | Cấp/thu hồi role; đọc, xác minh và ghi audit |
| 2 | `STAFF` | Đọc, xác minh và ghi audit |
| 3 | `AUDITOR` | Đọc và xác minh audit |
| 4 | `CUSTOMER` | Xác minh audit và đọc audit gắn với user ID hash của mình |

## Dữ liệu on-chain và kiểm soát truy cập

`AccessAndAudit.sol` lưu `eventId`, SHA-256 user ID hash, action, resource, timestamp, result, data hash và transaction actor. Contract không lưu password, tên, số dư hoặc nội dung chi tiết giao dịch.

- `grantRole` và `revokeRole` chỉ dành cho ADMIN.
- `recordAudit` chỉ cho ADMIN/STAFF; event ID trùng và zero data hash bị từ chối.
- `getAudit` cho ADMIN/STAFF/AUDITOR; `getMyAudit` giới hạn CUSTOMER theo user ID hash.
- `verifyAudit` so sánh data hash với bằng chứng được contract lưu.
- Mỗi lần ghi audit phát sự kiện `AuditRecorded` để receipt có thể được đối soát theo event ID.

Backend dùng một signer để gửi transaction; vì vậy địa chỉ `actor` trên chain là backend signer, không phải MetaMask user đang đăng nhập. MetaMask wallet của user được backend kiểm tra role và đối chiếu với wallet gắn trong profile.

## Chạy contract tests

Hardhat tests sử dụng mạng mô phỏng do Hardhat quản lý; chúng không gửi transaction đến Sepolia:

```powershell
cd BlockChain-Access-Audit\blockchain
npm ci
npm test
```

Compile riêng:

```powershell
npx hardhat compile
```

Backend integration tests tạo một Ganache local ephemeral và deploy contract test riêng. Ganache đó không phải contract deployment đang dùng trên Sepolia.

## Deploy lại contract (chỉ khi có chủ đích)

Không deploy lại chỉ để chạy ứng dụng. Redeploy tạo địa chỉ contract mới; khi đó cần cập nhật đồng bộ `BLOCKCHAIN_CONTRACT_ADDRESS` trong backend service, frontend/docs nếu cần, và cấp lại các role trên deployment mới.

`hardhat.config.ts` có network Sepolia, còn `scripts/deploy.ts` là script deploy. Hardhat đọc `SEPOLIA_RPC_URL` và `SEPOLIA_PRIVATE_KEY`. Dùng ví thử nghiệm có SepoliaETH. Ví triển khai nhận role ADMIN. Tuyệt đối không đưa private key vào source control; dùng cơ chế quản lý secret phù hợp cho Hardhat và deployer.

Script `scripts/grant-customer-role.ts` đọc `CUSTOMER_WALLET_ADDRESS`, `CUSTOMER_USER_ID` và `BLOCKCHAIN_CONTRACT_ADDRESS`. Kiểm tra cấu hình target trước khi gửi transaction; với ứng dụng hiện tại, customer tạo từ Admin workspace được backend signer cấp role tự động khi bật blockchain.

## Tham chiếu

- Contract source: [`contracts/AccessAndAudit.sol`](contracts/AccessAndAudit.sol)
- Hardhat configuration: [`hardhat.config.ts`](hardhat.config.ts)
- Unit tests: [`test/AccessAndAudit.test.ts`](test/AccessAndAudit.test.ts)
- Hướng dẫn hệ thống và biến môi trường backend: [`../README.md`](../README.md) và [`../backend/README.md`](../backend/README.md)
