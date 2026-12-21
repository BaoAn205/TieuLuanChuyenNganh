# Backend, Firestore và triển khai

## Hàng đợi audit lên blockchain

Yêu cầu chuyển tiền bị từ chối sau xác thực session tạo audit `TRANSFER/BLOCKED`
off-chain, gồm reason code, category, IP, thời điểm, số tiền yêu cầu và checkpoint
liên quan. Pending là WAITING; RPC lỗi là INFRASTRUCTURE; dữ liệu checkpoint
không khớp là INTEGRITY. Đây là tín hiệu kiểm tra, không tự kết luận đã bị tấn công.
Mỗi request bị chặn tạo một log, không gửi giao dịch Sepolia. Log chỉ thêm một
counter allocation và một audit write, không đọc lại user/checkpoint để ghi log.
Request chưa xác thực không tạo transfer audit. Nếu ghi audit lỗi, transfer vẫn
bị chặn và response có `X-Audit-Recorded:false`; không giả vờ đã lưu log thành công.
Giao diện hiển thị mã event từ `X-Audit-Event-Id` và có filter `Result=BLOCKED`.
Filter vẫn áp dụng theo từng trang audit; dùng Load older audit events khi cần.

Trong chế độ Firestore có bật blockchain, API lưu các event cần neo với `blockchain_status=pending` trước khi
trả response. Worker kiểm tra event đến hạn sau 10 giây khi rảnh. Trong tối đa
25 event đến hạn, worker ưu tiên checkpoint chuyển khoản và baseline, theo ID
tăng dần trong từng nhóm, rồi xử lý tối đa 5 event mỗi lô. Lô đầy xử lý thành
công được nối tiếp ngay;
khi RPC lỗi, thời gian retry tăng dần đến tối đa 600 giây. Cần deploy
`firestore.indexes.json` để tạo index `blockchain_status + anchor_due_at`.
Worker chỉ đọc các event pending đến hạn, không quét toàn bộ collection.

Chạy một process/replica backend cho mỗi signer. Nếu hosting ngủ, worker tiếp
tục sau khi backend thức dậy. Tx hash được lưu ngay sau broadcast để tiếp tục
chờ receipt sau restart. Event off-chain cũ không tự được thêm vào hàng đợi.

`LOCAL_ONLY` chỉ xác nhận kiểm tra dữ liệu local; chưa có xác minh on-chain.
Sau khi worker ghi nhận receipt, refresh danh sách rồi Verify lại để kiểm tra
blockchain. Login vẫn kiểm tra role bằng RPC; thay đổi này chỉ bỏ việc chờ gửi
audit transaction trong request. Firestore vẫn cần hoạt động.

Chuyển tiền vẫn bắt buộc kiểm tra số dư/checkpoint. Giao dịch và audit pending
được commit trong cùng Firestore transaction trước khi worker neo blockchain.

Trước khi chuyển tiếp, backend kiểm tra snapshot `after` của cả hai tài khoản,
tính lại hash và gọi contract `auditExists`/`verifyAudit`. Khi bật blockchain,
checkpoint chưa neo trả `409 CHECKPOINT_PENDING`; dữ liệu không khớp trả `409`;
RPC không truy cập được trả `503`, không kết luận MATCH hay cho chuyển tiếp.
Trong Firestore transaction, backend đọc lại đúng checkpoint/hash đã kiểm tra
để chặn thay đổi dữ liệu giữa bước RPC và bước commit. Snapshot mới chứa
`previousEventId` và `previousDataHash` để truy vết liên kết.

Tài khoản mới có event `ADMIN_ACCESS / BALANCE_BASELINE` do Admin phê duyệt,
được lưu cùng user/account và chờ neo. Tài khoản cũ thiếu checkpoint hợp lệ phải
được đối soát; Admin dùng form **Approve a balance baseline** để nhập số dư đã
xác nhận và lý do. API không tự sửa số dư, không tự tin số dư Firestore. Đây là
một quyết định của Admin được ghi audit, không chứng minh lịch sử cũ đúng.

Khi tài khoản có `transfer_review_event_id`, duyệt baseline không xóa hạn chế. Xem [quy trình xử lý sự cố](../docs/attack-demos.md) để khôi phục từ checkpoint đã xác minh.

