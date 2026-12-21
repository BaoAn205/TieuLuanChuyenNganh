# TieuLuanChuyenNganh

Mã nguồn tiểu luận **Ứng dụng Blockchain trong kiểm soát truy cập và truy vết dữ liệu** nằm trong [`BlockChain-Access-Audit/`](BlockChain-Access-Audit/README.md).

Đây là prototype web banking: Firebase Cloud Firestore lưu dữ liệu ứng dụng; FastAPI cung cấp API; Ethereum Sepolia lưu bằng chứng audit từ smart contract; Firebase Hosting phân phối giao diện web. Ứng dụng không kết nối ngân hàng hoặc xử lý tiền thật.

## Bắt đầu

- [README hệ thống, kiến trúc, cấu hình triển khai và cách chạy](BlockChain-Access-Audit/README.md)
- [Hướng dẫn backend, Firestore và cấu hình service](BlockChain-Access-Audit/backend/README.md)
- [Smart contract, Sepolia và kiểm thử Hardhat](BlockChain-Access-Audit/blockchain/README.md)
- [Tài liệu kiến trúc](BlockChain-Access-Audit/docs/architecture.md)
- [API reference](BlockChain-Access-Audit/docs/api.md)
- [Kịch bản kiểm thử và khôi phục](BlockChain-Access-Audit/docs/attack-demos.md)
- [Bằng chứng kiểm thử](BlockChain-Access-Audit/docs/test-evidence.md)

## Công nghệ chính

| Thành phần | Công nghệ |
| --- | --- |
| Giao diện | HTML, CSS, JavaScript |
| API | FastAPI, Python, Web3.py |
| Lưu trữ ứng dụng | Firebase Cloud Firestore |
| Blockchain khi chạy hệ thống | Ethereum Sepolia |
| Hợp đồng và kiểm thử | Solidity, Hardhat, Ethers.js |
| Wallet | MetaMask |

README trong thư mục dự án là hướng dẫn chính và mô tả các giới hạn hiện tại của prototype.
