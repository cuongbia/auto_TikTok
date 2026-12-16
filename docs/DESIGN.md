# Hướng thiết kế auto_TikTok

Domain: công cụ vận hành desktop.

Audience & tone: người quản lý nhiều tài khoản; tiếng Việt ngắn, cụ thể.

Mood: rõ ràng, chính xác.

Motion depth: phản hồi trạng thái nhẹ; không thêm hiệu ứng chuyển cảnh.

Layout family: thanh điều hướng cố định, tiêu đề và thao tác theo màn hình; bảng tài khoản có cuộn ngang; form cấu hình có cuộn dọc.

Reference anchor: Fluent desktop và các nguyên tắc Codex AGENTS.md tại https://github.com/plugin87/ux-ui-agent-skills.

Token chung nằm trong `autotik/theme.py`. Chủ đề sáng/tối dùng cùng cấu trúc và màu theo ý nghĩa: hành động chính, thao tác xóa/dừng, chữ, viền, chọn, focus. Native palette cũng được đồng bộ để checkbox và mũi tên còn nhìn thấy trong chủ đề tối.

Điều hướng, lọc, chọn nhiều dòng và lưu cài đặt được kiểm tra với Qt. Các màn hình form cuộn dọc để không che nút ở cửa sổ nhỏ. Bảng dùng cuộn ngang cho toàn bộ cột dữ liệu. Nút thao tác có tooltip; trường quan trọng có nhãn và ô mật khẩu được che.

Đã đọc hướng dẫn AGENTS.md của kit. Cài kit qua mạng trong môi trường thực thi bị chặn, nên chưa chạy script token/contrast/web-gate của kit. Không quy đổi kiểm tra Qt thành kết quả web gate hoặc tuyên bố đạt WCAG.

Ảnh kiểm tra do `tools/verify_ui.py` tạo trong `scratch/ui_review`, dùng dữ liệu giả và có cả hai chủ đề. Chúng là bằng chứng kiểm tra giao diện, không phải tài khoản thật.
