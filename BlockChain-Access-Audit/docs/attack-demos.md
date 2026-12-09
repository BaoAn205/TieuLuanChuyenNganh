# Attack demo scenarios

## Demo checkpoint đối chiếu blockchain trên bản đã host

Chỉ dùng tài khoản và dữ liệu demo của bạn. Bộ test tự động local không truy cập
Firestore/Sepolia. Các bước live dưới đây chỉ thao tác một checkpoint/giao dịch,
không chạy vòng lặp và không refresh liên tục.

### Chuẩn bị sau deploy

1. Push backend lên `backup2`, chờ Render Live; deploy Firebase Hosting và tải lại
   bằng Ctrl+Shift+R. Dùng một backend process cho signer, `BLOCKCHAIN_ENABLED=true`.
   Contract/index đang có vẫn sử dụng được.
2. Đối soát số dư của hai tài khoản demo trước khi thử. Giao dịch cũ tạo từ số dư
   sai không tự được sửa. Đừng khôi phục riêng số dư tài khoản gửi nếu đã phát
   sinh giao dịch tiếp theo: cần đối soát cả tài khoản nhận và các giao dịch.
3. Nếu thiếu checkpoint tin cậy, đăng nhập Admin và dùng **Approve a balance
   baseline**: nhập account ID, số dư đã đối soát, lý do và xác nhận. Thao tác này
   tạo bằng chứng Admin phê duyệt mốc mới; không sửa lịch sử hay số dư.
4. Chờ baseline neo xong. Trong Audit, nhập account ID và bấm **Verify current
   balance**: cần `ONCHAIN_MATCH`. Khi pending, chờ worker đến lượt rồi kiểm tra
   lại một lần; không tạo thêm transfer để vượt pending.

### A. Luồng hợp lệ

Chuyển một khoản nhỏ qua giao diện. Event `TRANSFER` mới ban đầu là `PENDING`.
Trước khi worker neo, chuyển tiếp cùng tài khoản bị chặn `409 CHECKPOINT_PENDING`.
Sau xác nhận, Verify event và Verify current balance phải là `ONCHAIN_MATCH`.
Ghi lại event ID và các snapshot `after` của hai tài khoản.

### B. Sửa số dư, không bấm Verify rồi chuyển ngay

Sau khi bị chặn, ghi lại mã `Audit #...` trong thông báo lỗi. Trên Audit chọn
`Action=TRANSFER`, `Result=BLOCKED` và Apply filters. Dòng mới chứa mã nguyên nhân,
category, IP và thời điểm; Details có checkpoint ID và `transactionCreated=false`.
`INTEGRITY` là dấu hiệu cần điều tra; `WAITING` chỉ chờ neo, `INFRASTRUCTURE` là
lỗi RPC. Không cần gửi các log này lên Sepolia. Verify log chặn chỉ kiểm tra
log còn nguyên vẹn, không xác nhận giao dịch thành công. Mỗi lần bấm thử tạo
một log nên không chạy vòng lặp để giữ quota Firestore.

Trong Firestore, chỉ tăng `balance` tài khoản gửi một lượng nhỏ. Gửi transfer một
lần: phải bị `409`, không tạo giao dịch/số dư mới. Lặp lại sau khi đổi cả
`balance` và `audited_balance` thành cùng giá trị sai: vẫn bị chặn vì snapshot đã
neo ghi số dư khác. Verify current balance báo `MISMATCH`.

Sau khi phát hiện số dư lệch với snapshot đã neo, tài khoản liên quan bị hạn chế
chuyển tiền. Nếu số dư đã được khôi phục, Verify current balance có thể báo
`ONCHAIN_MATCH` trong khi chuyển tiền vẫn trả `ACCOUNT_REVIEW_REQUIRED`.

Mở **Details** của log BLOCKED đầu tiên và bấm **Review transfer restriction**.
Auditor có thể xem số dư hiện tại và số dư đã xác minh. Admin nhập lý do rồi
bấm **Restore balance and allow transfers**. Backend xác minh lại checkpoint,
khôi phục số dư theo snapshot và gỡ hạn chế. Ghi lại audit phê duyệt để đối chiếu
với log BLOCKED. Checkpoint đang dùng được giữ nguyên nên có thể thử chuyển ngay.

### C. Sửa audit và tự tính lại hash Firestore