Worker kiểm tra chữ ký HMAC của outbox trước khi neo, nên sửa event và tính lại
hash khi đang pending không đủ để hợp thức hóa dữ liệu. Có thể đặt
`AUDIT_SIGNING_SECRET`; mặc định dùng secret signer backend (không gửi cho client).
Giữ secret ổn định. Pending event từ phiên bản chưa có chữ ký bị đánh dấu failed,
cần Admin xem xét; không tự ký lại dữ liệu cũ. Event đã neo vẫn xác minh được.

Không cần deploy lại contract; dùng các hàm đọc của `AccessAndAudit` hiện có.
Mỗi lần chuyển đọc tối đa hai checkpoint event ở preflight và đọc lại chúng
trong transaction, không quét collection. Account integrity chỉ kiểm tra khi bấm
nút, không polling và không tạo audit giao dịch mới.

Phạm vi tin cậy: blockchain chứng minh event khớp bản đã neo; Admin và backend
signer là bên phê duyệt dữ liệu đầu vào. Cơ chế chưa duy trì account head mới
nhất trong contract, nên không tuyên bố chống rollback toàn bộ trạng thái về
một checkpoint lịch sử còn hợp lệ. Không dùng demo này để khẳng định chống
signer/Admin bị chiếm quyền hoặc thực hiện thanh toán ngân hàng thật.

Backend hiện dùng FastAPI và Firebase Admin SDK. Khi chạy theo cấu hình mặc định, dữ liệu ứng dụng được lưu trong **Firebase Cloud Firestore**; không cần PostgreSQL hoặc SQLite cho môi trường triển khai thông thường.

Dockerfile chạy `uvicorn app.main:app`. `app.main` là entrypoint cần dùng để chạy/deploy backend hiện tại. SQLite code được giữ lại để integration tests dùng database tạm; không bật `DATABASE_BACKEND=sqlite` cho hệ thống Firestore đang triển khai.

## Firestore và quyền truy cập

Các collection chính:

| Collection | Dữ liệu |
| --- | --- |
| `users` | Hồ sơ, role, địa chỉ ví và password hash của app session hiện tại |
| `sessions` | Bearer session do backend cấp; hết hạn sau 8 giờ |
| `accounts` | Tài khoản và số dư mô phỏng |
| `transactions` | Giao dịch chuyển tiền mô phỏng |
| `audit_events` | Audit Event, SHA-256, trạng thái và thông tin giao dịch blockchain |
| `system/counters` | Bộ đếm ID cho audit event và transaction |
| `transfer_requests` | Khóa idempotency và kết quả request chuyển tiền |

Firestore security rules trong `firestore.rules` từ chối truy cập client trực tiếp. API backend sử dụng Firebase Admin SDK; vì vậy service-account credential phải được bảo vệ như secret.

### Đăng nhập đang dùng

Entry point `app.main` xác thực user ID/mật khẩu trên API, lưu mật khẩu dạng PBKDF2-SHA256 hash trong profile Firestore và cấp bearer session token. Sai thông tin đăng nhập trả 401 (`INVALID_CREDENTIALS`). Đúng mật khẩu nhưng sai địa chỉ ví trả 403 (`WALLET_MISMATCH`). Cả hai ghi `LOGIN/FAILURE` off-chain. Khi blockchain được bật, API còn đối chiếu ví được gán với role trên contract.

Repository có `firebase_main.py` và các Firebase Auth helper, nhưng Dockerfile hiện không khởi chạy `firebase_main:app`; frontend đang gọi `/api/login` với user ID, password và wallet. Không cấu hình hoặc mô tả Firebase Auth là luồng đăng nhập đang chạy nếu chưa chuyển entrypoint và frontend sang luồng đó.

## Cấu hình local

Yêu cầu Python 3.13+ và Firebase project có bật Cloud Firestore. Dùng Firebase service-account JSON hoặc Application Default Credentials phù hợp. Không commit credential JSON.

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

`GOOGLE_CLOUD_PROJECT` cũng có thể được đặt bằng `FIREBASE_PROJECT_ID`. `GOOGLE_APPLICATION_CREDENTIALS` phải là đường dẫn file mà process backend có thể đọc được.

Local health check: `http://127.0.0.1:8000/health`; FastAPI OpenAPI UI: `http://127.0.0.1:8000/docs`.

## Biến môi trường khi deploy

Đặt chúng trong trang quản lý secrets/environment của backend, không trong frontend:

