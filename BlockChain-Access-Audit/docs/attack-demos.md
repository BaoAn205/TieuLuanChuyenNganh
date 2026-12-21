# Attack demo scenarios

## Demo checkpoint đối chiếu blockchain trên bản đã host

Chỉ dùng tài khoản và dữ liệu demo của bạn. Bộ test tự động local không truy cập
Firestore/Sepolia. Các bước live dưới đây chỉ thao tác một checkpoint/giao dịch,
không chạy vòng lặp và không refresh liên tục.

### Chuẩn bị sau deploy

1. Kiểm tra nhánh triển khai trong Render và chờ đúng commit ở trạng thái Live; deploy Firebase Hosting và tải lại
   bằng Ctrl+Shift+R. Dùng một backend process cho signer, `BLOCKCHAIN_ENABLED=true`.
   Kiểm tra index theo [hướng dẫn backend](../backend/README.md).
2. Đối soát số dư của hai tài khoản demo trước khi thử. Giao dịch cũ tạo từ số dư
   sai không tự được sửa. Đừng khôi phục riêng số dư tài khoản gửi nếu đã phát
   sinh giao dịch tiếp theo: cần đối soát cả tài khoản nhận và các giao dịch.
3. Nếu thiếu checkpoint tin cậy, đăng nhập Admin và dùng **Approve a balance
   baseline**: nhập account ID, số dư đã đối soát, lý do và xác nhận. Thao tác này
   tạo bằng chứng Admin phê duyệt mốc mới; không sửa lịch sử hay số dư.
4. Chờ baseline neo xong. Trong Audit, mở **Verify current balance**, nhập account ID và bấm **Verify**: cần `ONCHAIN_MATCH`. Khi pending, chờ worker đến lượt rồi kiểm tra
   lại một lần; không tạo thêm transfer để vượt pending.

### A. Luồng hợp lệ

Chuyển một khoản nhỏ qua giao diện. Event `TRANSFER` mới ban đầu là `PENDING`.
Trước khi worker neo, chuyển tiếp cùng tài khoản bị chặn `409 CHECKPOINT_PENDING`.
Sau xác nhận, Verify event và Verify current balance phải là `ONCHAIN_MATCH`.
Ghi lại event ID và các snapshot `after` của hai tài khoản.

### B. Sửa số dư, không bấm Verify rồi chuyển ngay

Trên bản sao Firestore dành riêng cho demo, ghi lại số dư gốc và thay đổi riêng `balance` của tài khoản gửi. Thử chuyển một lần. Kỳ vọng HTTP 409, không phát sinh giao dịch. Dùng test `test_both_balance_fields_changed_without_verify_are_blocked` để kiểm tra riêng trường hợp cả hai trường số dư cùng sai.

Sau khi bị chặn, ghi lại mã `Audit #...` trong thông báo lỗi. Trên Audit chọn
`Action=TRANSFER`, `Result=BLOCKED` và Apply filters. Mở **Details** để xem IP, mã nguyên nhân, nhóm lỗi, thời điểm, checkpoint ID và `transactionCreated=false`.
`INTEGRITY` là dấu hiệu cần điều tra; `WAITING` chỉ chờ neo, `INFRASTRUCTURE` là
lỗi RPC. Không cần gửi các log này lên Sepolia. Verify log chặn chỉ kiểm tra
log còn nguyên vẹn, không xác nhận giao dịch thành công. Mỗi lần bấm thử tạo
một log nên không chạy vòng lặp để giữ quota Firestore.

Sau khi phát hiện số dư lệch với snapshot đã neo, tài khoản liên quan bị hạn chế
chuyển tiền. Nếu số dư đã được khôi phục, Verify current balance có thể báo
`ONCHAIN_MATCH` trong khi chuyển tiền vẫn trả `ACCOUNT_REVIEW_REQUIRED`.

Mở **Details** của log BLOCKED có `restrictedAccount` ứng với `transfer_review_event_id` hiện tại và bấm **Review transfer restriction**.
Auditor có thể xem số dư hiện tại và số dư đã xác minh. Admin nhập lý do (10–500 ký tự) rồi
bấm **Restore balance and allow transfers**. Backend xác minh lại checkpoint,
khôi phục số dư theo snapshot và gỡ hạn chế. Ghi lại audit phê duyệt để đối chiếu
với log BLOCKED. Checkpoint đang dùng được giữ nguyên nên có thể thử chuyển ngay.

