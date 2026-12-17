# Kiểm chứng bản 0.4.6

215 kiểm tra đã qua: 55 core, 56 profile, 30 UI, 5 hàng đợi, 10 lifecycle/process, 8 nhận diện và chuyển dữ liệu proxy, 51 browser/reference/update. Kiểm tra cùng gateway nhưng khác username hoặc password chạy đồng thời: 9 profile thuộc 3 cấu hình xác thực đạt 3 đồng thời, không trùng khóa cùng cấu hình và chạy đủ cả 9 profile. Host/port được chuẩn hóa, username/password giữ nguyên chữ hoa/thường. Khóa nội bộ không chứa thông tin xác thực dạng rõ.

Kiểm tra kho giữ nhiều biến thể xác thực qua khởi động lại, không ghi đè biến thể link xoay, phục hồi dòng đã bị kho cũ ghi đè từ dữ liệu tài khoản, chuyển đúng khóa đang giữ sang cấu hình có chủ sở hữu xác định, và giữ an toàn khóa cũ chưa xác định được thông tin. UI hiển thị lựa chọn riêng theo username/mã cấu hình, không đưa mật khẩu vào nhãn.

## Lịch sử 0.4.5

205 kiểm tra đã qua: 55 core, 56 profile, 29 UI, 4 hàng đợi/vòng đời, 10 đóng trình duyệt/tiến trình, 51 browser/reference/update. Hàng đợi mô phỏng 100 profile với 20 luồng và 9 proxy độc lập chạy đủ hai lượt, đạt đỉnh 9 đồng thời, không trùng proxy, không sót profile hoặc khóa sau mỗi lượt. Kiểm tra lỗi khởi tạo riêng tài khoản không hủy hàng đợi; lỗi đóng tạm thời tự thử lại rồi tiếp tục profile chờ; khi chưa xác nhận đóng, hàng đợi chờ chứ không bị bỏ. Lỗi kiểm tra ban đầu vẫn đóng phiên đã nhận từ lượt trước trước khi trả proxy.

Kiểm tra Chrome thật cục bộ (profile thử riêng, không tài khoản TikTok thật): đóng qua CDP và xác nhận PID gốc đã thoát, kể cả khi kiểm tra TCP trả timeout. Kiểm tra PID được dùng lại, lỗi quyền đọc tiến trình, lưu thông tin tiến trình qua khởi động lại, thiếu địa chỉ CDP lúc khởi tạo, và checkpoint chờ đóng trước cập nhật. Kiểm tra chọn 3 tài khoản rồi lọc còn 1 dòng vẫn giữ đủ 3 tài khoản trong danh sách chạy.

Chưa xác minh lượt chạy TikTok thật với 9 proxy của người dùng. Phiên mở thủ công đang sống vẫn giữ tài nguyên cho tới khi đóng; kết quả OTP/CAPTCHA hoặc bài gửi chưa xác nhận vẫn cần xem lại trong Lịch sử.

## Lịch sử 0.4.4

Ngày 17/12/2026: 181 kiểm tra đã qua (52 profile, 27 UI, 102 core/browser/reference/update). Kiểm tra gỡ đồng thời khóa profile/proxy mất phiên; CDP không rõ chỉ được gỡ sau xác nhận; CDP còn mở và worker đang chạy vẫn được giữ. Kiểm tra phiên hoặc nhóm khóa vừa thay đổi không bị gỡ bởi kết quả kiểm tra cũ. Lượt chạy đã dừng giữ checkpoint và bài đã gửi, giải phóng giữ chỗ nội dung chưa gửi. UI chặn gỡ khóa khi đang chạy, kiểm tra lại sau hộp xác nhận và hoãn tự tiếp tục khi đang xử lý.

## Lịch sử 0.4.3

Toàn bộ 168 kiểm tra đã qua: 44 profile, 22 UI và 102 core/browser/reference/update.

