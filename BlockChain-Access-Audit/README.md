# Blockchain Access Audit

Prototype web banking mô phỏng để kiểm soát truy cập, truy vết Audit Event và kiểm tra toàn vẹn dữ liệu. **Firestore là nơi lưu dữ liệu ứng dụng khi chạy thật; smart contract hiện được triển khai trên Ethereum Sepolia.**

Không kết nối ngân hàng/thanh toán thật, không xử lý tiền thật. Ganache và SQLite chỉ được dùng bởi bộ integration test; không cần chạy chúng để sử dụng bản web đã triển khai.

## Trạng thái triển khai

| Thành phần | Môi trường hiện tại |
| --- | --- |
| Frontend | [Firebase Hosting](https://tieuluanchuyennganh-551bf.web.app) |
| API URL frontend đang cấu hình | `https://tieuluanchuyennganh-yyri.onrender.com` trong `frontend/js/config.js` |
| Database | Firebase Cloud Firestore, project `tieuluanchuyennganh-551bf` |
| Blockchain | Ethereum Sepolia, chain ID `11155111` (`0xaa36a7`) |
| RPC endpoint cấu hình | `https://ethereum-sepolia-rpc.publicnode.com` |
| Smart contract | [`0xFf01dc0882f66fdb510b78f713460daE88Dd4b07`](https://sepolia.etherscan.io/address/0xFf01dc0882f66fdb510b78f713460daE88Dd4b07) |

Ảnh cấu hình được cung cấp cho thấy một service Railway có các biến môi trường backend, trong khi frontend hiện vẫn gọi URL Render ở trên. Nếu backend đang chạy trên Railway, cập nhật `API_BASE_URL` trong `frontend/js/config.js` thành domain public của service Railway rồi deploy lại Firebase Hosting; không suy ra domain Railway từ trang biến môi trường.

## Chức năng chính

- Đăng nhập theo role `ADMIN`, `STAFF`, `AUDITOR`, `CUSTOMER`, gắn với địa chỉ ví.
- Mô phỏng xem tài khoản, giao dịch và chuyển tiền nội bộ.
- Lưu dữ liệu users, sessions, accounts, transactions và audit events trong Firestore.
- Tính SHA-256 cho Audit Event; kiểm tra hash lưu trong Firestore với hash tính lại và bằng chứng trên contract.
- Neo các hoạt động quan trọng như `TRANSFER`, `CHANGE_PROFILE`, `ADMIN_ACCESS` lên Sepolia.
- Lưu transaction hash, block number và log index để truy vết; dashboard có bộ lọc và nút xác minh.
- Chuyển tiền Firestore được thực hiện trong transaction và hỗ trợ `Idempotency-Key`; đây chỉ là giao dịch mô phỏng.

## Luồng kiến trúc

```text
Browser + MetaMask
  -> Firebase Hosting (HTML/CSS/JavaScript)
  -> FastAPI API
  -> Firestore (users, sessions, accounts, transactions, audit_events)
  -> SHA-256 của canonical Audit Event
  -> Backend signer gửi recordAudit qua Web3.py
  -> Ethereum Sepolia / AccessAndAudit contract
  -> Dashboard đối chiếu hash Firestore với hash trên chain
```

Firestore client rules chặn truy cập trực tiếp từ trình duyệt; backend dùng Firebase Admin SDK để truy cập dữ liệu. Giao diện đăng nhập hiện gửi user ID, mật khẩu và địa chỉ ví tới API; API xác thực session của ứng dụng và kiểm tra role của ví trên contract khi bật blockchain.

## Chạy backend local

Yêu cầu Python 3.13+ và Node.js/npm (Node/npm cần cho integration tests). Cần có Firebase service-account JSON hoặc Application Default Credentials truy cập được Firestore. Giữ credential bên ngoài repository.

```powershell
cd BlockChain-Access-Audit\backend
py -3.13 -m venv .venv-firestore
.\.venv-firestore\Scripts\python.exe -m pip install -r requirements.txt

$env:GOOGLE_APPLICATION_CREDENTIALS = "C:\path\to\firebase-service-account.json"
$env:GOOGLE_CLOUD_PROJECT = "tieuluanchuyennganh-551bf"
$env:BLOCKCHAIN_ENABLED = "true"
$env:BLOCKCHAIN_RPC_URL = "https://ethereum-sepolia-rpc.publicnode.com"
$env:BLOCKCHAIN_CONTRACT_ADDRESS = "0xFf01dc0882f66fdb510b78f713460daE88Dd4b07"
$env:BLOCKCHAIN_PRIVATE_KEY = "<backend signer private key>"

.\.venv-firestore\Scripts\python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Backend dùng Firestore mặc định. Đặt các biến trong cùng terminal với Uvicorn. Private key là secret của backend signer: không commit, không đưa vào frontend, không dùng ví có tài sản thật. RPC public có thể bị giới hạn; có thể thay bằng endpoint Sepolia của nhà cung cấp RPC mà bạn quản lý.

Health check local: `http://127.0.0.1:8000/health`; API docs: `http://127.0.0.1:8000/docs`.

### Chạy frontend local

Mở một terminal khác, chạy static server trong thư mục `frontend`:

```powershell
cd BlockChain-Access-Audit\frontend
py -m http.server 5500
```

Mặc định `frontend/js/config.js` dùng URL API đã cấu hình cho bản hosted. Để thử với API local, đổi `API_BASE_URL` tạm thời thành `http://127.0.0.1:8000`, mở `http://127.0.0.1:5500` và khôi phục cấu hình production trước khi deploy Hosting. MetaMask được chuyển sang Sepolia; chain ID `11155111`.

## Cấu hình và deploy Firebase Hosting

`firebase.json` cấu hình `frontend/` làm thư mục public. Hosting hiện có các domain:

- https://tieuluanchuyennganh-551bf.web.app
- https://tieuluanchuyennganh-551bf.firebaseapp.com

Sau khi cài Firebase CLI và đăng nhập bằng tài khoản có quyền trên project:

```powershell
cd BlockChain-Access-Audit
firebase deploy --only hosting --project tieuluanchuyennganh-551bf
```

Firebase Web config trong `frontend/js/firebase-config.js` là client configuration, không thay thế service-account credential. Không đặt private key blockchain hoặc JSON service account trong thư mục frontend.

## Backend hosting và biến môi trường

`backend/Dockerfile` khởi chạy `uvicorn app.main:app` và dùng port do nền tảng cung cấp. Các biến cấu hình backend:

| Biến | Mục đích |
| --- | --- |
| `GOOGLE_CLOUD_PROJECT` | Firebase/Google Cloud project ID |
| `GOOGLE_APPLICATION_CREDENTIALS` | Đường dẫn tới service-account JSON được mount an toàn trên backend |
| `BLOCKCHAIN_ENABLED` | `true` để bật kiểm tra role và neo audit lên chain |
| `BLOCKCHAIN_RPC_URL` | Sepolia JSON-RPC endpoint |
| `BLOCKCHAIN_CONTRACT_ADDRESS` | Địa chỉ `AccessAndAudit` trên Sepolia |
| `BLOCKCHAIN_PRIVATE_KEY` | Backend signer secret; không phải biến frontend |
| `CORS_ORIGINS` | Danh sách origin được phép, phân cách bằng dấu phẩy |
| `FORWARDED_ALLOW_IPS` | Proxy IPs được Uvicorn tin cậy; đặt `*` khi service chỉ nhận request qua Render proxy |
| `PORT` | Port do hosting platform cấp |

Trong deployment Railway, lưu khóa và service-account file dưới dạng secret/service secret file. Giá trị `GOOGLE_APPLICATION_CREDENTIALS` phải trỏ tới file JSON được mount; không đặt nội dung JSON nhạy cảm trong repository. Tên biến `FIREBASE_PROJECT_ID` cũng được Firestore helper hỗ trợ nếu không đặt `GOOGLE_CLOUD_PROJECT`.

Các transaction blockchain dùng chung một backend signer và được tuần tự hóa trong từng process. Không chạy nhiều deployment/replica độc lập cùng ký bằng một private key; nếu API trả `503` về pending nonce, kiểm tra giao dịch pending của signer trên Sepolia, chỉ retry sau khi giao dịch được xác nhận hoặc xử lý, và kiểm tra không còn backend khác dùng cùng signer.

Để Audit Event nhận IP máy truy cập trên Render, đặt `FORWARDED_ALLOW_IPS=*` trong Environment của backend rồi redeploy. Uvicorn sẽ dùng `X-Forwarded-For` do proxy tin cậy chuyển tiếp để cập nhật `request.client.host`. Chỉ bật giá trị này khi API chỉ nhận kết nối qua proxy của hosting; nếu chạy môi trường khác, giới hạn biến này ở các địa chỉ proxy tin cậy thay vì tin header do client gửi.

## Tài khoản và quyền truy cập

- Backend không tự tạo tài khoản ADMIN khi khởi động.
- Tạo Firestore document `users/{user_id}` với `user_id`, `full_name`, `role`, `password` (PBKDF2-SHA256 hash) và `wallet_address`. Ví ADMIN phải có role ADMIN trên contract.
- Có thể tạo hash mật khẩu bằng hàm `hash_password` trong `backend/app/main.py`; không lưu mật khẩu rõ trong Firestore.
- ADMIN có thể tạo customer và account từ Admin workspace. Khi blockchain được bật, API dùng backend signer để cấp role CUSTOMER trên contract.
- Backend hiện chạy `app.main:app` theo Dockerfile. File `firebase_main.py`/các Firebase Auth helper không phải entrypoint đang được Dockerfile sử dụng; luồng đăng nhập hoạt động hiện tại là API session của `app.main`.

## Kiểm thử

Contract unit tests chạy trên mạng mô phỏng nội bộ của Hardhat:

```powershell
cd BlockChain-Access-Audit\blockchain
npm ci
npm test
```

Integration tests chạy FastAPI trên SQLite tạm và khởi tạo Ganache riêng; chúng không sửa Firestore và không gửi giao dịch lên Sepolia:

```powershell
cd BlockChain-Access-Audit\backend
.\.venv-firestore\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv-firestore\Scripts\python.exe -m pytest tests -q
```

## Demo phát hiện can thiệp

Chỉ dùng với dữ liệu demo. Script cập nhật resource của một Audit Event trong Firestore mà không cập nhật hash:

```powershell
cd BlockChain-Access-Audit\backend
.\.venv-firestore\Scripts\python.exe .\tamper_data.py --event-id EVENT_ID --confirm
```

Xác minh lại event trong Audit Dashboard; hash không khớp sẽ được báo mismatch. Không chạy lệnh này trên dữ liệu cần giữ nguyên.

<<<<<<< HEAD
### 7. Demo xuyên suốt: phân quyền, truy vết IP và xác minh dữ liệu

Mở [Attack demo scenarios](docs/attack-demos.md), mục **Kịch bản demo xuyên suốt** để diễn tập:

1. Customer tạo/chọn một giao dịch demo; Auditor/Admin xem được audit log còn Customer chỉ xem được log của mình.
2. Gửi nhiều lần đăng nhập sai tới API. Mỗi lần trả `401`, không tạo session, nhưng ghi `LOGIN / FAILURE` cùng IP và user ID bị thử; không ghi mật khẩu và không đưa lần thử chưa xác thực lên blockchain.
3. SOC lọc `LOGIN` theo IP để rà các lần thử, rồi xem event giao dịch và Verify.
4. Thay đổi có chủ đích một trường trong event Firestore demo để thấy `MISMATCH`: dữ liệu hiện tại không còn khớp snapshot hash đã neo. Mismatch là tín hiệu cần điều tra, không tự xác định người sửa hay dữ liệu nào đúng.

Kịch bản đầy đủ giải thích mục đích của việc Verify và có các bước khôi phục dữ liệu demo.

### 8. Các demo attack an toàn

Xem [Attack demo scenarios](docs/attack-demos.md) để chạy các kịch bản kiểm tra truy cập trái phép, giả mạo giao dịch/replay và can thiệp dữ liệu audit. Chỉ chạy trên Ganache và tài khoản demo; hướng dẫn ghi rõ kết quả mong đợi và cách khôi phục dữ liệu.
=======
Các kịch bản tấn công được giới hạn trên API local trong [attack-demos.md](docs/attack-demos.md); không chạy các lệnh đó với dữ liệu hoặc dịch vụ production.
>>>>>>> ecbdb899737b5bdc54e294ccd624f3f64ac8043e

## Tài liệu

- [Kiến trúc hệ thống](docs/architecture.md)
- [API reference](docs/api.md)
- [Smart contract](docs/contract.md)
- [Test evidence](docs/test-evidence.md)
- [Backend và Firestore](backend/README.md)
- [Blockchain và Sepolia](blockchain/README.md)
