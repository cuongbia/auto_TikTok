# auto_TikTok

Phiên bản 0.2.0 bổ sung kiểm tra GitHub Releases, cập nhật từ app và tiếp tục lượt chạy từ điểm đã lưu. Hướng dẫn: `docs/ONLINE_UPDATE.md`. Bản EXE cần giữ cả `auto_TikTok_updater.exe` và thư mục `_internal` cạnh app.

Repository công khai: https://github.com/cuongbia/auto_TikTok

Tải bản Windows mới nhất: https://github.com/cuongbia/auto_TikTok/releases/latest

Ứng dụng Windows riêng: Python 3.11+, PySide6, Playwright, SQLite. Mã nguồn được triển khai trong dự án NuoiNickTik; không chỉnh sửa app tham khảo.

## Mở app

- Bản đóng gói: mở `dist/auto_TikTok/auto_TikTok.exe`. Giữ thư mục `_internal` cạnh EXE.
- Mã nguồn: mở `Run.bat`, hoặc `python main.py` sau khi cài `python -m pip install -r requirements.txt`.
- Đóng gói lại: `Build.bat` (cần PyInstaller).

App điều khiển Chrome của GPM qua CDP, không cần tải thêm Chromium của Playwright khi sử dụng bình thường.

## Thiết lập lần đầu

1. Vào **Cài đặt**, chọn GPMLogin.exe/GPMLoginGlobal.exe, nhập Local API và API key 1Mail. Cổng GPM thường dùng: 19995; Global: 9495. Cấu hình theo cổng thực tế của máy.
2. Chọn số luồng, bấm **Lưu cài đặt**, rồi **Kiểm tra kết nối GPM**.
3. Vào **Tài khoản**, bấm **Nhập tài khoản**. Mỗi dòng một tài khoản:

   ```text
   id|mail|mk
   id|hotmail|mkhotmail|mk
   ```

   `id` là mã quản lý. Trường email thứ hai được dùng để đăng nhập TikTok. Với định dạng 4 trường, `mkhotmail` dùng đọc mail; `mk` cuối cùng dùng đăng nhập TikTok.

4. Tạo profile cho các tài khoản chưa có profile, hoặc đồng bộ GPM rồi chọn từng tài khoản để gắn profile có sẵn. Nếu GPM trống hoàn toàn, nhập phiên bản Chrome core đã cài trong Cài đặt.
5. Vào **Profile và Proxy**, nhập proxy:

   ```text
   IP:Port:tk:mk|https://nha-cung-cap/link-xoay
   ```

   Chọn tài khoản trên bảng, bấm **Gán cho tài khoản đã chọn**. Có thể chọn một proxy cụ thể hoặc gán lần lượt toàn bộ kho. Với tài khoản đã có profile, app cập nhật và đọc lại proxy từ GPM trước khi lưu gán thành công.
6. Cài thư mục ảnh/video, loại bài, caption, hashtag tại **Nội dung đăng**. **Thư mục riêng** trên trang Tài khoản ghi đè thư mục chung cho các tài khoản được chọn.
7. Cấu hình video xem, thời gian xem, tỷ lệ tim và bình luận tại **Quy trình**. Mẫu bình luận để trống thì không gửi bình luận.

## Đăng nhập

- **Tự động**: kiểm tra phiên có sẵn; nếu cần thì điền email và mật khẩu TikTok. Trước khi gửi form, lấy mốc thư hiện có; chỉ chấp nhận OTP từ thư TikTok mới. Không ghi OTP, mật khẩu hoặc API key vào nhật ký.
- **Thủ công**: mở tab đăng nhập trong profile GPM rồi trả quyền điều khiển cho người dùng. Profile/proxy tiếp tục được giữ. Sau khi đăng nhập xong, chọn tài khoản và bấm **Đóng profile đã chọn** để giải phóng cho lượt tự động.
- CAPTCHA/xác minh chưa xử lý được sẽ giữ profile mở và hiển thị lý do. Sau khi xử lý, đóng profile từ app rồi chạy lại.

### API mail

Webmail dùng `GET /api/messages/[email]/[apikey]`, khi cần dùng `GET /api/message/[message_id]/[apikey]`.

Hotmail dùng `POST /api/hotmail/[apikey]` với form `email`, `password`. Tài khoản Hotmail phải được admin nạp tại https://1mailapi.com/mail. Mốc thư Hotmail được nhận diện bằng thời gian, người gửi, chủ đề, preview và codes. App bỏ qua `code` tổng nếu không tìm thấy thư TikTok mới tương ứng. Các request mail được giãn tối thiểu 1,25 giây trong một tiến trình, không vượt 48 request/phút. Các app khác dùng chung API key vẫn có thể làm máy chủ trả 429; app báo rõ để chạy lại sau.

API TOTP trong tài liệu là loại mã riêng, không được dùng thay OTP email. Hai định dạng nhập hiện tại không chứa TOTP secret nên app chưa có chức năng nhập TOTP.

## Chạy nhiều profile và xoay proxy

