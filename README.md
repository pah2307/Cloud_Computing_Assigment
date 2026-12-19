> **V3:** Xem phần “Bản nâng cấp V3” ở cuối README cho benchmark KF/CA/EKF, 4.671 xe Hà Nội + TP.HCM, mô phỏng trạm và Cloud Compute. Mở `research_results/Bao_cao_Benchmark.html` để xem bảng và biểu đồ đã đo.

# Bus GPS Data Collection — TP.HCM và Backblaze B2

Đồ án mô phỏng 2.432 xe thuộc 180 tuyến tại TP.HCM, lưu GPS và kết quả lọc Kalman vào SQLite, hiển thị dashboard và đồng bộ theo lô lên Backblaze B2. Yêu cầu Python 3.10 trở lên, không cần Docker/WSL.

## Chọn chế độ demo

| Chế độ | Lệnh khởi động | Đồng bộ cloud |
|---|---|---|
| A — Chạy theo lịch chuyến và giờ thực UTC+7 | `python service_day.py` | `python sync_day.py --day-dir "service_days/$day"` |
| B — Thử tải có dashboard và đồng bộ trong lúc chạy | `python app.py load-test ... --cloud-ready --hold` | `python cloud_sync.py --db demo_live01/gps_load.sqlite3` |
| C — Thử tải nhanh, xuất toàn bộ dữ liệu cuối lượt | `python app.py load-test ... --step-seconds 0` | Xuất JSONL.GZ rồi upload thủ công |
| Kiểm thử offline | Chọn A hoặc B | Thêm `--local-dir mock_cloud` |

Đọc mục 1 để chuẩn bị, rồi chọn **một** chế độ A/B/C bên dưới. Các lệnh PowerShell được chạy tại thư mục chứa `app.py` (trong ZIP là `Bus_GPS_demo`). Không cần chạy cả ba chế độ cùng lúc.

## 1. Cài đặt (Windows + VSCode, không Docker/WSL)

Giải nén ZIP, mở thư mục chứa `app.py` trong VSCode, mở Terminal PowerShell (Ctrl + J). Kiểm tra Python và cài thư viện:

```powershell
python --version
python -m pip install -r requirements.txt
python -c "import boto3, dotenv; print('OK')"
```

Sao chép **file .env hiện có** từ thư mục đồ án cũ vào cùng thư mục app.py. Nếu chưa có, sao chép .env.example thành .env và điền hai khóa mới từ Backblaze. Bucket/endpoint/region đã được điền sẵn trong mẫu. Khóa từng đưa vào chat cần thu hồi và tạo lại. Application Key cần quyền Read and Write, giới hạn bucket; quyền đọc/list cần thiết để xác minh object tồn tại (HEAD) trước khi gửi. Không đưa .env vào Git/ZIP.

### 1.1. Cấu hình Backblaze B2

Trong Backblaze Console, chọn bucket Private của đồ án. Tạo Application Key giới hạn quyền trong bucket, Read and Write. Nếu đã có file `.env` với khóa mới hợp lệ thì dùng lại. Nếu chưa có file, chạy:

```powershell
Copy-Item .env.example .env
```

Mở `.env` và điền key đã tạo, không gửi khóa bí mật cho người khác:

```dotenv
B2_BUCKET=btl-cloud-bus-gps-hcm-demo
B2_ENDPOINT=https://s3.us-east-005.backblazeb2.com
B2_REGION=us-east-005
B2_KEY_ID=KEY_ID_CUA_BAN
B2_APPLICATION_KEY=APPLICATION_KEY_CUA_BAN
```

Nếu dùng bucket khác, sửa cả tên bucket, endpoint và region tương ứng. Không upload file `.env`. Chương trình sync sẽ đọc cấu hình này; demo ghi SQLite có thể chạy khi chưa cấu hình cloud.

## 2. Demo A — Chạy theo giờ thực Việt Nam (khuyến nghị)

### 2.1. Terminal 1 — Khởi động mô phỏng và dashboard

```powershell
$day = (Get-Date).ToUniversalTime().AddHours(7).ToString('yyyy-MM-dd')
python service_day.py --date $day
```

Hoặc chạy ngắn gọn `python service_day.py`.

Chương trình tự chọn ngày hôm nay theo UTC+7; tạo thư mục service_days/YYYY-MM-DD và mở dashboard http://127.0.0.1:8083.
Màn hình có giờ hiện tại theo Việt Nam, khung giờ đang hoạt động, số xe có chuyến đang chạy, số GPS đã ghi, bản đồ vị trí Kalman mới, khung giờ và số GPS của từng DB, danh sách chuyến với giờ xuất bến, giờ kết thúc, tiến độ và tìm kiếm.

Xe chỉ phát GPS mỗi 10 giây trong chuyến được lập lịch. Trước 05:00 không phát GPS. Giữa các chuyến có thời gian nghỉ 5 phút; nếu chiều ngược lại không còn chuyến thì mô hình giả định quay về không ghi GPS rồi mới chạy lại nếu còn giờ xuất bến. Chương trình không phát dữ liệu quá khứ nếu mở muộn hoặc dừng giữa ngày. Lượt mô phỏng được lập từ lịch theo chiều trong published_variants, ngày trong tuần, thời lượng lộ trình và khoảng cách chuyến; chỉ những chiều có đường đi và giờ lịch hợp lệ được chạy. Lịch không phải lịch điều độ thật; không có định vị xe ngoài đời thật. Một số chuyến kết thúc sang ngày kế tiếp.

### 2.2. Terminal 2 — Đồng bộ GPS lên Backblaze

Giữ Terminal 1 chạy. Mở Terminal mới trong VSCode và chạy lệnh dưới nếu cả hai terminal mở trong cùng ngày dịch vụ (UTC+7):

```powershell
$day = (Get-Date).ToUniversalTime().AddHours(7).ToString('yyyy-MM-dd')
python sync_day.py --day-dir "service_days/$day"
```

