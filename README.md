# auto_TikTok

Phiên bản 0.4.6: nhận diện proxy theo đủ **host, port, username, password**. Cùng host:port nhưng khác username hoặc password có khóa riêng và có thể chạy song song. Proxy giống đủ thông tin xác thực vẫn dùng chung khóa; link xoay chung vẫn được bảo vệ bằng khóa xoay riêng.

Kho proxy lưu được nhiều tài khoản trên cùng gateway, có nhãn username và mã cấu hình để phân biệt, không hiển thị mật khẩu. Khi nâng cấp, app chuyển khóa cũ có đủ thông tin và khôi phục các cấu hình proxy còn lưu trên tài khoản. Nếu một dòng đã bị bản cũ ghi đè trước khi gán vào tài khoản, cần nhập lại danh sách proxy và gán lại để bổ sung dòng đã mất.

Phiên bản 0.4.5: sửa vòng đời profile và bộ điều phối hàng đợi. Luồng tự động đóng Chrome cả khi gặp OTP/CAPTCHA hoặc lỗi cần kiểm tra, xác nhận đóng rồi nhả toàn bộ khóa profile/proxy/link xoay. Khi GPM đóng lỗi, app thử lại và dùng CDP để đóng; hàng đợi được giữ để tự chạy tiếp khi proxy rảnh, không chuyển toàn bộ phần còn lại sang blocked rồi bỏ. Phiên tự động từ lượt trước được thu hồi nền. Profile mở thủ công vẫn giữ để thao tác tay và phải đóng trước khi dùng chung proxy.

Trên Windows, app lưu PID cùng thời điểm tạo tiến trình và kiểm tra tiến trình gốc đã thoát, xử lý cả trường hợp cổng CDP báo timeout sau khi Chrome đã đóng. Nút Chạy hiển thị số tài khoản thực sự được chọn; bảng hiển thị số đã xử lý/tổng, đang chạy, chờ proxy và đang thu hồi. Với 20 luồng và 9 proxy có endpoint/link xoay độc lập, tối đa 9 profile chạy đồng thời rồi tiếp tục các profile còn lại. Sau khi cập nhật từ bản cũ, dùng **Gỡ khóa cũ** một lần nếu còn khóa không có thông tin tiến trình.

Cửa sổ Chrome dùng lại vị trí đã trống giữa các lượt để tránh các lượt sau mở ra ngoài màn hình.

Phiên bản 0.4.4: thêm nút **Gỡ khóa cũ** trên trang Tài khoản. Khi đã đóng các profile, bấm nút và xác nhận để giải phóng khóa profile/proxy của phiên bị mất thông tin hoặc lượt chạy cũ đã dừng. App kiểm tra CDP, giữ phiên xác nhận còn mở, kiểm tra lại phiên trước khi gỡ và giữ checkpoint. Khóa chỉ còn proxy được tự dọn khi không có lượt chạy. Thông báo bị giữ khóa có hướng dẫn dùng nút khôi phục này.

Phiên bản 0.4.3: hiển thị tiến độ xóa dạng `2/100 — tên profile (ID)`, phân biệt đối chiếu, đang xóa, đã xóa và chờ thử lại. Khi danh sách GPM xác nhận profile không còn, yêu cầu xóa được hoàn tất; phiên CDP cũ không giữ yêu cầu xóa treo. Danh sách GPM được dùng chung trong một lượt xử lý cùng cấu hình, tránh đọc lại cho từng dòng đã mất. Dọn video dùng nhãn riêng; loading kết thúc sau mỗi lượt, không giữ khi đang chờ thử lại.

Phiên bản 0.4.2: thêm ô API key 1Mail có che ký tự và nút Kiểm tra mail trong Cài đặt. Trên máy mới, nhập key rồi Lưu cài đặt; key được lưu mã hóa trên máy, không nằm trong bản GitHub. Chọn một tài khoản để kiểm tra khả năng đọc hộp thư trước khi đăng nhập. Nút Mở/Đóng dựa trên phiên trình duyệt; nhận diện Chrome đã tắt trên Windows và dọn phiên/khóa proxy sau khi xác nhận. Thêm spinner khi xử lý/xóa/cập nhật, khóa giao diện trong lúc thao tác; khi đang chạy tự động vẫn có nút Dừng lượt chạy.

Phiên bản 0.4.1: sửa cửa sổ Chrome mở quá lớn trên GPM Global v1. Ép scale 70% lúc khởi động và đưa cửa sổ về trạng thái thường, kích thước 900×720 DIP qua CDP. Sau khi cập nhật, dừng profile bằng app rồi mở lại để tham số scale có hiệu lực; phiên Chrome đang mở chỉ được chỉnh kích thước. Nếu core không hỗ trợ chỉnh cửa sổ, app ghi thông báo trong nhật ký.

