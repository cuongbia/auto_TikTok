# Kiểm chứng bản 0.3.2

Ngày báo cáo: 16/12/2026.

| Kiểm tra | Kết quả |
| --- | --- |
| Logic, trình duyệt mô phỏng, UI, cập nhật và quản lý profile | 115 kiểm tra đã qua: 113 toàn bộ và hai kiểm tra xác nhận thử lại mới |
| Qt năm trang, sáng/tối, chọn đúng dòng, từ chối/xác nhận thử lại | Qua |
| Đối chiếu 13 phiên bản Chrome trên ổ đĩa với API GPM thực tế | 7 mã từ core 107–127 tạo được, 6 mã từ core 129–139 bị API từ chối |
| Mã API của Chrome 129 | 129.0.6668.59 bị từ chối; mã API 129.0.6533.73 tạo thành công |
| Danh sách tương thích sau ánh xạ | 8 core; đã tạo và xóa profile thử cho từng core trên GPM thật |
| Mở Chrome 129 theo mã API đúng, kết nối CDP, đóng và xóa | Thành công |
| Profile kiểm thử | Đã dọn; số profile trước và sau kiểm tra đều 75 |
| Thử lại journal cũ sau khi đối chiếu GPM | Qua kiểm tra với GPM thật, dùng core tương thích và ghi journal mới |
| Không tự gửi lại khi chưa có xác nhận hoặc còn profile trùng tên | Qua kiểm tra mô phỏng |
| Phạm vi quy tắc tương thích | Gắn SHA-256 của đúng GPM executable đã thử; không áp cho executable khác |
| GPM Global và TikTok thật | Chưa kiểm chứng thực tế |

Bản trước kiểm tra một core ngẫu nhiên nên chưa phát hiện các mã core không được Local API nhận. Bản này kiểm tra toàn bộ tập core tương thích và cả trường hợp ánh xạ core 129. Không thay đổi hoặc xóa profile người dùng trong quá trình thử nghiệm. Không chỉnh sửa file chương trình GPM.
