# AI Orchestration

Kit để Claude Code điều phối các agent CLI khác (Antigravity `agy`, Codex, Kiro, Copilot) như worker chạy headless. Ngữ cảnh dùng chung nằm trong file của dự án, không phải trong phiên chat.

## Cấu trúc

```text
SETUP.md                Các bước setup để agent tự làm theo
scripts/delegate.py     Chạy một agent CLI, chỉ in câu trả lời (chỉ đọc, trừ khi --write)
scripts/probe.py        Rà máy: tìm agent CLI và danh sách model (không gọi AI)
scripts/panel.py        Trang localhost: xem agent/model, sửa thứ tự ưu tiên, xem log
scripts/install.py      Cài kit vào một dự án khác
templates/              AGENTS.md, STATE.md mẫu và lệnh /aio-overview, /aio-panel, /aio-probe cho Claude Code (commands/)
.agents/skills/aio/     Skill aio cho Codex ($aio) và agy (/aio)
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

Lệnh cài: copy `delegate.py` và `AI_ORCHESTRATION/` vào `<dự-án>/.claude/`, tạo `AGENTS.md`, `CLAUDE.md` (`@AGENTS.md`) và `.handoff/STATE.md` nếu chưa có (nếu đã có `AGENTS.md` thì chỉ nối mục Dispatch), và thêm `.handoff/` vào `.gitignore` của dự án. Nó không sửa `settings.json`; hãy tự thêm rule được in ra:

```json
"Bash(uv run .claude/delegate.py:*)"
```

## Dùng

Trong Claude Code (từ gốc dự án), Claude gọi qua Bash:

```bash
uv run .claude/delegate.py auto "Review các thay đổi" --role reviewer --diff
uv run .claude/delegate.py kiro "Đọc src/app.py và tóm tắt trong 3 dòng"
uv run .claude/delegate.py agy "Review file src/auth.py" --model claude-sonnet-4-6
uv run .claude/delegate.py codex "Review git diff hiện tại" --write
uv run .claude/delegate.py codex "Review các thay đổi" --role reviewer --diff --json
uv run .claude/delegate.py codex "Giải thích thêm phát hiện số 2" --session <id>
```

- Câu trả lời kết thúc bằng dòng `session: <id>`. Truyền lại bằng `--session <id>` để hỏi tiếp trong cùng phiên, worker không phải đọc lại dự án (brief khi đó bỏ câu "đọc AGENTS.md"). Luôn truyền id cụ thể, vì "phiên gần nhất" có thể là của lượt chạy song song khác. Review độc lập mới thì nên mở phiên mới.
- `--model <id>` và `--effort <mức>` áp dụng cho cả 4 worker; effort được kiểm theo danh sách probe rà được (codex có thêm `max`, `ultra`), không rà được thì dùng low/medium/high/xhigh. Không truyền thì mỗi CLI dùng cấu hình riêng. Copilot với model `auto` không nhận `--effort`, nên dùng kèm `--model`.
- `--json`: in `{agent, model, seconds, exit_code, session, tokens, answer, error}`. `tokens` là `{input, cached, output}` (input đã gồm phần cached); riêng kiro chỉ báo `{credits}`. Dù có `--json` hay không, mỗi lần gọi đều ghi một dòng (không kèm brief) vào `.handoff/log.jsonl`.
- `--diff`: nối danh sách file thay đổi (`git diff HEAD` cùng file chưa track) vào brief. File trông giống secret (`.env*`, `*.pem`, `*.key`, JSON có `private_key`…) bị bỏ ra và script in cảnh báo.
- `--timeout <giây>`: mặc định 900.
- `--write` giữ khóa `.handoff/write.lock` trong lúc chạy; nếu worker khác đang ghi thì báo lỗi (exit 2). Khóa còn sót sau khi bị kill thì xóa tay.
- Brief luôn được nối thêm yêu cầu: mỗi phát hiện ghi `file:line`, cách đã kiểm chứng và độ chắc chắn; hành vi framework thì đọc tài liệu/mã nguồn local trước. Orchestrator vẫn phải tự kiểm lại phát hiện trước khi sửa.

- `--role <tên>`: bảo worker đóng vai theo một file trong `.claude/AI_ORCHESTRATION/` (trong repo kit là `AI_ORCHESTRATION/`). `--list-roles` in danh sách vai. Có các vai: `orchestrator`, `requirement`, `architecture`, `reviewer`, `testing`, `backend-dotnet`, `frontend-react`, `database`, và các workflow `workflow-feature`, `workflow-bugfix`, `workflow-code-review`, `workflow-cicd-review`. Gõ sai tên thì script in ra danh sách vai có sẵn.

### Chọn agent tự động (`auto`) và panel

Mỗi máy có agent và gói đăng ký khác nhau, nên model/effort không ghi cứng trong kit:

- Mỗi role có `tier:` trong frontmatter: `requirement`, `architecture` là `deep`; các role khác là `standard`.
- `uv run .claude/probe.py` rà PATH, rồi hỏi từng CLI tìm được danh sách model (`agy models`, `kiro-cli chat --list-models`, cache của codex, `copilot help config`). Không gọi AI. Kết quả ở `~/.ai-orchestration/agents.json`, dùng chung cho mọi dự án trên máy. `install.py` tự chạy probe. `--ping` gửi thử "Reply OK" để kiểm tra đăng nhập (tốn chút quota).
- `delegate.py auto --role X` lấy danh sách ưu tiên của tier đó, chạy agent đầu tiên có trên máy, gặp lỗi quota/login thì chuyển sang dòng tiếp theo. Câu trả lời có thêm dòng `agent: <tên>`; muốn hỏi tiếp thì dùng tên đó kèm `--session`.
- Chưa sửa gì thì danh sách mặc định gồm mọi agent rà được theo thứ tự codex → agy → kiro → copilot, dùng model mặc định của CLI, effort high/medium/low cho deep/standard/fast.
- `uv run .claude/panel.py` mở trang `http://localhost:2310` (chỉ nghe `127.0.0.1`; cổng bận thì lấy cổng trống khác; có token ngẫu nhiên trong URL; Ctrl+C để tắt):
  - **Agents**: agent và model rà được, nút Rà lại, form thêm agent mà probe không tìm ra (vd Kimi): lệnh chạy có `{brief}`, tham số chỉ đọc, tham số ghi, tham số model.
  - **Ưu tiên**: sắp xếp agent/model/effort cho từng tier, Lưu hoặc Về mặc định.
  - **Log**: thống kê `.handoff/log.jsonl` của dự án theo agent/model/role (lần gọi, lỗi, giây, tokens).