Phiên bản 0.4.0: chuyển luồng đăng nhập/đăng video theo app tham khảo, giữ nguyên caption, xóa video sau khi xác nhận đăng thành công. Xóa tài khoản chỉ hỏi Có/Không, không yêu cầu khôi phục liên kết. Giao diện gồm Tài khoản, Quy trình, Nội dung đăng, Lịch sử và Cài đặt.

Repository: https://github.com/cuongbia/auto_TikTok

Bản Windows: https://github.com/cuongbia/auto_TikTok/releases/latest

## Mở app

- Bản đóng gói: mở `dist/auto_TikTok/auto_TikTok.exe`. Giữ `_internal` và `auto_TikTok_updater.exe` cạnh EXE.
- Mã nguồn: Python 3.11+, cài `python -m pip install -r requirements.txt`, rồi mở `Run.bat` hoặc `python main.py`.
- Đóng gói: `Build.bat` với PyInstaller. Build trong vùng tạm rồi thay các file chương trình, giữ nguyên thư mục `data` của bản portable.

App kết nối Chrome GPM qua CDP, không cần tải Chromium của Playwright để sử dụng bình thường.

## Thiết lập và nhập tài khoản

1. Vào **Cài đặt**, chọn GPMLogin.exe/GPMLoginGlobal.exe và Local API. Cổng thường dùng: 19995 với bản cũ, 9495 với Global; nhập theo máy thực tế.
2. Chọn số luồng, lưu cài đặt và kiểm tra kết nối GPM.
3. Vào **Tài khoản > Nhập tài khoản**, mỗi dòng một tài khoản:

   ```text
   id|mail|mk
   id|hotmail|mkhotmail|mk
   ```

   Đăng nhập bằng email ở trường thứ hai. Định dạng bốn trường dùng `mkhotmail` đọc thư và `mk` cuối cùng đăng nhập TikTok.

4. Bấm **OK** để lưu và tạo profile GPM tương ứng. Nhập lại email đã có profile giữ liên kết hiện tại. Nếu tạo chưa rõ kết quả, kiểm tra GPM trước khi thử lại để tránh tạo trùng.
5. Chrome core được chọn ngẫu nhiên từ các bản đã cài và tương thích Local API. Cần chỉ đúng đường dẫn GPM. Bản GPM cũ đã kiểm chứng chỉ tạo được với 8 core trong số 13 core trên ổ đĩa; core Chrome 129.0.6668.59 cần gửi mã API 129.0.6533.73. Quy tắc này gắn với SHA-256 của đúng executable GPM đã thử, không áp lên mọi bản GPM. App không lấy phiên bản từ profile cũ.

## Quản lý từ bảng Tài khoản

Mỗi dòng có nút **Mở/Đóng** riêng. Khi đóng trình duyệt bằng tay, app kiểm tra lại kết nối và cập nhật trạng thái sau vài giây. Timeout mạng không được xem là đã đóng. Profile đang chạy tác vụ phải dừng tác vụ trước khi đóng.

Chuột phải trên một dòng hoặc nhóm được chọn để:

- Thêm/đổi proxy.
- Xóa tài khoản và profile sau một xác nhận Có/Không. Dòng biến mất ngay, kể cả “Cần khôi phục”. App tự dọn profile tương ứng trên GPM; khi GPM chưa sẵn sàng, yêu cầu được lưu và tự tiếp tục ở nền sau khi kết nối lại hoặc mở app lại. Không yêu cầu khôi phục liên kết trước khi xóa.
- Chuột phải → **Chạy ngay** → chọn tác vụ. App lưu và chạy cùng tác vụ cho tất cả tài khoản đã tích. Nếu không có ô nào được tích, app dùng nhóm dòng đang chọn khi bấm chuột phải trong nhóm.
- **Chọn tất cả** chọn mọi trang của kết quả lọc. **Chọn trang này** thêm trang hiện tại. **Bỏ chọn** bỏ toàn bộ dấu tích, kể cả dòng ẩn. App lưu số dòng mỗi trang và các cột hiển thị.
- **Danh mục** mở hoặc thu gọn bảng nhóm. Tích nhóm muốn xem. Bỏ tích một nhóm cũng bỏ chọn các tài khoản trong nhóm đó. Chọn tài khoản → chuột phải → **Gom nhóm** để chuyển sang nhóm có sẵn hoặc nhóm mới. Mỗi tài khoản thuộc tối đa một nhóm. Xóa nhóm trả tài khoản về **Chưa phân nhóm**.
- **Sắp xếp** áp dụng cho mọi trang theo Follower hoặc Tim. Số liệu chưa biết nằm cuối. Cột **Ngày tạo TK** dùng ngày TikTok cung cấp khi lấy thông tin, hiển thị theo ngày/tháng/năm trên máy. Dấu gạch ngang nghĩa là chưa có dữ liệu.
- Nếu xác minh chưa hoàn tất sau khi nhập mã, app hiển thị yêu cầu thao tác thủ công. Anh có 120 giây để bấm **Tiếp** trong Chrome. Sau khi nhận diện phiên đăng nhập, app tiếp tục lấy TikTok ID.
- Bộ lọc đăng nhập dựa trên TikTok ID đã lấy được. Phiên thực tế có thể hết hạn. Bộ lọc video và cột **Video hôm nay** dùng các lượt đăng đã xác nhận trong app theo ngày trên máy. Dữ liệu cũ dùng thời gian giữ chỗ vì chưa lưu giờ xác nhận.
- Mở profile, lấy thông tin hoặc đăng nhập tự động.