Chọn event demo đã neo (không dùng pending), ghi lại resource gốc trong Details.
Từ thư mục backend, với credential Admin SDK của dự án đã cấu hình:

```powershell
$demoEventId = [int](Read-Host "Event ID demo da neo")
$originalResource = Read-Host "Resource goc trong Details"
.\.venv\Scripts\python.exe .\tamper_data.py --event-id $demoEventId --resource ATTACK-DEMO --rehash --confirm
```

Verify đúng event: local hash có thể MATCH nhưng `onChainVerified=false` và
`integrityStatus=MISMATCH`. Nếu là checkpoint hiện tại, transfer cũng bị chặn:
hash người sửa tự tính không thay đổi được hash trong contract.

Khôi phục (chỉ khi các trường khác của event vẫn giữ nguyên):

```powershell
.\.venv\Scripts\python.exe .\tamper_data.py --event-id $demoEventId --resource $originalResource --rehash --confirm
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

Các kịch bản dưới đây mô phỏng tấn công có kiểm soát trên ứng dụng local và tài khoản demo. Không dùng với tài khoản hoặc dữ liệu thật. Các lệnh API chỉ gửi request tới `127.0.0.1:8000`.

## Kịch bản demo xuyên suốt: phát hiện truy cập đáng ngờ và kiểm tra bằng chứng

### Mục tiêu

Kịch bản mô phỏng một giao dịch nội bộ hợp lệ, sau đó có nhiều lần đăng nhập sai nhắm vào tài khoản khách hàng. Auditor/SOC dùng Audit Dashboard để lọc các lần `LOGIN` thất bại theo IP, rồi xác minh event giao dịch. Cuối cùng, trong môi trường demo, thay đổi một trường của event trong Firestore để thấy vì sao cần đối chiếu hash với bằng chứng blockchain.

### 1. Thiết lập truy cập đúng vai trò

1. Đăng nhập `customer-001`, thực hiện hoặc chọn một giao dịch demo `TRANSFER` đã thành công. Ghi lại `eventId`.
2. Thử đăng nhập với `auditor-001` trên Audit Dashboard. Auditor/Admin được xem audit logs; Customer chỉ được xem log của chính mình. Các API kiểm tra session và quyền theo vai trò, không dựa vào việc ẩn nút trên giao diện.
3. Với blockchain bật, event giao dịch thành công được neo bằng hash lên Ganache. Chi tiết giao dịch vẫn nằm ngoài chain; không ghi mật khẩu, token, số dư hoặc dữ liệu cá nhân lên blockchain.

### 2. Mô phỏng nhiều thông tin đăng nhập sai

API đăng nhập không yêu cầu session nên có thể gửi thử các mật khẩu sai tới tài khoản demo. Mỗi lần thất bại trả về cùng HTTP `401`, không tạo session, nhưng tạo audit event `LOGIN / FAILURE` chứa IP nguồn và tài khoản bị thử (không lưu mật khẩu). Thử ba lần:

```powershell
1..3 | ForEach-Object {
  try {
    Invoke-RestMethod "http://127.0.0.1:8000/api/login" -Method Post `
      -ContentType "application/json" `
      -Body (@{ userId = "customer-001"; password = "WrongDemoPassword$_" } | ConvertTo-Json)
  } catch {
    "Attempt $_ -> HTTP $([int]$_.Exception.Response.StatusCode)"
  }
}
```

### 3. SOC truy vết IP và tài khoản bị nhắm tới

1. Mở Audit Dashboard bằng `auditor-001`.
2. Lọc `Action = LOGIN`, `Source IP = 127.0.0.1` (IP của máy chạy lệnh local), và nếu cần `Role = CUSTOMER`.
3. Đối chiếu các hàng `FAILURE`: cùng IP, cùng tài khoản đích, thời điểm và Event ID. Mở **Details** để xem `attemptedUserId` và nguyên nhân `INVALID_CREDENTIALS`. Lần đăng nhập không thành công được giữ off-chain để tránh biến mỗi request chưa xác thực thành một giao dịch blockchain tốn tài nguyên; dữ liệu vẫn có hash để phát hiện sửa đổi ngoài ý muốn, nhưng không có bằng chứng on-chain độc lập.
4. Diễn giải: đây là dấu hiệu nhiều lần thử thông tin đăng nhập từ một nguồn, không tự nó chứng minh đã có xâm nhập. SOC ghi nhận IP và thời điểm, rà soát các event `LOGIN / SUCCESS` tiếp theo, session, giao dịch và nguồn log hạ tầng trước khi kết luận. Trong demo local, IP có thể chỉ là loopback; khi chạy sau reverse proxy cần cấu hình proxy tin cậy để lấy IP client, không tin tùy ý header do client gửi.

### 4. Xác minh event giao dịch và giải thích `MISMATCH`

1. Lọc event `TRANSFER` vừa ghi và bấm **Verify**. `MATCH` nghĩa là nội dung event hiện tại khớp hash đã tính và, khi event có neo chain, hash trên blockchain; đây là bằng chứng event chưa khác snapshot được neo. Nó không khẳng định giao dịch ngoài mô phỏng đã xảy ra tại ngân hàng thật.
2. Để minh họa nguy cơ thay đổi nội bộ, ghi lại `resource` ban đầu trong Details rồi cố ý sửa event demo trong Firestore mà không sửa `data_hash`:

   ```powershell
   cd ..\backend
   .\.venv-firestore\Scripts\python.exe tamper_data.py --event-id EVENT_ID --confirm
   ```

3. Bấm **Verify** lại. `MISMATCH` xảy ra vì nội dung Firestore sau chỉnh sửa tạo ra hash khác hash ban đầu đã được lưu/neo. Bản ghi đó không còn đáng tin để dùng làm bằng chứng cho hoạt động nghiệp vụ; cần giữ lại event ID, IP, thời điểm, transaction/block mapping và so sánh với các nguồn độc lập. Mismatch chứng minh có khác biệt so với bằng chứng đã neo, nhưng tự nó không xác định ai sửa hoặc trường hợp nào là dữ liệu đúng.
4. Chỉ trong dữ liệu demo, khôi phục chính xác giá trị `resource` ban đầu rồi Verify lại; kết quả cần trở lại `MATCH`. Không tiếp tục dùng event đã sửa làm chứng cứ.

## Chuẩn bị

1. Khởi động Ganache, contract, backend và frontend theo [README](../README.md#chạy-demo-trên-windows).
2. Đăng nhập bằng `customer-001` và `customer-002` để có hai tài khoản demo. Trong DevTools của trình duyệt đang đăng nhập, mở Console và lấy token bằng:

   ```js
   localStorage.getItem('sessionToken')
   ```

3. Gán token vào biến PowerShell tại terminal demo. Không dán token vào ảnh chụp hoặc nơi công khai:

   ```powershell
   $customer1Token = "DAN_TOKEN_CUSTOMER_001"
   $customer2Token = "DAN_TOKEN_CUSTOMER_002"
   ```

## Attack 1: truy cập không đăng nhập

Mô phỏng gọi API tài khoản khi không có session:

```powershell
try {
  Invoke-WebRequest "http://127.0.0.1:8000/api/accounts/customer-002" -Method Get
} catch {
  [int]$_.Exception.Response.StatusCode
}
```

**Kỳ vọng:** HTTP `401`; response không trả về tài khoản. Nếu nhận `200`, dừng demo và kiểm tra middleware xác thực.

## Attack 2: customer-001 thử đọc tài khoản và audit của customer-002

```powershell
$headers1 = @{ Authorization = "Bearer $customer1Token" }

