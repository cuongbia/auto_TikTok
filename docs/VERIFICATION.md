# Kiểm chứng bản 0.2.0

Ngày báo cáo: 16/12/2026.

| Kiểm tra | Kết quả |
| --- | --- |
| unittest logic + Chromium + cập nhật/khôi phục bằng mô phỏng | 71 kiểm tra, tất cả qua |
| Qt 6 màn hình, sáng/tối, tìm kiếm, chọn nhiều, lưu cấu hình | Qua |
| Qt tỷ lệ hiển thị 125% và cửa sổ 1000 x 680 | Qua kiểm tra tự động và đã xem ảnh chụp |
| EXE PyInstaller mở đủ 6 màn hình rồi đóng | Qua; không chạy tác vụ thật |
| GPM v3 thực tế tại 127.0.0.1:19995 | Đọc 213 profile, chi tiết có raw_proxy |
| Nút đồng bộ GPM trong UI, chạy nền | Đọc 213 profile, không báo lỗi |
| GPM Global thực tế tại cổng 9495 | Chưa kết nối được |
| Tạo, đổi tên, xóa, gán proxy qua GPM | Kiểm tra hợp đồng request bằng mô phỏng; chưa ghi lên profile thật |
| API Hotmail/Webmail | Kiểm tra payload, lỗi, lọc thư cũ và OTP bằng mô phỏng; chưa dùng API key thật |
| Xoay proxy | Kiểm tra thứ tự xoay/chờ/mở, phản hồi lỗi và khóa bằng mô phỏng; chưa gọi link xoay thật |
| Đăng nhập/tim/bình luận/đăng bài TikTok thật | Chưa chạy |
| Đăng ảnh/bộ ảnh | Có luồng xử lý và kiểm tra HTML mô phỏng; phụ thuộc giao diện TikTok có ô tải ảnh |
| UX/UI Agent Skills web gates | Chưa chạy; chưa cài đủ kit do hạn chế mạng; UI là Qt native |
| GitHub Releases, checksum, ZIP path, bảo toàn data, rollback | Qua kiểm tra mô phỏng |
| Tiếp tục job sau cập nhật, bỏ qua bước hoàn tất, số video còn lại | Qua kiểm tra mô phỏng |
| Bộ cập nhật EXE thật, thay runtime, khởi động lại, tiếp tục và rollback | Qua cả hai tình huống cài thành công và bản mới không mở được; dùng dữ liệu giả, không chạy GPM/TikTok |
| Push lên repository/GitHub Release thật | Đã phát hành v0.2.0 tại cuongbia/auto_TikTok; workflow 49701479504 thành công toàn bộ |
| Kiểm tra phiên bản bằng client thật với GitHub công khai | Nhận v0.2.0 khi so với 0.1.0; trả đang mới nhất khi so với 0.2.0 |
| Tải gói công khai bằng chính client cập nhật | Thành công: 114.243.627 byte, SHA-256 khớp digest GitHub; 2c37b083d0184cddfdcd76aaa5bb824d1447780b8cc755bf0344113169566cab |

Các giới hạn trên được giữ rõ ràng để không coi kiểm tra mô phỏng là bằng chứng đã đăng thành công trên nền tảng thật. Mã nguồn, dữ liệu và bản đóng gói của app tham khảo không bị chỉnh sửa.
