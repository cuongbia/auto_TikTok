# Cập nhật online từ phiên bản 0.2.0

## Người sử dụng

Trong **Cài đặt > Cập nhật online**, nhập repository theo dạng `tai-khoan/auto_TikTok`, lưu cài đặt, bấm **Kiểm tra phiên bản**. Repository công khai không cần token. Khi có bản mới, app hiện thông báo và bật **Cập nhật và tiếp tục**. Mặc định tự kiểm tra sau khi mở và mỗi 6 giờ; có thể tắt.

Bản 0.1.0 chưa có bộ cập nhật nên cần giải nén bản 0.2.0 đầy đủ lần đầu. Giữ thư mục dữ liệu hiện tại; nếu dùng thư mục riêng, mở bằng `--data-dir`. Sau đó các bản tiếp theo cập nhật từ trong app.

App chỉ chấp nhận release ổn định có tag `vX.Y.Z` và gói `auto_TikTok-X.Y.Z-windows.zip`. SHA-256 lấy từ GitHub asset digest hoặc file `SHA256SUMS` cùng release. Tải thiếu/sai hash không thay chương trình.

## Khi đang chạy tài khoản

1. Tải và xác minh gói mới trong lúc lượt hiện tại vẫn chạy.
2. Ngừng nhận tài khoản tiếp theo; lưu hàng đợi và cấu hình của chính lượt đó.
3. Đăng nhập được hoàn tất trước điểm dừng. Phần xem/tương tác dừng giữa hai video và lưu số đã xem, tổng mục tiêu và các câu bình luận đã dùng. Đăng bài đang thực hiện được chờ đến khi có kết quả hoặc hết thời gian xác nhận.
4. Đóng các profile tự động, xác nhận CDP đã dừng, rồi giải phóng khóa tương ứng. Profile thủ công/CAPTCHA vẫn được giữ để người dùng xử lý; các tác vụ đó không tự chạy lại.
5. Đóng app, bộ cập nhật riêng thay EXE và toàn bộ `_internal` bằng gói mới. Các đường dẫn dữ liệu không được chấp nhận trong gói cập nhật.
6. Mở app mới, kiểm tra khởi động qua nonce và phiên bản. Chỉ sau khi bộ cập nhật xác nhận commit, app mới tiếp tục hàng đợi và các bước còn thiếu, giữ nguyên ID tác vụ.
7. Nếu bản mới không mở được, khôi phục EXE/runtime cũ, mở lại bản cũ và tiếp tục bằng cùng tiến độ đã lưu.

Lượt đã tạm dừng trước cập nhật vẫn ở trạng thái tạm dừng sau khôi phục. Có thể bấm Tiếp tục. Tài khoản hoàn tất không được xếp lại. Bài đã gửi nhưng chưa rõ kết quả giữ trạng thái chờ xác minh, không tự đăng lại.

Đây là tiếp tục từ điểm lưu nghiệp vụ, không phải giữ nguyên vị trí con trỏ hoặc toàn bộ bộ nhớ của tiến trình Windows cũ. Kết nối trình duyệt được mở lại khi cần. Chức năng này không tự động phát lại các tác vụ đã hủy hoặc tài khoản cần xác minh.

## Phát hành qua GitHub

Repository nguồn và release đều dùng công khai theo yêu cầu. Không đẩy `data`, `scratch`, database, `vault.key`, API key, token hay proxy thật lên GitHub. Gói ZIP chỉ gồm EXE, bộ cập nhật, runtime và tài liệu.

Workflow `.github/workflows/release.yml` dựng bản Windows khi tăng phiên bản trên nhánh main hoặc đẩy tag `vX.Y.Z`: kiểm tra phiên bản mã nguồn, chạy kiểm tra, dựng hai EXE, tạo ZIP + SHA256SUMS, kiểm tra mở EXE, rồi tạo GitHub Release. Không ghi đè bản đã phát hành; mỗi bản mới cần tăng phiên bản.

Workflow ghi tên repository đang build vào `autotik/release_config.py`, vì vậy bản phát hành đó có sẵn địa chỉ kiểm tra cập nhật. Bản build cục bộ khi chưa có repository sẽ để trống và cho nhập trong Cài đặt.

Quy trình phát hành tiếp theo:

```powershell
# Tăng __version__ trong autotik/__init__.py trước.
git add autotik main.py update_helper.py tools tests docs README.md Build.bat .github .gitignore requirements.txt
git commit -m "Release next version"
git tag v0.3.0
git push origin main --tags
```

Tag trong ví dụ phải được thay bằng phiên bản thực tế. Repo cần cho phép GitHub Actions ghi Releases. App dùng tải HTTPS và checksum từ chính repository đã chọn; chưa dùng ký mã Windows Authenticode hoặc chữ ký release độc lập.

## Phạm vi kiểm chứng

Đã kiểm tra phát hiện phiên bản mới/cũ, checksum, request riêng tư, archive bất hợp lệ, thay runtime, bảo toàn dữ liệu, rollback và tiến độ qua khởi động lại bằng mô phỏng. Các trường hợp tiếp tục giữ ID tác vụ, bỏ qua bước đăng nhập/đăng bài đã hoàn tất và xem đúng số video còn lại có kiểm tra riêng.

Phát hành thật qua GitHub cần tài khoản GitHub đã kết nối. Không thể coi việc chuẩn bị workflow hoặc commit cục bộ là đã đẩy lên GitHub.