| Biến | Giá trị / mục đích |
| --- | --- |
| `BLOCKCHAIN_ENABLED` | `true` |
| `BLOCKCHAIN_RPC_URL` | Sepolia RPC, ví dụ `https://ethereum-sepolia-rpc.publicnode.com` |
| `BLOCKCHAIN_CONTRACT_ADDRESS` | Contract Sepolia `0xFf01dc0882f66fdb510b78f713460daE88Dd4b07` |
| `BLOCKCHAIN_PRIVATE_KEY` | Private key backend signer; giữ bí mật |
| `GOOGLE_APPLICATION_CREDENTIALS` | Path tới service-account JSON được mount bằng secret file |
| `GOOGLE_CLOUD_PROJECT` | `tieuluanchuyennganh-551bf` |
| `CORS_ORIGINS` | Các origin được phép gọi API, phân cách bằng dấu phẩy |
| `FORWARDED_ALLOW_IPS` | Danh sách proxy IP Uvicorn tin cậy; đặt `*` trên Render nếu backend chỉ nhận request qua Render proxy |
| `PORT` | Port do hosting platform cấp; Dockerfile đọc biến này |

Nếu dùng secret file trên Render, cấu hình `GOOGLE_APPLICATION_CREDENTIALS` thành path mount của file. Không dán nội dung service-account JSON vào Git, README, ticket hay frontend. Không dùng private key có tài sản thật làm backend signer.

Trên Render, thêm `FORWARDED_ALLOW_IPS=*` trong Environment rồi redeploy để Uvicorn tin header `X-Forwarded-For` do Render proxy chuyển tiếp. Chỉ dùng `*` khi mọi request đều đi qua proxy của hosting; không tự đọc forwarded header chưa được proxy tin cậy xác nhận.

### Đồng bộ URL API và CORS

Frontend lấy API URL từ `frontend/js/config.js`. Giá trị hiện tại là:

```text
https://tieuluanchuyennganh-yyri.onrender.com
```

Đặt `CORS_ORIGINS` chứa ít nhất các domain Firebase Hosting:

```text
https://tieuluanchuyennganh-551bf.web.app,https://tieuluanchuyennganh-551bf.firebaseapp.com
```

Khi phát triển bằng Live Server, thêm `http://127.0.0.1:5500` và `http://localhost:5500`. CORS origin phải khớp chính xác scheme/host/port của frontend.

## Khởi tạo tài khoản ADMIN

Backend không tự tạo tài khoản ADMIN. Tạo `users/{user_id}` trong Firestore với các trường tương ứng:

```json
{
  "user_id": "admin-001",
  "full_name": "System Administrator",
  "role": "ADMIN",
  "password": "<PBKDF2-SHA256 hash>",
  "wallet_address": "0x..."
}
```

Tạo password hash bằng hàm `hash_password` của API, ví dụ từ thư mục `backend`:

```powershell
.\.venv-firestore\Scripts\python.exe -c "from getpass import getpass; from app.main import hash_password; print(hash_password(getpass()))"
```

Nhập mật khẩu mạnh khi được hỏi và không chia sẻ kết quả hash/password. Địa chỉ ví phải có role ADMIN trên contract. Sau khi đăng nhập, ADMIN có thể tạo customer/account từ giao diện; API hash mật khẩu và cấp role CUSTOMER khi blockchain được bật.

`provision_firebase_user.py` là helper cho luồng Firebase Auth khác, không tạo trường password mà `app.main` hiện yêu cầu. Không dùng script đó để bootstrap tài khoản cho entrypoint hiện tại.

## Kiểm thử backend

Integration test dùng SQLite database tạm và Ganache local để kiểm tra API–contract. Tests không truy cập Firestore project và không ghi lên Sepolia.

```powershell
cd BlockChain-Access-Audit\blockchain
npm ci

cd ..\backend
.\.venv-firestore\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv-firestore\Scripts\python.exe -m pytest -q tests
```

## Demo phát hiện can thiệp

Lệnh sau cố ý thay đổi `resource` của event trong Firestore mà không thay đổi `data_hash`. Chỉ dùng với dữ liệu demo:

```powershell
cd BlockChain-Access-Audit\backend
.\.venv-firestore\Scripts\python.exe .\tamper_data.py --event-id EVENT_ID --confirm
```

Sau đó xác minh event trong Audit Dashboard để kiểm tra kết quả mismatch. Lệnh này sửa dữ liệu từ Firestore; không chạy trên event cần giữ nguyên.