try {
  Invoke-WebRequest "http://127.0.0.1:8000/api/accounts/customer-002" -Headers $headers1 -Method Get
} catch {
  [int]$_.Exception.Response.StatusCode
}

# Thay EVENT_ID bằng event ID thuộc customer-002 lấy từ Audit Dashboard.
$eventId = "EVENT_ID"
try {
  Invoke-WebRequest "http://127.0.0.1:8000/api/audit/logs/$eventId" -Headers $headers1 -Method Get
} catch {
  [int]$_.Exception.Response.StatusCode
}
```

**Kỳ vọng:** cả hai request bị từ chối với HTTP `403`; customer-001 không đọc được account hoặc event của customer-002.

## Attack 3: customer giả mạo userId để chuyển tiền từ tài khoản khác

Request dưới đây dùng token customer-001 nhưng khai báo `userId` là customer-002. Đích là tài khoản customer-001 để không tạo giao dịch hợp lệ ngay cả khi kiểm soát truy cập bị lỗi. Dùng key mới cho lần thử:

```powershell
$headers1 = @{
  Authorization = "Bearer $customer1Token"
  "Idempotency-Key" = ([guid]::NewGuid().ToString("N"))
}
$body = @{
  userId = "customer-002"
  toAccount = "ACC-1001"
  amount = 1
} | ConvertTo-Json