- Số luồng là số profile được phép điều khiển đồng thời.
- Profile cùng `host:port` chạy lần lượt kể cả khi tài khoản/mật khẩu proxy khác nhau.
- Các proxy có cùng link xoay cũng dùng chung khóa để tránh xoay ảnh hưởng lẫn nhau.
- App quét hàng chờ để tìm profile rảnh thay vì để một profile bị khóa chặn tất cả profile phía sau.
- Trước mỗi lượt **Đăng bài**, **Tương tác**, **Toàn bộ quy trình**: khóa profile/proxy, xác nhận proxy GPM khớp app, gửi một yêu cầu xoay, đợi ngẫu nhiên 5–10 giây, mở profile rồi chạy.
- Link xoay không được gửi vào `raw_proxy` của GPM. App chỉ gửi `IP:Port:tk:mk`.
- Đăng nhập riêng và lấy thông tin riêng không bắt buộc xoay proxy.
- Khi tạm dừng, profile/proxy đang dùng vẫn được giữ; yêu cầu mạng đã gửi không thể bị thu hồi.
- Nếu không xác nhận được đóng profile hoặc app bị tắt đột ngột, khóa được lưu lại. Đóng profile từ app để giải phóng.
- Không mở/điều khiển cùng profile từ một công cụ khác trong khi auto_TikTok đang chạy. Bộ khóa chỉ điều phối các lượt của app này, không xác minh đầy đủ mọi trình duyệt do công cụ khác đã mở.

## Đăng bài và lịch sử

- Mỗi lượt chọn một video hoặc số ảnh đã cấu hình, ngẫu nhiên trong thư mục trực tiếp (không quét thư mục con).
- Băm SHA-256 theo nội dung file giúp nhận ra video bị đổi tên. Không đăng lại cùng file trên cùng tài khoản. Cho phép/tắt dùng chung file giữa các tài khoản.
- Caption thủ công không qua AI; mẫu caption chọn ngẫu nhiên theo dòng. Biến: `{id}`, `{username}`, `{filename}`. Hashtag được nối cuối, bỏ trùng.
- Trước khi bấm Đăng, app lưu trạng thái `submitted`. Mất mạng sau bước này không tự đăng lại. Khi thấy thông báo thành công rõ ràng, chuyển sang `confirmed`.
- Nếu kết quả chưa rõ, kiểm tra TikTok thực tế rồi vào **Lịch sử > Xử lý bài chưa rõ kết quả**. Chọn tài khoản trước; xác nhận bài đã đăng hoặc cho phép chọn file lại nếu chắc chắn chưa đăng.
- Đăng ảnh yêu cầu giao diện có ô tải ảnh. Nếu profile chỉ có ô tải video, app báo cần kiểm tra hỗ trợ; không tự đổi ảnh thành video.

## Dữ liệu và xuất tài khoản

Mặc định dữ liệu nằm tại `data` cạnh mã nguồn hoặc EXE. Có thể chọn thư mục khác bằng `--data-dir`. Khi nâng cấp, giữ nguyên thư mục này. Dữ liệu mẫu của kiểm tra nằm riêng trong `scratch`, không được nhập vào dữ liệu dùng thật.

Mật khẩu, API key và toàn bộ chuỗi proxy được mã hóa bằng Fernet; khóa gốc được bọc DPAPI khi hệ thống hỗ trợ. Nếu môi trường Windows không có hồ sơ DPAPI, khóa được bảo vệ bằng quyền đọc/ghi chỉ dành cho tài khoản Windows hiện tại và SYSTEM. Cần sao lưu cả cơ sở dữ liệu và `vault.key`; với DPAPI, giải mã vẫn gắn với môi trường Windows ban đầu.

**Xuất dữ liệu** hỗ trợ thứ tự trường và ký tự phân cách tùy chọn, có xem trước. Ví dụ `tk|mk`, `tk|mk|mail`, `tk|mk|id|follower|following|tim`. `tk` là ID quản lý được nhập ban đầu; `id` là username TikTok đã thu thập; `uid` là ID số. File CSV dùng nguyên ký tự phân cách anh nhập, không tự đổi sang dấu phẩy.

## Trạng thái kiểm chứng

Đã qua 49 kiểm tra logic/trình duyệt, kiểm tra mở/sử dụng sáu màn hình Qt ở hai chủ đề và tỷ lệ hiển thị 125%, cùng kiểm tra khởi động bản EXE. Đã kết nối GPM v3 thực tế tại máy, đọc 213 profile và đọc chi tiết proxy mẫu; nút đồng bộ trong UI cũng đọc đủ 213 profile. Không tạo/sửa/xóa profile thật trong quá trình kiểm chứng.

Đây chưa phải kiểm chứng đăng nhập, tương tác hay đăng bài thành công trên tài khoản TikTok thật. GPM Global v1 mới được kiểm tra bằng dữ liệu mô phỏng; các thao tác ghi GPM và khả năng đăng ảnh vẫn cần kiểm chứng trên môi trường sử dụng.

Giao diện áp dụng nguyên tắc hệ thống token, trạng thái thao tác và khả năng đọc từ https://github.com/plugin87/ux-ui-agent-skills. Đã đọc hướng dẫn Codex trong AGENTS.md của bộ này. Chưa cài được toàn bộ kit do truy cập mạng của môi trường bị hạn chế; không tuyên bố đã chạy các web gate hoặc đạt WCAG. Bản Qt có kiểm tra riêng và ảnh chụp từng màn hình.

Chạy kiểm tra:

```powershell
python -m unittest discover -s tests -v
$env:QT_QPA_PLATFORM='offscreen'
python tools/verify_ui.py
python main.py --smoke-test --data-dir scratch/smoke
```

Các kiểm tra trình duyệt dùng Chrome tại đường dẫn Windows thông dụng và chặn toàn bộ request bằng HTML mô phỏng, không tác động tài khoản thật.
