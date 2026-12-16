# Đối chiếu quy trình với app tham khảo

Nguồn tham khảo chỉ được đọc: `D:\Full_Bot\bottest\AutonuoiTikTok - Copy`.

| Phần | App tham khảo | auto_TikTok 0.4.0 |
| --- | --- | --- |
| CDP | `core/cdp_connection.py`: chờ context hiện có, đọc browser WebSocket, giữ defaults GPM | `autotik/browser.py`: cùng luồng, có dừng/tạm dừng, dùng lại context và tab hiện có |
| Đăng nhập | `actions/login.py`: email/mật khẩu, chọn Email trong popup xác minh | `autotik/auth.py`: cùng thứ tự, không dùng ID quản lý làm tên đăng nhập |
| OTP | Mốc thư trước gửi đăng nhập/chọn Email, chờ 15s rồi lấy mã mới, nhập và bấm Tiếp/Next | Dùng provider Webmail/Hotmail đã cấu hình, giữ số 0 đầu mã, hỗ trợ ô đơn hoặc nhiều ô, không ghi mã vào nhật ký |
| Sau đăng nhập | Chờ ngẫu nhiên 30–60s, vào `/profile`, lấy username và chỉ số | Cùng luồng; cập nhật ID vào tài khoản, đọc chỉ số trên trang hồ sơ |
| Studio | Upload URL tiếng Việt, chờ tối đa 35s, tìm file input ở trang/iframe và CDP fallback | `autotik/publishing.py`: cùng luồng, CDP hỗ trợ file lớn trên trang chính |
| Caption | Selection API và sự kiện input của editor | Điền nguyên caption/hashtag theo yêu cầu; không tự thêm Bài Đăng Số hoặc viết lại bằng AI |
| Đăng bài | Nút Post chính, xử lý popup Đăng ngay và Hủy khi hỏi thoát, chờ trang quản lý | Cùng các bước; chỉ gửi lần đầu một lần và xác nhận Đăng ngay một lần, tiếp tục chờ kết quả rõ ràng |
| Sau đăng | Chờ 60s, xóa video, đóng profile | Cùng thứ tự với file đã xác nhận; có hàng đợi dọn bền vững và chờ tài khoản khác dùng xong file chung |
| Cập nhật giữa chừng | Cơ chế riêng của auto_TikTok | Lưu bước đã đăng và số giây còn lại; tiếp tục đếm sau cập nhật, không gửi lại bài |
| Profile do app đã mở | Kết nối lại profile đang mở | Chuyển quyền phiên thủ công của app sang job; đăng nhập dùng CDP có sẵn. Với đăng/tương tác, đóng phiên đó trước khi xoay proxy và mở lại |

Các bảo vệ giữ nguyên: không tự giải CAPTCHA; không tạo context mới khi context GPM chưa sẵn sàng; không đoán đăng thành công chỉ vì đã click Đăng ngay hoặc nút Đăng biến mất. Video chỉ được xóa khi có xác nhận xuất bản, hết thời gian chờ, không còn lượt dùng file và nội dung file chưa thay đổi. Ảnh và file văn bản đi kèm không bị xóa theo tùy chọn xóa video.

API key từ mã nguồn app tham khảo không được sao chép vào mã nguồn hay bản phát hành công khai. auto_TikTok dùng cấu hình riêng đã mã hóa trên máy.

Kiểm chứng: popup Email/OTP/Next, iframe/Đăng ngay và caption được chạy bằng Chromium với HTML mô phỏng; kết nối context/tab trên cả tám core tương thích được kiểm tra bằng profile GPM thử riêng. Chưa dùng tài khoản TikTok thật để gửi OTP hoặc đăng video.

Xóa tài khoản: chỉ hỏi Có/Không một lần, bỏ dòng và journal lỗi ngay. Yêu cầu xóa GPM được lưu riêng, chờ tác vụ/tạo profile đang chạy dừng rồi dọn cả những profile trùng tên chưa liên kết. Không cần khôi phục trước khi xóa. Kiểm chứng GPM thật đã tạo và xóa hai profile thử trùng tên chưa liên kết; số profile trước/sau đều 82.
