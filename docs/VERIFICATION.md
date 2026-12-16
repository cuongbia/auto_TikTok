# Kiểm chứng bản 0.3.1

Ngày báo cáo: 16/12/2026.

| Kiểm tra | Kết quả |
| --- | --- |
| Logic, trình duyệt mô phỏng, UI, cập nhật và quản lý profile | 106 kiểm tra đã qua (104 toàn bộ + hai kiểm tra UI mới) |
| Qt năm trang, hai giao diện, chọn đúng dòng và trạng thái cần khôi phục | Qua |
| GPM cũ thực tế | Kết nối lại được tại 127.0.0.1:19995 sau khi ngừng phiên nền từ thư mục kiểm thử và người dùng mở GPM chính |
| Tạo/xóa profile kiểm thử GPM thật | Thành công, profile kiểm thử được xóa |
| Giả lập mất phản hồi sau khi đã tạo trên GPM thật | App khôi phục đúng ID, chỉ gửi một request tạo, sau đó xóa được cả GPM/app |
| Bảo toàn profile ban đầu | Trước kiểm tra 72, sau dọn kiểm thử vẫn 72 |
| GPM trả lỗi sau thao tác xóa | Chỉ coi đã xóa khi đọc lại không còn ID; kiểm tra mô phỏng |
| GPM báo thành công nhưng chưa xóa | App giữ tài khoản để xử lý tiếp; kiểm tra mô phỏng |
| Nhiều bản GPM cùng chạy | Chặn thao tác với server chưa xác định, không tự mở thêm phiên thứ ba |
| GPM Global và đăng bài TikTok thật | Chưa kiểm chứng thực tế |
| EXE 0.3.1, cập nhật và khôi phục bản cũ | Qua, giữ dữ liệu và yêu cầu tiếp tục |
| Phát hành GitHub v0.3.1 | Thành công, workflow 49750921573; client nhận bản mới từ 0.3.0 |

Chi tiết phiên bản và kết quả phát hành nằm trong release_manifest.json. Không dùng tài khoản hoặc profile người dùng để thực hiện thao tác xóa thử nghiệm. Không chỉnh sửa file chương trình GPM.