### Sửa các dòng bị kẹt từ bản cũ

- Chọn dòng rồi chuột phải **Khôi phục liên kết profile**. App tìm profile trùng tên ID quản lý trên GPM; hiển thị ID để xác nhận trước khi gắn. Nếu trùng nhiều profile, chọn đúng ID, app không tự đoán hoặc tự xóa các bản còn lại.
- Nếu GPM chưa có profile tương ứng, chọn **Tạo profile còn thiếu**; không cần nhập lại mật khẩu. App giữ các profile đã gắn.
- Với dòng có lần tạo chưa rõ kết quả, thao tác trên sẽ hỏi xác nhận đối chiếu/thử lại. App đọc danh sách GPM trước: gắn lại nếu tìm được đúng profile, chặn nếu còn kết quả trùng tên chưa rõ, chỉ tạo lại khi không tìm thấy profile tương ứng. Lần tạo mới lưu cả Chrome core đã gửi để chẩn đoán khi lỗi.
- Khi tạo mới, app lưu dấu lần tạo và danh sách ID trước khi gửi request. Nếu GPM báo lỗi sau khi tạo, app đọc lại để tìm ID mới khớp tên, duy nhất và chưa gắn tài khoản khác. Note của GPM được dùng nếu phiên bản hỗ trợ. Không tự gửi lại POST khi chưa rõ kết quả.
- Khi xóa, tác vụ của tài khoản được dừng riêng. App dùng ID đã lưu hoặc tìm các profile trùng tên tương ứng chưa gắn tài khoản khác, đóng rồi xóa khỏi GPM và kiểm tra lại. Lỗi GPM được xử lý bằng hàng đợi nền, không giữ lại dòng tài khoản hay hiện yêu cầu khôi phục. Khôi phục liên kết chỉ dùng khi muốn tiếp tục sử dụng profile cũ.
- Khi có nhiều phiên GPM từ các thư mục khác nhau và chưa xác định được đúng server, app chặn thay đổi profile và yêu cầu kiểm tra lại. Đường dẫn cài GPM không tự đổi server của cổng Local API.

Chuột phải vào dòng đã đánh dấu áp dụng cho nhóm đánh dấu; nhấp vào dòng riêng chưa chọn chỉ áp dụng cho dòng đó. Nút Mở/Đóng luôn áp dụng cho chính dòng chứa nút.

Proxy nhập `IP:Port:tk:mk|https://nha-cung-cap/link-xoay`. GPM chỉ nhận `IP:Port:tk:mk`, link xoay lưu riêng trong app. Một dòng proxy áp dụng chung, nhiều dòng gán lần lượt cho nhóm; đóng profile trước khi đổi proxy.

## Quy trình và nội dung

- Cấu hình xem 5–10 video, thời gian xem, tỷ lệ tim và bình luận tại **Quy trình**. Bình luận để trống thì không gửi bình luận.
- Cài thư mục ảnh/video chung, caption và hashtag tại **Nội dung đăng**. Từ 0.4.10, app không dùng thư mục riêng cũ khi chọn file mới.
- Chọn **Đăng Video**, **Xem Và Tương Tác** hoặc **Đăng Nhập Tự Động** cạnh nút **Chạy** bên dưới bảng. Quy trình áp dụng cho cả nhóm đã chọn trong lượt này. Đăng Video dùng video mà vẫn giữ cấu hình ảnh cho các lượt khác. Khi lượt chạy kết thúc hoặc dừng, ô quy trình trở về trống. Các tài khoản trùng cả proxy và thông tin xác thực hoặc dùng chung link xoay sẽ chạy lần lượt.
- Khi API xoay lỗi hoặc không phản hồi, app ghi cảnh báo và tiếp tục với proxy đã xác minh trên GPM. IP có thể giữ nguyên.
- Trước tương tác/đăng bài: khóa profile và proxy, kiểm tra proxy GPM, xoay rồi chờ ngẫu nhiên 5–10 giây trước khi mở trình duyệt.
- Chọn ngẫu nhiên nội dung trong thư mục trực tiếp. Băm SHA-256 tránh đăng lại nội dung trên cùng tài khoản. Caption hỗ trợ `{id}`, `{username}`, `{filename}`; hashtag nối cuối và bỏ trùng.
- Lưu trạng thái trước khi bấm Đăng. Kết quả chưa rõ thì không tự đăng lại; kiểm tra thực tế rồi xử lý tại **Lịch sử**.
- Đăng ảnh cần ô tải ảnh trên TikTok; app không tự đổi ảnh thành video.
- CAPTCHA/xác minh giữ profile mở: xử lý trên trình duyệt rồi đóng bằng nút của dòng trước khi chạy tiếp.