### C. Sửa audit và tự tính lại hash Firestore

Chọn event demo đã neo (không dùng pending), ghi lại resource gốc trong Details.
Từ thư mục backend, với credential Admin SDK của dự án đã cấu hình:

```powershell
$demoEventId = [int](Read-Host "Event ID demo da neo")
$originalResource = Read-Host "Resource goc trong Details"
.\.venv-firestore\Scripts\python.exe .\tamper_data.py --event-id $demoEventId --resource ATTACK-DEMO --rehash --confirm
```

Verify đúng event: local hash có thể MATCH nhưng `onChainVerified=false` và
`integrityStatus=MISMATCH`. Nếu là checkpoint hiện tại, transfer cũng bị chặn:
hash người sửa tự tính không thay đổi được hash trong contract.

Khôi phục (chỉ khi các trường khác của event vẫn giữ nguyên):

```powershell
.\.venv-firestore\Scripts\python.exe .\tamper_data.py --event-id $demoEventId --resource $originalResource --rehash --confirm
```

Verify lại cần `ONCHAIN_MATCH`. Script mỗi lần chỉ đọc/ghi một audit document;
không thay đổi transaction hoặc account balance.

### D. Sửa event khi còn pending

Đổi resource của một event pending và tính lại hash như kịch bản C. Worker kiểm
tra chữ ký outbox, phải đánh dấu `failed`, không neo bản bị sửa. Event không có
bằng chứng on-chain không được trình bày là `ONCHAIN_MATCH`.

### E. Phân quyền và RPC

Customer thử endpoint phê duyệt baseline hoặc kiểm tra tài khoản người khác phải
nhận `403`. RPC mất kết nối thì Verify/transfer trả `503`, không tự kết luận
MATCH/MISMATCH từ lỗi mạng. Không tắt RPC production để thử; bộ test local mô
phỏng trường hợp này.

Giới hạn demo: không chứng minh số dư đầu vào Admin phê duyệt là đúng nghiệp vụ,
không chống signer/Admin bị chiếm quyền, và chưa chống rollback toàn bộ account
head về một checkpoint lịch sử hợp lệ. Để chống rollback đó cần account head
độc lập trên chain. Các event cũ vẫn có thể hợp lệ dù số dư đã thay đổi do giao
dịch hợp lệ mới; kiểm tra số dư hiện tại bằng endpoint/nút riêng.


## Đăng nhập và truy vết

Dùng tài khoản thử nghiệm. Kiểm tra hai tình huống độc lập trong Audit Dashboard bằng bộ lọc **Action = LOGIN** và **Result = FAILURE**. Mở **Details** để xem địa chỉ IP, thời gian và `details.reason`. Nếu trang trống, tải thêm trang cũ vì bộ lọc áp dụng sau phân trang.

| Tình huống tại API | HTTP | Lý do |
| --- | --- | --- |
| Sai mật khẩu hoặc user ID không có trong hệ thống | 401 | `INVALID_CREDENTIALS` |
| Đúng mật khẩu nhưng địa chỉ ví không khớp hồ sơ | 403 | `WALLET_MISMATCH` |

Cả hai trường hợp đều không cấp session. Log từ chối được giữ off-chain. Nếu trình duyệt dừng trước khi gửi POST /api/login, backend không nhận được yêu cầu để ghi log. Nhiều lần thất bại là tín hiệu cần kiểm tra, chưa xác định được danh tính người thực hiện.

## Kiểm thử cục bộ

Sau khi [cài phụ thuộc](../backend/README.md), chạy từ thư mục `backend`:

```powershell
.\.venv-firestore\Scripts\python.exe -m pytest -q tests/test_integration.py tests/test_chain_checkpoints.py tests/test_blocked_transfer_audit.py
```

- `test_integration.py` kiểm tra session, phân quyền, truy cập chéo, phát lại giao dịch và đối chiếu với Ganache.
- `test_chain_checkpoints.py` kiểm tra snapshot, lỗi RPC và quy trình duyệt sau khi tài khoản bị hạn chế.
- `test_blocked_transfer_audit.py` kiểm tra log chặn chuyển tiền và trường hợp ghi log thất bại.

Không dùng thông tin đăng nhập mẫu của test cho bản triển khai. Xem [kết quả kiểm thử](test-evidence.md).
