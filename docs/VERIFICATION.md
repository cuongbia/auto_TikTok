# Kiểm chứng bản 0.3.0

Ngày báo cáo: 16/12/2026.

| Kiểm tra | Kết quả |
| --- | --- |
| unittest logic, trình duyệt mô phỏng, quản lý profile, UI và cập nhật | 93 kiểm tra, tất cả qua |
| Qt năm trang, sáng/tối, tìm kiếm, chọn nhiều và lưu cấu hình | Qua; ảnh trong scratch/ui_review |
| Menu chuột phải và Mở/Đóng từng dòng | Qua kiểm tra chọn nhóm và dòng riêng |
| Nhập kèm tạo profile, xóa GPM trước app, giữ tài khoản khi xóa lỗi | Qua mô phỏng |
| Phát hiện tự đóng trình duyệt, bảo vệ khóa tác vụ đang chạy | Qua mô phỏng; timeout không giải phóng khóa |
| Chrome core của GPM cũ trên máy | Đọc được 13 bản Chrome đã cài từ executable |
| Proxy GPM không chứa link xoay | Qua kiểm tra payload |
| API key riêng | Cấp qua file mã hóa, ẩn khỏi Cài đặt và loại khỏi gói công khai |
| API Hotmail/Webmail, xoay proxy | Qua mô phỏng; không gửi API key hoặc link xoay thật để thử |
| Tạo/xóa/sửa profile GPM thật | Không thực hiện để thử nghiệm |
| GPM Global thực tế và thao tác TikTok thật | Chưa kiểm chứng |
| Cập nhật, checksum, rollback, khôi phục tiến độ | Qua kiểm tra mô phỏng; kết quả EXE ghi riêng trong release_manifest.json |
| EXE 0.3.0 mở đủ năm trang | Qua kiểm tra khởi động, không tác động tài khoản thật |
| Cập nhật EXE thật trong thư mục thử, khởi động lại và rollback | Qua cả hai tình huống, giữ dữ liệu và yêu cầu tiếp tục |
| GitHub Actions và phát hành v0.3.0 | Thành công; workflow 49746397722 |
| Bộ cập nhật nhận và tải bản công khai | Nhận 0.3.0 từ 0.2.0; tải 114.261.118 byte, SHA-256 khớp GitHub |

Kiểm tra trình duyệt dùng HTML mô phỏng. Không coi kết quả này là bằng chứng đăng nhập, tương tác hay đăng bài thành công trên TikTok thật. Dữ liệu và app tham khảo không bị sửa.