- Trong Claude Code, panel không tự mở; gõ `/aio` sẽ hiện 3 lệnh (install.py chép vào `.claude/commands/aio-*.md`):
  - `/aio-overview`: chạy thẳng `uv run .claude/panel.py --overview` và in tóm tắt (agent, số model, thứ tự ưu tiên từng tier, 5 lần gọi gần nhất), không mở trình duyệt.
  - `/aio-panel`: chạy panel ở nền, mở tab trình duyệt và in URL; bảo Claude dừng khi xong.
  - `/aio-probe`: chạy thẳng `uv run .claude/probe.py` để rà lại CLI và model.
  - Codex và agy: install.py chép thêm skill `.agents/skills/aio/SKILL.md` (cả hai CLI đều đọc thư mục này). Trong agy gõ `/aio overview`, trong Codex gõ `$aio overview` (Codex gọi skill bằng `$`). Với `panel`, agent mở panel trong cửa sổ riêng để không bị treo lượt chat.
- Agent tự thêm chỉ trả về stdout (không có tokens/session). Kit không kiểm chứng được chế độ chỉ đọc của chúng.

- Agent: `auto`, `agy`, `codex`, `kiro`, `copilot`, hoặc tên agent tự thêm. Mặc định chỉ đọc; `--write` cho phép ghi (Copilot chưa hỗ trợ).
- `agy`: không chọn `--model` thì dùng mặc định của agy; nếu hết quota (và không có `--session`) thì tự thử lại một lần với `claude-sonnet-4-6` (đổi bằng biến `AGY_FALLBACK_MODEL`). Brief phải nêu đúng tên file cần đọc, vì ở chế độ headless agy không khám phá thư mục được.
- Chạy nhiều agent song song bằng `run_in_background` của Bash.
- Việc nhỏ thì Claude tự làm; chỉ giao khi việc nặng đọc/lặp hoặc cần ý kiến độc lập.

## Yêu cầu

`uv`, và các CLI cần dùng đã cài và đăng nhập: `agy`, `codex`, `kiro-cli`, `copilot`.
