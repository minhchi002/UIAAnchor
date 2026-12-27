# UIAAnchor: công cụ ghi macro Windows có kiểm chứng UI Automation và fallback OCR/ảnh offline

**Tags:** windows, automation, python, opensource, ui-automation

Đa số công cụ macro ghi tọa độ `(x, y)` rồi phát lại đúng vị trí đó. Cách này dễ hỏng khi cửa sổ di chuyển, thanh công cụ xuống dòng, panel động mở ra hoặc DPI thay đổi.

**UIAAnchor** (MIT, Windows 10/11) hướng tới cách tiếp cận khác: ghi thao tác người dùng, neo từng bước vào control Windows UI Automation (UIA) và kiểm chứng trạng thái UI thật khi phát lại.

## Mỗi bước lưu gì?

Khi ghi, một bước click thu thập định danh UIA của control đích:

- `name`, `role`, `automation_id`, `runtime_id`, `control_type_id`, `class_name`
- `app_name`, `window_title`, bounding box
- `pressed_before` (`pressed=on/off`) nếu control có toggle
- `post_condition` tùy chọn học được sau khi thao tác

Ngoài ra có dự phòng từ ảnh chụp màn hình cục bộ:

- `ocr_text` / `ocr_bbox` bằng Windows OCR offline (`winocr` + Pillow)
- `image_template` / `image_bbox` / `image_offset` bằng ảnh PNG xám nhỏ do Pillow tạo

## Luồng phát lại

1. Tìm control sống trong cây UIA, chấm điểm theo anchor đã ghi.
2. Nếu UIA thất bại → tìm bằng OCR text → nếu vẫn thất bại → so khớp ảnh mẫu bằng numpy FFT normalized cross-correlation.
3. Kiểm tra trạng thái trước (`pressed=on/off`).
4. Phát hiện drift so với vị trí gốc; áp dụng policy `relocate` / `pause` / `fail`.
5. Thực thi chuột/phím bằng `pynput` (hoặc dừng trước khi gửi input nếu `dry_run`).
6. Kiểm chứng `post_condition` (toggle/focus).
7. Với `--adapt`, cập nhật metadata anchor bằng mục tiêu thực tế và lưu lại macro.

Trạng thái pause được lưu cạnh file macro nên lệnh `resume` hoạt động từ tiến trình CLI mới. Nếu post-condition thất bại sau khi action đã chạy, resume sẽ bắt đầu từ bước kế tiếp để tránh click trùng.

## Riêng tư và local-only

- Bỏ qua ô mật khẩu (`IsPassword`), cửa sổ password manager/incognito, giá trị dạng `•••`.
- Không ghi nội dung đã gõ vào log replay (chỉ metadata/điểm/score/thời gian).
- Không có AI provider, không API key, không telemetry, không network call.
- Macro lưu dạng JSON cục bộ.

## Giao diện và CLI

- **GUI kéo-thả Tkinter:** `uia-anchor gui` — kéo đổi thứ tự bước, double-click sửa bước, Undo/Redo `Ctrl+Z`/`Ctrl+Y`, lọc macro, nhân bản macro, dry-run/replay/resume, checkbox adapt, import/export JSON, xuất script `.py`.
- **CLI:** `record`, `list`, `show`, `validate`, `doctor`, `inspect`, `replay`, `resume`, `gui`, `delete`, `export`, `export-script`, `import`.
- **Một file Windows duy nhất:** `UIAAnchor.exe` trên GitHub Releases (PyInstaller, đã bundle UIA + OCR + image fallback).

## Dùng thử

- Repo: https://github.com/minhchi002/UIAAnchor
- Release mới nhất: https://github.com/minhchi002/UIAAnchor/releases/latest
- README tiếng Anh có GIF demo, schema file macro, CLI reference và ví dụ Python API.
- Macro mẫu nằm trong thư mục `samples/`.

Rất mong nhận phản hồi, đặc biệt với các ứng dụng có cây UIA yếu hoặc kịch bản bạn muốn UIAAnchor hỗ trợ tiếp theo.