Nếu máy đặt múi giờ khác Việt Nam hoặc đang chạy chuyến kéo dài qua 0h, dùng chính xác tên thư mục mà Terminal 1 tạo. Worker quét tất cả DB theo giờ trong ngày đó, gom mẫu mới mỗi 10 giây, upload qua .env. Khi Internet lỗi, dữ liệu tiếp tục ghi SQLite; worker gửi lại khi có mạng. Có thể tắt Terminal 2, mở lại với đúng lệnh và thư mục để tiếp tục.

### 2.3. Kiểm tra dữ liệu trên Backblaze

Vào Backblaze Console > Buckets > bucket của đồ án > Browse Files: kiểm tra prefix service-day/YYYY-MM-DD/HHMM/run_id/. Ngày và giờ trong prefix là ngày/giờ địa phương của slot. Ví dụ:

```text
service-day/2026-12-17/1700/<run_id>/gps_000000000001_000000001792.jsonl.gz
```

Bản ghi có vehicle_id, trip_id, route_code, direction, captured_at, received_at, lat_e6/lon_e6, kf_lat_e6/kf_lon_e6, speed_est_kmh. captured_at và received_at ở UTC trong JSON; dashboard dùng UTC+7. Tọa độ chia cho 10^6 để ra độ.

### 2.4. Tạo DB theo giờ trước khi chạy (tùy chọn)

Nếu muốn chỉ tạo lịch và DB trống mà không chạy:

```powershell
python service_day.py --date 2026-12-17 --output thu_ngay --prepare
```

Đã đóng gói service_day_example (lịch ngày 17/12/2026, 21 DB theo giờ từ 05:00 tới 02:00 ngày tiếp theo). Các bảng GPS rỗng vì chưa chạy ở các thời điểm đó; bảng trips có lịch dự kiến. Dùng làm mẫu kiểm tra, không coi là lịch sử định vị thực. Mỗi DB giờ chứa trips giao với khung giờ, GPS, fleet, routes, run_info và cloud_queue. schedule.sqlite3 là bảng lịch tổng, slots là danh sách DB. Dùng ngày hiện tại hoặc khởi tạo thư mục mới; chương trình hiện chạy một ngày dịch vụ, ngày khác chạy lại lệnh để tạo lịch mới. Nếu dừng rồi mở lại cùng ngày, kế hoạch cũ được dùng lại và chỉ ghi GPS từ giờ hiện tại. Bộ lọc Kalman được khởi tạo lại khi khởi động hoặc chuyển chuyến.

### 2.5. Kiểm thử offline (không có tài khoản Backblaze)

Kiểm tra không cần B2: thay Terminal 2 bằng:

```powershell
python sync_day.py --day-dir "service_days/$day" --local-dir mock_cloud
```

Đây là kho giả lập, không ghi lên Backblaze. Checkpoint local riêng.

## 3. Demo B — Thử tải và đồng bộ B2 trong lúc chạy

### 3.1. Terminal 1 — Thử tải

```powershell
python app.py load-test --scenario hcm-all --live --rounds 60 --step-seconds 10 --port 8081 --output demo_live01 --cloud-ready --hold
```

Mở http://127.0.0.1:8081. Demo gốc giữ dashboard tuyến, lịch sử, mô phỏng 2.432 xe/180 tuyến. --step-seconds 10 là tốc độ thực mỗi đợt, nhưng chế độ này không lập lịch theo giờ xuất bến; dùng chế độ 2 để chạy theo lịch. --cloud-ready tạo hàng đợi; --output bắt buộc và cần thư mục mới mỗi lượt. 60 đợt = 145.920 mẫu dự kiến.

### 3.2. Terminal 2 — Đồng bộ GPS

Chờ dashboard xuất hiện rồi mở terminal thứ hai:

```powershell
python cloud_sync.py --db demo_live01/gps_load.sqlite3
```

Mặc định 10 giây/lần, tối đa 10.000 mẫu/object, nhiều lô liên tiếp khi cần đuổi kịp backlog. Worker tự thoát sau khi lượt chạy hoàn tất và đã gửi hết mẫu. Nếu demo bị tắt cưỡng bức, chạy lại worker với --once để gửi các mẫu đã commit rồi thoát. Chạy lại cùng lệnh không tạo thêm bản ghi đã đồng bộ. Tăng rounds hoặc giảm step-seconds để stress-test cục bộ; ví dụ rounds 360, step-seconds 0. Gốc ZIP không có kịch bản 1 triệu xe riêng và giới hạn của SQLite vẫn tồn tại.

### 3.3. Demo tải lớn nhanh (360 đợt = 875.520 mẫu)

Terminal 1:

```powershell
python app.py load-test --scenario hcm-all --live --rounds 360 --step-seconds 0 --port 8081 --output demo_live360 --cloud-ready --hold
```

Terminal 2:

```powershell
python cloud_sync.py --db demo_live360/gps_load.sqlite3
```

Nếu chỉ muốn quan sát chuyển động nhanh trên dashboard, đổi `--step-seconds 0` thành `--step-seconds 0.5`. Thay tên thư mục `--output` và đường dẫn `--db` tương ứng mỗi lượt.

### 3.4. Kiểm thử offline và gửi lại backlog

Thay lệnh ở Terminal 2 bằng lệnh sau để kiểm thử kho giả lập (không gọi B2):

```powershell
python cloud_sync.py --db demo_live01/gps_load.sqlite3 --local-dir mock_cloud
```

Nếu demo bị dừng, có thể gửi các mẫu đã commit lên B2 rồi thoát:

```powershell
python cloud_sync.py --db demo_live01/gps_load.sqlite3 --once
```

Mở lịch sử GPS từ DB đã tạo:

```powershell
python app.py history --db demo_live01/gps_load.sqlite3
```

## 4. Demo C — Thử tải nhanh, xuất file và upload thủ công

Chế độ cũ vẫn được giữ nguyên. Chạy thử tải cục bộ:

```powershell
python app.py load-test --scenario hcm-all --live --rounds 360 --step-seconds 0 --port 0 --output demo_hcm
```

Chờ báo **SQLite đối soát: 875,520 mẫu / 2,432 xe** rồi chạy:

```powershell
python cloud_pipeline.py archive-local --db demo_hcm/gps_load.sqlite3 --out hcm_all.jsonl.gz
```

File `hcm_all.jsonl.gz` nằm cạnh app.py, chứa GPS mô phỏng và tọa độ Kalman. Giữ nguyên file nén, vào Backblaze > bucket Private > Browse Files > Upload, chọn file đó. Đây là upload thủ công cuối lượt, không phải đồng bộ trực tuyến.

Kiểm tra số mẫu trong file nén đã xuất hoặc tải về từ Backblaze:

```powershell
python -c "import gzip; print(sum(1 for _ in gzip.open('hcm_all.jsonl.gz','rb')))"
```

Kết quả dự kiến: `875520`. Lượt tiếp theo dùng tên mới cho cả thư mục output và file xuất, ví dụ `demo_hcm_02` và `hcm_all_02.jsonl.gz`.

Nếu muốn xem dashboard, đổi `--step-seconds 0` thành `--step-seconds 0.5`, thêm `--hold` rồi mở địa chỉ được in trong terminal. Khoảng giữa mẫu mô phỏng vẫn là 10 giây, step-seconds chỉ đổi tốc độ trình diễn. Khi đối soát xong, mở Terminal khác để xuất file hoặc Ctrl+C đóng dashboard rồi xuất.

```powershell
python app.py history --db demo_hcm/gps_load.sqlite3
```

Trên Windows có thể thay `python` bằng `py` nếu cần. Trên macOS/Linux thường dùng `python3`.

## 5. Cơ chế chống trùng và phục hồi

- GPS và hàng đợi cloud_queue được commit trong cùng transaction. ID tăng theo thứ tự commit, không dựa vào timestamp (nhiều xe có thể cùng thời gian).
- Worker đọc SQLite ở chế độ read-only, không chờ cloud trong đường ghi GPS.
- Pending lưu chính xác payload gzip, SHA-256, khoảng ID và tên object vào checkpoint riêng trước khi gọi B2.
- HEAD kiểm tra object cùng tên và hash/kích thước. Nếu đã tồn tại đúng thì chỉ cập nhật checkpoint. Nếu khác thì dừng, không ghi đè.
- Sau API thành công worker mới tăng checkpoint và xóa pending trong một transaction. Nếu mất mạng hoặc mất ACK, lần sau gửi đúng batch đã lưu, không gom lại.
- Giữ nguyên database gốc, các file *.b2-sync.sqlite3 và sidecar journal đang hoạt động. Không xóa/rebuild checkpoint hoặc sửa/xóa object cloud thủ công, vì có thể gây upload lại hoặc mất bảo đảm chống trùng. Không sao chép DB đang ghi bằng cách copy riêng file chính bỏ WAL; dừng chương trình trước khi backup.
- Một file object cho một khoảng ID; khóa logic mẫu là run_id + vehicle_id + seq. B2 có cơ chế phiên bản object: thiết kế giảm PUT trùng trong tình huống retry và ACK mất, không cam kết exactly-once tuyệt đối về phiên bản vật lý nếu mạng có lỗi bất thường hay có nhiều máy tạo checkpoint độc lập.
- Object storage không phải DB realtime; dashboard đọc SQLite, worker gửi lịch sử theo lô. Không cần Docker. Máy Windows phải đang chạy, không sleep; khi tắt máy thì không có phát GPS mới.

## 6. Kiểm thử

```powershell
python -m unittest discover -s tests -v
```

5 kiểm thử cục bộ: rollback và mẫu trùng; mất mạng + mất ACK + restart; xung đột object; ràng buộc checkpoint; lịch theo giờ, không xuất trước giờ, xe không chạy 2 chuyến chồng nhau, đối chiếu trip_id/direction và đồng bộ giờ.

Kiểm thử tích hợp đã chạy tại môi trường xây dựng:
- Demo gốc 2.432 xe × 5 mẫu = 12.160 mẫu: xuất 5 object vào kho giả lập, đối chiếu toàn bộ nội dung với cloud_pipeline.py; không trùng, chạy worker lần nữa không gửi thêm.
- Demo cũ không bật cloud-ready: 2.432 mẫu, đối soát thành công.
- Chế độ ngày thực: ngày 17/12/2026 tạo 21 DB giờ, 30.858 chuyến kế hoạch; 2.191 xe có ít nhất một chuyến từ danh mục đủ dữ liệu trong ngày, không phải toàn bộ 2.432 xe cùng chạy.
- Tại một thời điểm kiểm thử khung 17:00–18:00, 1.792 xe có chuyến và 1.792 mẫu ghi, đồng bộ đúng vào thư mục giả lập. Số xe thay đổi theo giờ.
- Kiểm tra HTTP dashboard và cú pháp JS. Không dùng khóa bí mật trong chat. Chưa thử API B2 thật với khóa của bạn, và chưa thực hiện benchmark nhiều triệu xe, chưa chạy toàn bộ ngày 21 giờ liên tục. 

## 7. Dừng, tiếp tục và kiểm tra lỗi thường gặp

| Tình huống | Cách xử lý |
|---|---|
| Không có GPS mới trong demo A | Kiểm tra giờ UTC+7 và danh sách chuyến đang chạy; xe chưa đến lịch sẽ chưa có GPS. |
| Dashboard không mở | Kiểm tra địa chỉ in trong terminal; chế độ A mặc định 8083, B ví dụ 8081. Nếu port đang bận, chọn port khác bằng --port. |
| Sync không chạy vì thiếu DB | Khởi chạy Terminal 1 trước, chờ DB được tạo và kiểm tra đúng đường dẫn từ Terminal 2. |
| Thư mục output đã tồn tại ở demo B/C | Tạo lượt chạy mới với tên output mới; sửa đường dẫn DB trong lệnh sync hoặc archive tương ứng. |
| Mất Internet | Không xóa SQLite/checkpoint; chương trình ghi GPS vẫn chạy. Worker sẽ thử lại hoặc khởi động lại với cùng đường dẫn. |
| Lỗi xác thực/quyền B2 | Kiểm tra .env, endpoint, region, bucket và Application Key đủ quyền Read and Write. |
| Muốn ngừng | Ctrl+C ở Terminal mô phỏng, đợi sync gửi backlog hoặc khởi động lại worker sau khi có mạng. |