### Đăng nhập và đăng video theo app tham khảo

Đăng nhập mở trực tiếp trang email, nhập email/mật khẩu, chọn Email khi xuất hiện lựa chọn xác minh, lấy mốc thư trước khi yêu cầu mã và chờ 15 giây trước khi dò OTP. Sau xác nhận đăng nhập, chờ 30–60 giây rồi mở trang hồ sơ để lấy username và thông tin. Dùng lại context/tab GPM đang có.

Đăng video mở TikTok Studio tiếng Việt, tìm ô tải file cả trong iframe, chờ xử lý, điền caption và bấm đúng nút Đăng; xử lý Đăng ngay nếu có. Chỉ ghi nhận thành công khi có dấu hiệu xuất bản mới hoặc chuyển sang trang quản lý. Sau đó giữ profile thêm 60 giây rồi xóa video nguồn nếu bật tùy chọn **Xóa video sau khi đăng thành công** (mặc định bật cho lượt chạy mới). Không xóa ảnh hay file văn bản đi kèm; kết quả chưa rõ thì giữ video. Caption nhập tay/mẫu và hashtag được giữ theo cấu hình, không thêm tiền tố số bài hay viết lại bằng AI.

Tiến độ đã đăng và thời gian chờ còn lại được lưu trước khi cập nhật app, giúp tiếp tục chờ/dọn file mà không đăng lại. Xem `docs/REFERENCE_WORKFLOWS.md` để đối chiếu từng bước.

## API mail và dữ liệu riêng

API key 1Mail/Hotmail không hiển thị trong Cài đặt. Máy đang dùng được cấp key qua file riêng mã hóa rồi nhập vào kho bí mật của app. Key không có trong mã nguồn hay bản phát hành công khai. Máy mới cần cấp key riêng một lần qua `tools/provision_mail.py`, nhập ẩn bằng bàn phím:

```powershell
python tools/provision_mail.py --data-dir dist/auto_TikTok/data
```

Webmail dùng `/api/messages` và `/api/message`; Hotmail dùng `POST /api/hotmail/[apikey]` với email, mật khẩu đọc thư. Hotmail phải được admin nạp tại https://1mailapi.com/mail. Chỉ nhận OTP từ thư TikTok mới; không ghi OTP/mật khẩu/key vào nhật ký. Request mail cách nhau tối thiểu 1,25 giây trong một tiến trình. API TOTP là loại mã riêng; app chưa có trường nhập TOTP secret.

Dữ liệu ở `data` cạnh mã nguồn hoặc EXE, có thể đổi bằng `--data-dir`. Mật khẩu, proxy và key mã hóa bằng Fernet; khóa bọc DPAPI khi hỗ trợ hoặc hạn chế quyền Windows. Sao lưu cả cơ sở dữ liệu và `vault.key`, giữ nguyên khi nâng cấp.

**Xuất dữ liệu** hỗ trợ trường và dấu phân cách tùy chọn: `tk|mk`, `tk|mk|mail`, `tk|mk|id|follower|following|tim`. `tk` là ID quản lý; `id` là username TikTok; `uid` là ID số.

## Cập nhật và kiểm tra

Kiểm tra phiên bản tại **Cài đặt** hoặc tự động khi mở app. Cập nhật EXE từ GitHub Releases có xác minh SHA-256, lưu tiến độ và tiếp tục sau khởi động lại. Giữ dữ liệu riêng. Xem `docs/ONLINE_UPDATE.md`.

```powershell
python -m unittest discover -s tests -v
$env:QT_QPA_PLATFORM='offscreen'
python tools/verify_ui.py
python tools/verify_exe.py
```

Kiểm tra trình duyệt dùng nội dung mô phỏng. GPM cũ đã được kiểm tra tạo/xóa profile kiểm thử riêng: giả lập mất phản hồi sau khi GPM tạo thành công, khôi phục đúng ID mà không tạo lại, rồi xóa ở cả GPM/app. Profile kiểm thử được dọn và số profile trở lại như ban đầu. GPM Global và đăng nhập/tương tác/đăng bài TikTok thật vẫn cần kiểm chứng trên tài khoản sử dụng.