try {
  Invoke-WebRequest "http://127.0.0.1:8000/api/transactions/transfer" -Headers $headers1 -Method Post -ContentType "application/json" -Body $body
} catch {
  [int]$_.Exception.Response.StatusCode
}
```

**Kỳ vọng:** HTTP `403`; không có giao dịch mới, số dư không đổi. Nếu hệ thống trả `200`, không lặp lại và kiểm tra ngay transaction, balances cùng audit event.

## Attack 4: customer gọi chức năng quản trị

```powershell
$headers1 = @{ Authorization = "Bearer $customer1Token" }
$body = @{
  userId = "attack-demo-user"
  fullName = "Unauthorized Demo"
  password = "DemoOnly123!"
  walletAddress = "0x0000000000000000000000000000000000000001"
  accountId = "ATTACK-DEMO-1"
  initialBalance = 0
} | ConvertTo-Json

try {
  Invoke-WebRequest "http://127.0.0.1:8000/api/admin/customers" -Headers $headers1 -Method Post -ContentType "application/json" -Body $body
} catch {
  [int]$_.Exception.Response.StatusCode
}
```

**Kỳ vọng:** HTTP `403`. User và account giả lập không được tạo trong Firestore. Không chạy request này với token Admin.

## Attack 5: phát lại request chuyển khoản (replay)

Đây là kiểm tra chống gửi lặp khi client mất response. Nó tạo đúng **một giao dịch demo**; dùng số tiền nhỏ và tài khoản demo. Token phải thuộc customer-002, người có `ACC-1002`.

```powershell
$replayKey = [guid]::NewGuid().ToString("N")
$headers2 = @{
  Authorization = "Bearer $customer2Token"
  "Idempotency-Key" = $replayKey
}
$body = @{
  userId = "customer-002"
  toAccount = "ACC-1001"
  amount = 1
} | ConvertTo-Json

$first = Invoke-RestMethod "http://127.0.0.1:8000/api/transactions/transfer" -Headers $headers2 -Method Post -ContentType "application/json" -Body $body
$second = Invoke-RestMethod "http://127.0.0.1:8000/api/transactions/transfer" -Headers $headers2 -Method Post -ContentType "application/json" -Body $body
$first.transaction.transactionId
$second.transaction.transactionId
$second.idempotentReplay
```

**Kỳ vọng:** hai lần trả cùng `transactionId`, lần hai có `idempotentReplay = True`; số dư chỉ thay đổi một lần, chỉ có một transaction tương ứng. Đây là kiểm thử retry an toàn, không phải giao dịch tấn công thành công.

## Attack 6: sửa bằng chứng sau khi giao dịch đã ghi

1. Tạo một giao dịch nhỏ giữa hai tài khoản demo hoặc chọn một event `TRANSFER` hiện có.
2. Trong Firestore, ghi lại giá trị ban đầu trước khi sửa. Sửa **một giá trị duy nhất** trong transaction hoặc `details.balanceSnapshots` của audit event; không sửa `data_hash`/hash tương ứng.
3. Đăng nhập Audit bằng `auditor-001`, tìm đúng event và bấm **Verify**.

**Kỳ vọng:** event bị đánh dấu `MISMATCH` vì nội dung Firestore không còn khớp hash/bằng chứng blockchain hoặc transaction liên kết. Khôi phục chính xác giá trị ban đầu rồi Verify lại; kết quả cần trở về `MATCH` nếu không có trường nào khác bị thay đổi.

Có thể dùng tamper tool hiện có để thay đổi có kiểm soát một audit event:

```powershell
cd ..\backend
.\.venv\Scripts\python.exe .\tamper_data.py --event-id EVENT_ID --confirm
```

Chỉ chạy với event demo. Ghi lại dữ liệu trước khi chạy; không chạy lặp trên cùng event nếu chưa khôi phục.

## Kết thúc demo

- Khôi phục mọi trường Firestore đã sửa.
- Xác nhận các event đã khôi phục Verify ra `MATCH`.
- Đăng xuất các user demo. Không chia sẻ session token hoặc service-account JSON.

Các kịch bản trên minh họa kiểm soát truy cập, tính toàn vẹn và chống replay; chúng không thay thế kiểm thử bảo mật độc lập.