Ngày 17/12/2026: kiểm tra 100 yêu cầu có profile đã mất trên GPM hoàn tất với đúng một lần đọc danh sách, không gọi đóng/xóa lại. API ngoại tuyến chỉ được thử kết nối một lần mỗi cấu hình trong một lượt; yêu cầu giữ lại để thử sau. Profile đã mất không bị giữ xóa treo bởi CDP không xác định, nhưng khóa phiên chưa chắc chắn vẫn được bảo toàn cho bộ theo dõi. Kiểm tra tiến độ từng profile trùng tên bằng ID, nhãn `2/100`, loading kết thúc sau đối chiếu và nhãn dọn video riêng.

## Lịch sử 0.4.2

Ngày 17/12/2026: 161 kiểm tra đã qua (51 core, 19 UI, 91 browser/profile/reference/update). Đã kiểm tra API key che ký tự, lưu mã hóa và đọc lại; kiểm tra mail dùng key vừa nhập; OTP thiếu key có hướng dẫn cụ thể. UI kiểm tra spinner hoạt động, ngăn bấm lặp, mở lại giao diện sau thành công/lỗi, giữ nút Dừng khi xóa trong lúc chạy. Kiểm tra đóng Chrome đổi nút Đóng thành Mở và giải phóng khóa khi xác nhận; timeout mạng vẫn giữ phiên. Chưa xác minh hộp thư thật trên máy khác.

## Lịch sử 0.4.1

Ngày 17/12/2026: toàn bộ 149 kiểm tra hồi quy đã qua. Kiểm thử Chrome cục bộ với `--force-device-scale-factor=0.7` và CDP xác nhận devicePixelRatio ≈ 0.7, cửa sổ ở trạng thái normal, kích thước 900×720 DIP. Chưa xác nhận hiển thị trên máy GPM Global v1 bị lỗi. Các kết quả của bản 0.4.0 bên dưới được giữ làm lịch sử kiểm chứng.

Ngày báo cáo: 16/12/2026.

| Kiểm tra | Kết quả |
| --- | --- |
| Logic, trình duyệt mô phỏng, UI, cập nhật và quản lý profile | 145 kiểm tra đã qua |
| Đăng nhập Email → OTP tách ô → Next → hồ sơ | Qua Chromium với HTML cục bộ; giữ số 0 đầu mã |
| Studio iframe, caption giữ nguyên, Post/Đăng ngay, xác nhận kết quả mới | Qua Chromium với HTML cục bộ; không coi popup cũ là thành công |
| Trình duyệt kiểm thử | Proxy chỉ tới loopback để chặn kết nối nền ra ngoài; trang kiểm thử được phục vụ bởi Playwright routes |
| Giữ 60 giây sau đăng, tiếp tục sau cập nhật, không đăng lại | Qua kiểm tra checkpoint và tiếp tục |
| Xóa video đã đăng | Qua kiểm tra xác nhận, chờ đủ thời gian, file dùng chung, file bị thay, khởi động lại; giữ ảnh và văn bản |
| Xóa dòng Cần khôi phục | Một xác nhận, xóa dòng ngay; không gọi khôi phục; GPM lỗi thì lưu yêu cầu nền |
| Xóa khi đang tạo profile hoặc chạy tác vụ | Dừng riêng tài khoản; đợi thao tác đang chạy rồi dọn profile vừa tạo |
| Xóa profile chưa liên kết trên GPM thật | Tạo hai profile thử trùng tên rồi xóa cả hai không cần khôi phục; trước/sau đều 82 profile |
| CDP trên tám Chrome core tương thích GPM thật | Qua, dùng lại context/tab gốc; profile trước/sau đều 72 |
| Chrome core 129 | GPM cũ nhận mã API 129.0.6533.73 thay cho mã trên ổ 129.0.6668.59; quy tắc giới hạn theo SHA-256 executable |
| EXE, cập nhật và hoàn tác | Mở đủ năm trang; cài đặt, khởi động lại/tiếp tục và rollback trên bản sao riêng đều qua; giữ dữ liệu |
| TikTok thật và GPM Global | Chưa kiểm chứng thực tế |

Nguồn app tham khảo chỉ được đọc để đối chiếu. Không chỉnh sửa GPM; không tác động profile người dùng trong phép thử. Không gửi OTP hoặc đăng bài bằng tài khoản TikTok thật. API key và dữ liệu tài khoản không được đưa vào mã nguồn/bản phát hành công khai.