**Lưu ý:** Kiểm thử B2 thật cần thực hiện trên máy và tài khoản của bạn; kết quả local không bảo đảm tải lớn trên mạng thực tế.

---

# Bản nâng cấp V3 – So sánh Kalman, đa lõi và Cloud Compute (17/12/2026)

**Các demo A/B/C và dashboard gốc vẫn giữ nguyên; phần mới là chế độ thử nghiệm và tính toán độc lập.** Không cần Docker/WSL. Không có khóa bí mật trong ZIP. Nếu Application Key từng xuất hiện trong chat, thu hồi và tạo key mới trên Backblaze trước khi dùng.

## 1. Dữ liệu Hà Nội và TP.HCM

Đã khôi phục từ file BTL cũ của nhóm `BTL_Cloud_BUS_GPS_DATA_COLLECTION.zip`, snapshot ngày 11/12/2026 (catalog, route shapes, basemap Hà Nội):
 
| Thành phố | Xe theo cấu hình cũ | Tuyến danh mục | Lộ trình theo chiều |
|---|---:|---:|---:|
| TP.HCM | 2.432 | 180 | 309 |
| Hà Nội | 2.239 | 165 | 289 |
| Tổng | 4.671 | 345 | 598 |

Nguồn ghi trong catalog cũ: Trung tâm Quản lý Giao thông công cộng TP.HCM (buyttphcm.com.vn / API apicms.ebms.vn) và Tìm Buýt của Transerco (timbus.vn). Đây là snapshot đã lưu của nhóm, **không xác minh lại trực tuyến số tuyến/xe hiện hành**, không phải GPS xe thật. GPS, động lực học, lịch chạy là mô phỏng. Một số tuyến không có đủ hình dạng hai chiều; không giả mạo vị trí khi thiếu đường. Sửa tài nguyên nền bản đồ để chọn đúng thành phố; demo lịch theo giờ (service_day.py) vẫn dành riêng TP.HCM.

## 2. Các lệnh mới – Windows VSCode

