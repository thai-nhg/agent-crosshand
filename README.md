# AI Orchestration

Kit để Claude Code điều phối các agent CLI khác (Antigravity `agy`, Codex, Kiro, Copilot) như worker chạy headless. Ngữ cảnh dùng chung nằm trong file của dự án, không phải trong phiên chat.

## Cấu trúc

```text
SETUP.md                Các bước setup để agent tự làm theo
scripts/delegate.py     Chạy một agent CLI, chỉ in câu trả lời (chỉ đọc, trừ khi --write)
scripts/install.py      Cài kit vào một dự án khác
templates/              AGENTS.md và STATE.md mẫu
AI_ORCHESTRATION/       Hướng dẫn agent và workflow (core, back-end, front-end, database)
tests/                  Test cho delegate.py và install.py (không gọi worker thật)
```

## Bắt đầu nhanh (để agent tự setup)

1. Clone kit về: `git clone https://github.com/thai-nhg/AI-Orchestration.git`
2. Mở agent của bạn (Claude Code, Codex, ...) trong thư mục kit vừa clone.
3. Nói với agent: **"Setup kit này cho dự án `<đường-dẫn-dự-án>`"**.

Agent đọc `AGENTS.md` và được trỏ sang `SETUP.md`. Sau đó nó tự kiểm tra các CLI, cài kit vào dự án, thêm rule cho phép, điền mục Project trong `AGENTS.md` và chạy thử từng worker. Repo không chứa sẵn `.claude/` hay `.handoff/`; các thư mục này được tạo trong dự án lúc cài.

## Cài thủ công

1. Clone kit về một chỗ cố định (một lần cho mọi dự án):

   ```powershell
   git clone https://github.com/thai-nhg/AI-Orchestration.git D:\AI-Orchestration
   ```

2. Cài vào dự án:

   ```powershell
   uv run D:\AI-Orchestration\scripts\install.py <đường-dẫn-dự-án>
   ```

3. Thêm rule được in ra vào `<dự-án>/.claude/settings.json` (xem bên dưới).

Cập nhật kit: `git -C D:\AI-Orchestration pull` rồi chạy lại lệnh ở bước 2. Lệnh này chạy lại nhiều lần cũng an toàn: `delegate.py` và các file vai trò được ghi đè bằng bản mới, còn `AGENTS.md`, `CLAUDE.md` và `STATE.md` của dự án thì giữ nguyên.

Lệnh cài: copy `delegate.py` và `AI_ORCHESTRATION/` vào `<dự-án>/.claude/`, tạo `AGENTS.md`, `CLAUDE.md` (`@AGENTS.md`) và `.handoff/STATE.md` nếu chưa có (nếu đã có `AGENTS.md` thì chỉ nối mục Dispatch). Nó không sửa `settings.json`; hãy tự thêm rule được in ra:

```json
"Bash(uv run .claude/delegate.py:*)"
```

## Dùng

Trong Claude Code (từ gốc dự án), Claude gọi qua Bash:

```bash
uv run .claude/delegate.py kiro "Đọc src/app.py và tóm tắt trong 3 dòng"
uv run .claude/delegate.py agy "Review file src/auth.py" --model claude-sonnet-4-6
uv run .claude/delegate.py codex "Review git diff hiện tại" --write
uv run .claude/delegate.py codex "Review git diff hiện tại" --role reviewer
```

- `--role <tên>`: bảo worker đóng vai theo một file trong `AI_ORCHESTRATION/`. Có các vai: `orchestrator`, `requirement`, `architecture`, `reviewer`, `testing`, `backend-dotnet`, `frontend-react`, `database`, và các workflow `workflow-feature`, `workflow-bugfix`, `workflow-code-review`, `workflow-cicd-review`. Gõ sai tên thì script in ra danh sách vai có sẵn.

- Agent: `agy`, `codex`, `kiro`, `copilot`. Mặc định chỉ đọc; `--write` cho phép ghi (Copilot chưa hỗ trợ).
- `agy`: không chọn `--model` thì dùng mặc định của agy; nếu hết quota thì tự thử lại một lần với `claude-sonnet-4-6` (đổi bằng biến `AGY_FALLBACK_MODEL`). Brief phải nêu đúng tên file cần đọc, vì ở chế độ headless agy không khám phá thư mục được.
- Chạy nhiều agent song song bằng `run_in_background` của Bash.
- Việc nhỏ thì Claude tự làm; chỉ giao khi việc nặng đọc/lặp hoặc cần ý kiến độc lập.

## Yêu cầu

`uv`, và các CLI cần dùng đã cài và đăng nhập: `agy`, `codex`, `kiro-cli`, `copilot`.
