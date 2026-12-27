# Bài đăng Facebook / cộng đồng Việt Nam

**Tiêu đề gợi ý:** UIAAnchor – công cụ ghi macro Windows có kiểm chứng UIA, GUI kéo-thả và OCR/ảnh dự phòng (miễn phí, không cần API key)

Mình vừa hoàn thiện **UIAAnchor**, công cụ ghi và phát lại macro cho Windows 10/11, tập trung vào việc **không bấm lệch khi giao diện thay đổi**.

Điểm khác biệt:

- **Neo theo UIA:** mỗi bước lưu `runtime_id`, `automation_id`, `name`, `role`, tọa độ và trạng thái `pressed=on/off`, khi replay sẽ tìm lại control thật trên UI.
- **Tự xử lý khi UI lệch:** phát hiện drift và chọn `relocate` / `pause` / `fail`; có pause/resume lưu trạng thái, kiểm chứng trạng thái sau click, và `--adapt` để tự cập nhật anchor sau khi di chuyển thành công.
- **Dự phòng OCR offline:** nếu UIA không tìm thấy, dùng Windows OCR (`winocr`) trên ảnh chụp cục bộ.
- **Dự phòng ảnh offline:** nếu vẫn không thấy, dùng so khớp mẫu ảnh bằng numpy FFT (không gọi mạng, không cần AI API).
- **Giao diện kéo-thả:** kéo đổi thứ tự bước, double-click để sửa bước, Undo/Redo `Ctrl+Z`/`Ctrl+Y`, tìm kiếm macro, nhân bản macro, dry-run/replay/resume, import/export JSON, xuất script Python.
- **An toàn:** tự bỏ qua ô mật khẩu, cửa sổ password manager/incognito; không ghi nội dung đã gõ vào log replay; hoàn toàn cục bộ, không API key, không telemetry, không gọi mạng. Giấy phép MIT.

Dùng thử không cần cài Python:

1. Tải `UIAAnchor.exe` tại: https://github.com/minhchi002/UIAAnchor/releases/latest
2. Double-click để mở giao diện → **Record Macro** → thao tác → dừng bằng `Ctrl+C` → **Dry Run** rồi **Replay**.

Lưu ý: file `.exe` chưa ký số nên Windows SmartScreen có thể cảnh báo; chọn **More info → Run anyway**. Người dùng Python có thể tải wheel/sdist trong cùng mục Releases.

Repo + tài liệu tiếng Anh + GIF demo:
https://github.com/minhchi002/UIAAnchor

Mình rất mong nhận góp ý, đặc biệt với các app có cây UIA yếu (Electron/web/custom-drawn) hoặc bạn muốn bổ sung tính năng gì tiếp theo. Issue/PR đều được chào đón!