Mở thư mục chứa app.py trong VSCode; mở PowerShell, dùng Python 3.10+:
```powershell
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

### D – Hai thành phố, 4.671 xe, dashboard, đồng bộ thật

Terminal 1 (mỗi lần chọn thư mục output mới):
```powershell
python app.py load-test --scenario hanoi_hcm_all --live --rounds 60 --interval-seconds 10 --step-seconds 10 --port 8081 --output demo_hn_hcm01 --cloud-ready --hold
```
Mở http://127.0.0.1:8081; chọn TP.HCM hoặc Hà Nội trên tab mô phỏng. Terminal 2 (dùng .env cũ **mới tạo khóa an toàn**):
```powershell
python cloud_sync.py --db demo_hn_hcm01/gps_load.sqlite3
```
`--interval-seconds` là khoảng cách timestamp GPS; `--step-seconds` là thời gian chờ thật trên máy demo. Chạy real time thì đặt bằng nhau. Đừng nhầm tốc độ trình diễn với tần suất thu mẫu. Số mẫu dự kiến 4.671 × 60 = 280.260.

### E – Dừng bến, tăng tốc, phanh và đổi hướng

```powershell
python app.py load-test --scenario hanoi_hcm_all --dynamic --rounds 60 --interval-seconds 5 --step-seconds 5 --port 8081 --output demo_dynamic01 --cloud-ready --hold
```
`--dynamic` dùng profile 60s: dừng bến 8s, tăng tốc tới tốc độ giới hạn 5–9,5 m/s, chạy đều, phanh 1,25 m/s² từ giây 44, sau đó dừng. Đường có góc rẽ tạo thay đổi hướng. Profile thử nghiệm này không phải lịch xe thật và không đảm bảo đúng giờ chuyến; service_day vẫn giữ mô phỏng lịch cũ. Với dữ liệu tuyến có thời gian bất thường (ví dụ 61-68: 10,57 km/1 phút), dynamic giới hạn speed cap; không sửa snapshot gốc. Benchmark riêng có 20% đường rẽ góc tổng hợp, để kiểm tra các đoạn rẽ mạnh; không phải đường thực tế.

### F – Đo, so sánh thuật toán và ảnh hưởng tần suất

```powershell
python research_bench.py --scenario hanoi_hcm_all --duration 180 --intervals 1 5 10 30 --repeat 2 --processes 1 2 4 --output research_my_pc
Start-Process .\research_my_pc\Bao_cao_Benchmark.html
```
So sánh GPS thô, hold, ngoại suy tuyến tính, Moving Average(3), Median(3), EMA(0,5), CV-KF gốc, CV-KF vector hóa, CA-KF, EKF. CV/CA dùng trạng thái [x,v] hoặc [x,v,a] theo hai trục mét, EKF dùng [x,y,v,heading,turn rate] với hàm chuyển phi tuyến midpoint và Jacobian. Đây là EKF thật được hiện thực, không chỉ đổi tên Kalman. Các tham số minh họa cố định, chưa tune bằng tập độc lập; CV gốc dùng microđộ và Q/R cũ, bản NumPy dùng mét và Q/R mới nên so sánh **hai cấu hình**, không quy toàn bộ khác biệt RMSE cho vector hóa.

Cùng quỹ đạo nền 1s, cùng nhiễu 15m/trục, cùng khoảng mất GPS 20s/120s độc lập mỗi xe, seed 2026. Lấy mẫu con ở 1, 5, 10, 30 giây. Không dùng truth trong bộ lọc. Báo cáo có RMSE có GPS, mất GPS, tổng thể và tỷ lệ có kết quả; tốc độ mẫu/s, RAM mảng trạng thái, ảnh hưởng chu kỳ, quỹ đạo và đa tiến trình. Moving Average/Median/EMA giữ đầu ra gần nhất khi thiếu GPS. GPS thô không thể ước lượng khi mất GPS, **không so RMSE toàn bộ khi coverage khác nhau**. Ở chu kỳ dài, CA/EKF có thể tệ hơn CV do tham số, sai lệch mô hình, quay gấp, nhiễu và dự đoán kéo dài; không khẳng định biến thể phức tạp luôn tốt hơn.

Dữ liệu đã đo đi kèm: `research_results/benchmark.csv`, `benchmark.json`, `parallel.csv`, `trace.json`, `Bao_cao_Benchmark.html`. Lệnh trên chạy lại trên máy bạn; tốc độ khác môi trường là bình thường. Lưu ý giới hạn 5 triệu mẫu nền 1s để tránh tràn RAM, có thể giảm --duration hoặc số xe. Với 4.671 xe và 180s, tổng số mẫu gồm timestamp 0: 845.451 ở 1s; 172.827 ở 5s; 88.749 ở 10s; 32.697 ở 30s.

### G – Stress test thuật toán 1,2 triệu xe, phân shard

```powershell
python research_scale.py --vehicles 1200000 --rounds 3 --interval 10 --algorithm cv --shard 50000 --workers 1 2 4 --output research_my_pc/scale.csv
```
Tạo 1,2 triệu quỹ đạo thẳng giả lập, 3 mẫu/xe, tổng 3,6 triệu mẫu, chia 24 shard 50.000 xe. Đo thời gian wall-clock gồm sinh mẫu, lọc, metric, process + IPC. Mỗi shard được giải phóng sau khi chạy, **không phải 1,2 triệu xe chạy online liên tục, không đo SQLite/B2**. Kết quả này chỉ chứng minh xử lý CPU dạng batch/shard. Muốn 1,2 triệu xe online phải có state bền vững cho từng shard, broker, kiểm thử end-to-end, dung lượng/throughput của cloud và SLA.

### H – Thử tải 360 mẫu/xe

```powershell
python app.py load-test --scenario hanoi_hcm_all --dynamic --rounds 360 --interval-seconds 10 --step-seconds 0 --port 8081 --output demo_hn_hcm360 --cloud-ready --hold
```
1.681.560 mẫu. Thời gian mô phỏng 3590 giây từ mẫu đầu đến mẫu cuối; --step-seconds 0 chạy nhanh tối đa, không phải realtime. Có thể đồng bộ Terminal 2 như mục D. Không bật cloud-ready nếu chỉ muốn benchmark ingest SQLite tách riêng.

## 3. Cloud Compute thực sự – vẫn dùng Backblaze B2

**B2 là object storage; không thể chạy file Python/Kalman trực tiếp trong bucket.** Backblaze có các đối tác compute kết nối B2, xem https://www.backblaze.com/cloud-storage/solutions/compute và https://www.backblaze.com/docs/cloud-storage-about-backblaze-b2-cloud-storage. Không yêu cầu bỏ B2. Cần VM/VPS Linux hoặc Windows có CPU và Python, có thể là một máy ảo của dịch vụ khác.

CSV/JSONL GPS thô vẫn được lưu SQLite → cloud_sync.py → prefix raw `live/YYYY-MM-DD/run_id/` hoặc `service-day/YYYY-MM-DD/HHMM/run_id/`. `cloud_processor.py` chỉ đọc GPS thô lat_e6/lon_e6 và captured_at, KHÔNG lấy sẵn kết quả Kalman local. Tự tính lại CV/CA/EKF, quãng đường tích lũy theo vị trí ước lượng, tốc độ từng khoảng, vận tốc trung bình theo thời gian, đánh dấu mất GPS. Kết quả ở `processed/{algorithm}/{prefix}/gps_....jsonl.gz`. Vận tốc/quãng đường tính từ vị trí ước lượng, gồm vị trí dự đoán, không phải đo chính xác thực địa. Một state riêng cho mỗi run/thuật toán/prefix. Service-day mỗi DB giờ là run riêng, chưa giữ liên tục state giữa các giờ; không coi quãng đường giữa hai file là một chuyến hoàn chỉnh.

### Offline trước (không gửi Internet)
Terminal 1:
```powershell
python app.py load-test --scenario hanoi_hcm_all --rounds 3 --interval-seconds 5 --step-seconds 0 --port 8081 --output offline_v3 --cloud-ready
```
Terminal 2:
```powershell
python cloud_sync.py --db offline_v3/gps_load.sqlite3 --local-dir mock_b2
```
Copy prefix được in trong log, không copy tên file gps_...:
```powershell
$prefix = "live/YYYY-MM-DD/RUN_ID_DA_IN"
python cloud_processor.py --local-dir mock_b2 --prefix $prefix --algorithm ekf --workers 2 --state compute_ekf01.sqlite3 --once
python cloud_inspect.py --local-dir mock_b2 --prefix $prefix --algorithm ekf
```
Chạy lại cloud_processor cùng lệnh: checkpoint đứng yên, không tính/upload lô trùng. Đổi thuật toán dùng state file khác: --algorithm cv --state compute_cv01.sqlite3.

### Chạy thật trên VM (không Docker/WSL)
1. Tạo VM ở nhà cung cấp compute mà bạn có quyền, ví dụ Linux có 2–4 vCPU và đủ RAM/đĩa; không có VM thì chưa thể chứng minh cloud compute thật. Chi phí phụ thuộc dịch vụ; tự xác nhận trước khi tạo. Không gửi password/key trong chat.
2. Upload ZIP/giải nén hoặc copy các file cloud_processor.py, cloud_inspect.py, research_filters.py, cloud_sync.py, cloud_pipeline.py, history_dashboard.py, console.py, requirements.txt lên VM. Dùng VSCode Remote SSH hoặc scp theo tài khoản của bạn. Trong terminal VM tạo venv:
```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```
3. Tạo .env trên VM bằng cấu hình B2 hiện có, dùng key mới chỉ quyền cần thiết (list/read/write object bucket/prefix phù hợp). Không truyền khóa qua chat; không commit .env; file permission 600 trên Linux. AWS S3-compatible key phải có quyền list/get/head/put tương ứng. Đảm bảo thời gian VM chính xác.
4. Trên Windows chạy demo D + cloud_sync như thường. Copy prefix đã upload; trên VM Linux:
```bash
PREFIX='live/YYYY-MM-DD/RUN_ID_DA_IN'
python cloud_processor.py --prefix "$PREFIX" --algorithm ekf --workers 2 --state compute_ekf01.sqlite3 --once
python cloud_inspect.py --prefix "$PREFIX" --algorithm ekf
```
Bỏ --once để polling liên tục. Khi demo, dừng máy mô phỏng sau khi có raw object, vẫn cho worker VM tính kết quả đã tải lên. Mở console B2 thấy processed/ekf/... và log CPU trên VM; host thật mới chứng minh cloud computing. Dùng storage bền vững cho checkpoint, không chạy hai VM với checkpoint riêng trên cùng prefix/thuật toán. Nếu sử dụng process nhiều lõi, chỉ một process chính quản trị state/pending, chia các xe giữa process con, lấy kết quả và commit. Mỗi lô source được giới hạn, tránh tải tất cả dữ liệu vào RAM. VM thật chưa được truy cập/tạo trong lần nâng cấp này; local mock đã test.

### Chống trùng, mất mạng, thứ tự
- Ghi GPS + cloud_queue cùng transaction; khóa sample trong SQLite là vehicle_id + seq, run_id phân biệt các phiên.
- cloud_sync: pending có payload hash, first/last ID, tên object bền vững, HEAD đối chiếu checksum/size, retry. Không gửi lại lô khác khi đang chờ ACK.
- cloud_processor: chỉ đọc range liên tục; kiểm tra SHA-256 metadata ở B2; kiểm tra số dòng và run_id. Từng xe theo seq/timestamp; nếu trùng seq bỏ qua; timestamp đi lùi dừng. State theo xe và pending kết quả commit cùng transaction SQLite. Sau khi upload được xác nhận mới tăng checkpoint; nếu mất ACK sẽ kiểm tra lại object. Không cam kết exactly-once tuyệt đối nếu nhiều VM độc lập, source thay đổi, hoặc mất cả state.
- Nếu missing GPS từ lúc bắt đầu xe chưa có state: để null cho tới mẫu đầu tiên. Có state thì dự đoán; uncertainty tăng. Mất Internet không đồng nghĩa mất GPS.

## 4. Tối ưu lượng dữ liệu lớn
- Tách ingest, storage, computation. Đưa lô nén lên B2, không upload từng mẫu. Worker đọc batch, giữ state cuối từng xe, không giữ lịch sử toàn bộ trong RAM.
- Vector hóa NumPy giúp xử lý nhiều xe đồng thời trong một process. Các model CV/CA/EKF vector hóa dùng ma trận batched; cùng xe phải giữ thứ tự timestamp/sequence.
- CPU-bound: process (khác thread HTTP) có thể tận dụng nhiều lõi, nhưng phải đo chi phí IPC, số CPU thực cấp, batch/shard và CPU quota. Chạy nhiều lõi không luôn nhanh hơn. Với tải lớn hơn, partition theo vehicle_id vào worker ổn định, broker như Kafka phân phối, DB phân tán cho truy vấn, B2 lưu raw/processed dài hạn. Các cấu phần Kafka/DB phân tán là đề xuất, chưa triển khai.
- 1,2 triệu xe / 10s = 120.000 mẫu/s, 432 triệu/h, 6,912 tỷ mẫu/16h và ước 1,3824 TB nếu 200 B/mẫu (chưa tính index/WAL/queue). Chia shard không giảm tổng data; không khẳng định đáp ứng nếu chưa benchmark toàn chuỗi.
- 4.671 xe / 1s = 4.671 mẫu/s, nếu cùng chạy 16h: 269.049.600 mẫu/ngày ~53,81 GB (200 B giả định). 10s: 26.904.960 mẫu/ngày ~5,38 GB. Chu kỳ 1s gấp 10 lần 10s; RAM state theo xe không tăng 10 lần nhưng tải CPU và I/O tăng gần 10 lần.
- SQLite theo giờ giảm kích thước file, dễ truy vấn lịch sử; SQLite một writer mỗi DB. Lưu đủ dung lượng phụ thuộc ổ đĩa/index, không phải chỉ số lý thuyết. Không dùng SQLite đơn máy cho 1,2 triệu xe nếu chưa đo. Chi phí thực tế tính bằng page_count × page_size, cộng WAL, hàng đợi, index, file checkpoint; 200 B là giả định, không phải số đo.

## 5. Đánh giá thêm dựa trên trạm dừng, MultiGo và sampling

MultiGo là ứng dụng chính thức TP.HCM, có danh sách trạm dừng theo thứ tự tuyến, biểu đồ giờ và thời gian xe đến. Nguồn công khai:
- https://multigo.golabs.vn/huong-dan-su-dung/tra-cuu-thong-tin-tuyen-xe/
- https://multigo.golabs.vn/huong-dan-su-dung/theo-doi-tram-va-thong-bao-xe-den-tram/
- https://multigo.golabs.vn/faq-2/

Không lấy được trace GPS đang chạy hoặc chu kỳ lấy mẫu nội bộ MultiGo từ trang hướng dẫn công khai. Do đó, **không gán số liệu của BTL cho MultiGo**. Đã dùng tọa độ trạm do snapshot BTL/eBMS lưu ngày 11/12/2026 để thống kê thực nghiệm.

```powershell
python stop_sampling.py --output research_my_pc
python research_report.py research_my_pc
```
Kết quả có 14.072 mục trạm theo biến thể tuyến TP.HCM, 330 biến thể có cặp hợp lệ; 13.706 cặp trạm liên tiếp hợp lệ, khoảng cách Haversine trung vị 374,65m, trung bình 484,70m, P10 192,23m, P90 781,21m. 11,08% cặp ≤200m, 2,16% ≤100m. Đường chim bay thường ngắn hơn đường thực tế, không phải chiều dài xe lái; một trạm có thể xuất hiện nhiều tuyến. Đã loại một cặp <1m; lọc cặp >20km và không thấy cặp nào vượt ngưỡng. Tọa độ không phải GPS thời gian thực xe.

| Vận tốc | Xe đi trong 1s | 2s | 5s | 10s | 30s |
|---|---:|---:|---:|---:|---:|
| 20 km/h | 5,6m | 11,1m | 27,8m | 55,6m | 166,7m |
| 30 km/h | 8,3m | 16,7m | 41,7m | 83,3m | 250,0m |
| 40 km/h | 11,1m | 22,2m | 55,6m | 111,1m | 333,3m |

Nếu yêu cầu chỉ theo dõi tiến độ tổng quát, 10s là cấu hình tiết kiệm tài nguyên hợp lý. Nếu phải xác định thời điểm vào/ra bến, dừng 5s, rẽ đột ngột, 10s có thể bỏ lỡ. Ví dụ vùng trạm 30m bán kính, xe qua tâm ở 40km/h trong 5,4s; lấy mẫu 10s với pha ngẫu nhiên xác suất lý tưởng nhận ít nhất 1 mẫu = 54%, chưa tính nhiễu. Tại 20km/h khoảng 10,8s. Với dừng 5s, khả năng bắt mẫu đang đứng yên chỉ 50% ở 10s; 2s tốt hơn. Không phải xác suất đo từ MultiGo, chỉ mô hình toán cho thiết kế.

Đề xuất adaptive sampling: 10s đoạn chạy ổn định, 2–5s khi gần trạm (ngưỡng dự đoán khoảng 150m hoặc tốc độ giới hạn × chu kỳ + biên sai số), đổi hướng/tăng phanh; 30s khi đỗ lâu và có sự kiện đánh thức khi rời bến. Cần GPS/IMU/sự kiện thiết bị để biết gia tốc nhanh; không thể phản ứng tức thì nếu chỉ nhìn mẫu 30s mới. Adaptive sampling là hướng phát triển, **chưa có lịch lấy mẫu thích ứng riêng per-vehicle trong pipeline này**; benchmark fixed intervals cung cấp cơ sở so sánh.

### I – Gia tốc/ra-vào trạm theo tọa độ đã công bố

```powershell
python app.py load-test --scenario hanoi_hcm_all --station-aware --rounds 60 --interval-seconds 2 --step-seconds 2 --port 8081 --output station_demo01 --cloud-ready --hold
```
Đây là chế độ mới: chiếu stop theo variant_id lên polyline, chỉ giữ trạm nằm trong 100m của đường, gộp trạm chiếu cách nhau <20m, thêm hai đầu chuyến. Từng đoạn giữa trạm có profile tam giác hoặc hình thang: tăng tốc 1m/s², tốc độ đỉnh 5–9,5m/s theo lộ trình hoặc thấp hơn nếu đoạn ngắn, phanh 1,25m/s², dừng bến 8s. Xe rẽ khi đến điểm gãy đường. Nếu thiếu trạm phù hợp, chỉ chạy giữa hai đầu đường; không tự chế tên/bến. Đây là mô phỏng chuyển động trên hình dạng lộ trình và vị trí trạm snapshot, không phải vận tốc thực đo, thời gian dừng thực tế hay giờ xuất bến chính thức. Không thay service_day. Benchmark F là kịch bản chuẩn riêng để so sánh công bằng nhiều interval: dừng, tăng/phanh, góc rẽ tổng hợp, không phải mọi quỹ đạo bám chính xác trạm thực.

## 6. Kết quả đã kiểm thử và nhận xét
- 9/9 unittest đạt sau nâng cấp (kiểm tra mất mạng/ACK, phục hồi, đối soát, các bộ lọc, gap, state không hữu hạn, profile động).
- Demo D kiểm thử 3 mẫu × 4.671 xe: 14.013/14.013 đã lưu SQLite, đồng bộ vào kho giả lập; EKF 2 process xuất 14.013/14.013, chạy lại không tăng checkpoint. Có log và cloud_example.json.
- Demo H 360 mẫu × 4.671 xe: 1.681.560/1.681.560 mẫu, 0 duplicate, p95 ACK 266,8ms, 107,11s, ~15.700 mẫu/s, SQLite 101,53 MiB (không bật cloud-ready trong benchmark này). Đây là ingest + SQLite + xử lý CV gốc, chưa cộng thời gian truyền B2.
- Demo I trạm thực chiếu lên đường: 12 mẫu × 4.671 xe = 56.052 mẫu, 2,45s khi chạy không chờ. Log/JSON kèm theo.
- Benchmark F (4.671 xe, 180s, 10s: 88.749 mẫu): CV gốc 0,9434s RMSE 37,24m toàn bộ; bản vector CV 0,0563s RMSE 41,40m; CA 0,0655s RMSE 118,43m; EKF 0,1109s RMSE 42,37m; Moving Average 0,0353s RMSE 68,40m; giữ vị trí cuối 0,0093s RMSE 37,54m; GPS thô 21,27m chỉ trên mẫu có GPS. CV gốc nhỉnh hơn giữ vị trí cuối rất ít ở 10s trong kịch bản này; CA kém do dự đoán gia tốc qua khoảng mất GPS và rẽ, chưa hiệu chỉnh. Không có lý do khoa học để tuyên bố EKF/CA luôn hơn. Ở 1s CV vector tốt nhất trong nhóm cho toàn bộ mẫu; 5s giữ vị trí cuối tốt nhất, 30s ngoại suy đơn giản tốt nhất. Hãy chọn theo SLA, điều kiện nhiễu, thời gian mất GPS và benchmark hiện trường.
- Stress G 1,2 triệu xe × 3 mẫu: 3,6 triệu mẫu, chia 50.000 xe/shard, CV vector. Kết quả trong scale.csv, wall-time 1/2/4 process ~4,79/1,57/1,47s; không chạy online cả 1,2 triệu xe, không tính I/O; với cloud thật cần đo toàn hệ thống. Cấu hình nhiều process nhỏ của EKF F 1/2/4 mất ~0,114/0,184/0,147s do chi phí IPC. Nhiều lõi có lợi ở tải đủ lớn nhưng không phải lúc nào cũng nhanh hơn.

## 7. Ôn vấn đáp (từ các câu hỏi 20h40 trở đi)

| Câu hỏi thầy | Trả lời ngắn gọn |
|---|---|
| Vì sao Kalman? | KF dự đoán trạng thái rồi hiệu chỉnh GPS, có vận tốc và uncertainty; hỗ trợ mất GPS, O(1) state/mẫu trên xe. So sánh thực nghiệm, không luôn giảm sai số. |
| Công thức Predict/Update? | x̂=x+vΔt; x_mới=x̂+K(z−x̂), cập nhật vận tốc và hiệp phương sai; hệ số ma trận tổng quát K=P⁻Hᵀ(HP⁻Hᵀ+R)⁻¹. |
| Q/R/K/P là gì? | Q nhiễu mô hình; R nhiễu phép đo; P bất định ước lượng; K cân bằng tin phép đo và dự đoán. R gốc 135² microđộ² (~15 m sigma/trục), Q gốc 0,65² trong hệ tọa độ microđộ/s², không phải m/s². |
| Vận tốc Kalman lấy bao nhiêu? | Gốc khởi tạo v=0, tự cập nhật từ innovation; p11=30² là variance, không phải 30 km/h. Vận tốc state gốc microđộ/s, dashboard km/h từ Haversine hai điểm có quan sát. |
| Vận tốc trung bình? | Tổng quãng đường/tổng thời gian, không chỉ bình quân số học tốc độ mẫu. Snapshot 309 lộ trình HCM tổng đường/tổng giờ 22,68 km/h, trung vị 21,84; 61-68 bất thường → dynamic cap, chưa xác nhận vận tốc thực. |
| Mất GPS? | KF Predict giữ vận tốc gần nhất hoặc CA/EKF trạng thái động; dự đoán sai khi đổi hướng, uncertainty tăng. Chưa khởi tạo thì null. Mất Internet vẫn ghi SQLite. |
| Sai số mô hình CV khi xe có a? | e=½|a|Δt² nếu v ban đầu chính xác, chưa update GPS, a không đổi. 1m/s² & 10s → 50m. CA dự đoán x=x0+vΔt+½aΔt²; CA cũng có sai nếu gia tốc đổi. |
| Variants? | CV-KF tuyến tính [p,v]; CA-KF [p,v,a]; EKF hướng/rẽ [x,y,v,θ,ω] phi tuyến + Jacobian. UKF sigma points, Adaptive KF tự chỉnh Q/R, IMM nhiều mô hình, EnKF ensemble, Robust chống outlier là hướng khác chưa code. |
| Vì sao không Moving Average? | MA/Median/EMA dễ và nhanh nhưng gây trễ khi xe chạy, không tự dự đoán. Ngoại suy có thể hữu ích. Dùng RMSE có/mất GPS, coverage và thời gian thực thi để chọn. |
| Sampling so với Kalman? | Sampling kiểm soát thời điểm lấy mẫu, Kalman xử lý trạng thái. Có thể kết hợp adaptive sampling; Particle Filter là thuật toán khác, nhiều hạt tốn bộ nhớ/tính toán hơn. |
| Vì sao 10s? Có tối ưu không? | Không mặc định tối ưu; xe 20km/h đi 55,6m/10s, 40km/h 111,1m; snapshot trạm P10 192m, trung vị 375m. 10s tiết kiệm dữ liệu so với 1s nhưng có thể bỏ lỡ dừng/rẽ; 2–5s quanh trạm. |
| RAM Kalman với 2432 xe? | Gốc trước đó đo tracemalloc ~1,62 MB cho object Track/Axis/tuple/dict, chỉ state; 80B/xe nếu 10 float64 thuần. V3 NumPy state báo trong CSV; O(N), RAM state không tăng 10 lần khi lấy mẫu 1s. |
| SQLite chứa hết được không? | Lượng dữ liệu phụ thuộc kích thước trang/file, comitted rows/index/WAL/queue/disk. Giới hạn lý thuyết tối đa ~281 TB theo sqlite.org/limits.html với trang 65536 byte, không phải khả năng máy demo. SQLite 1 writer mỗi file; chia theo giờ, batch transaction; lớn dùng DB phân tán. |
| 1s tốn bao nhiêu? | 2.432 xe × 57.600s = 140.083.200 mẫu/16h ~28,02 GB với 200B/mẫu; 10s = 14.008.320 ~2,8 GB. 4.671 xe tương ứng 53,81 GB và 5,38 GB. Chưa tính index/queue. |
| B2 và SQLite? | SQLite chạy cục bộ/đệm offline; B2 lưu object gzip, không query SQL. Worker compute thật trên VM đọc raw B2 rồi tính toán, giữ kết quả processed/. |
| Chống trùng? | Sample key run_id+vehicle_id+seq; cloud pending/range/object key/hash/HEAD/checkpoint, transaction. Compute state theo xe và pending commit trước khi publish. |
| Nhiều lõi có tối ưu? | Thread HTTP là I/O, CPU-bound dùng vector hóa/multi-process theo vehicle; kiểm thử IPC và CPU quota. 1,2M/10s 120k mẫu/s, không kết luận throughput cloud từ CPU-only. |
| Chạy cloud thật chưa? | Đã hiện thực CPU worker có local store và S3 B2, test mock thành công; chưa chạy VM thật vì chưa có VM/quyền kết nối. Cần triển khai theo hướng dẫn mục 3. |
| Đây GPS thực hay mô phỏng? | Catalog/route/stops snapshot khôi phục, GPS và lịch chuyển động giả lập. Không thu trực tiếp thiết bị MultiGo/xe thật; sai số so với ground truth mô phỏng. |
| Tại sao đồng bộ 10s? | Chu kỳ polling khác với sampling; dữ liệu mới có thể chờ poll và thời gian truyền. Không đảm bảo độ trễ tuyệt đối 10s. Khi backlog lớn, gửi tiếp ngay theo thiết kế. |
| Tắt máy thì sao? | Raw đã sync còn trên B2; cloud worker VM có thể tiếp tục xử lý raw, nhưng không có mẫu mới nếu máy nguồn sinh GPS đã tắt. |
