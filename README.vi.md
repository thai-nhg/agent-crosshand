# <img src="https://raw.githubusercontent.com/thai-nhg/agent-crosshand/main/assets/logo.svg" width="32" height="32" alt=""> agent-crosshand

<p align="center">
  <a href="https://pypi.org/project/agent-crosshand/"><img src="https://img.shields.io/pypi/v/agent-crosshand" alt="PyPI version"></a>
  <a href="https://pypi.org/project/agent-crosshand/"><img src="https://img.shields.io/pypi/dm/agent-crosshand" alt="PyPI downloads"></a>
  <a href="https://github.com/thai-nhg/agent-crosshand"><img src="https://img.shields.io/github/stars/thai-nhg/agent-crosshand" alt="GitHub stars"></a>
  <a href="https://www.agensi.io/skills/agent-crosshand"><img src="https://img.shields.io/badge/Agensi-Agent%20Crosshand-5B6CFF?logo=data%3Aimage%2Fpng%3Bbase64%2CiVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAYAAABzenr0AAAEqUlEQVR42u1WW29UVRT%2B1t7n9Mx0Wtrh0qQhgFEEM9FEok9iUhQlJhpjhJPaKqXae0vBxgfjgx5OIi8aTBCKMlCQS1U62hCVmKAmrQ%2F%2BA0u8E29AFdrpXM%2Bcs%2FfyoUzFMsXGaHzp97j3%2BfbZa63vW2sDC1jAAv5nUKlFx2ExNlZ6LxYDuy7pUnu2zbLU%2BngMNLILioj437k2c4nLMf2To4zZkbsuabs5dYdVbnbrQHsgUximgmDNSkgrlfLOniYaBlgA05lwHEe4LunNrem2ciu8zgR8aWjSClDksWYKODm598SJ5T9Of%2BvqEiVgsu2EiMVs%2Fu5S%2BuNA8xcM6xuhywzTLIBIsiId9v1spy7jzYl91eedXdN81yW9bXt2vRdgv0Hh10MSClIh8EBSwi%2BQt46VvuXkG5WP2zbLRILUnPVr35nr6urzj86Vsi1dyab6zuTb05wh6Tgs4DiitSf7adt2%2F4G5eI1dyeFnerJPzNYKTZeUiYi4oX1q6SJhflRmhrZcvIgL0SjExAQ0AIyPg9auBcXj5De1TZ5RRAcG41VnAKCxdarNFGrDsXj0SdvmMgAzEUajELW1UN9euXyb0KEBMxfZNDCANBEAEJNtsyz%2BqGpZ6hAgzh0%2BUPFqXR0bo6MUlHKHsTh5F5HYVy1yG5WqqMqH9IdUZtZnzlvfDw1Bz1a747DhuhQ0dmRekQZZNy8N940BBsagZjTwSMMvSxdHy93jB6I981HvlpbJF4Ige7ZiUfkyZrVqcP%2BSg%2FPhNfX8dtTIfbXjyJF7UwBAHX1BE5GO5NizuGByWBqCBKyJyeTgqbeW%2FARmwtWI6rb9EFpdu6I9JGREBPCFUJbPYGKdF6YW%2BZz6%2BtBrkQ%2BmLUlcdNWOHd7t4UjZo1n2C1rDZBIEITX7KmP4OqiFDsBMkhie7weGZiEymTzN9slNAPKpgNgMyNCapYQONEBSQDBCnk%2Bhv8a7CwAwlS9QIJXwOBCaQgWlAkvIgJCHmDm%2Bvjm7gg3VNnS48qX5pLKh7fftBS%2F3uSXNGi1Dy949XP3OfHhP9yZ3m156dzy%2BPAsAdNUSEjEgfCl9Skl5erA%2FfLyubkSOjt53nQhHALFqPB0TxANVpnpwMo9qZmM4FKp4rDaKX10XCigtwubn0s9LpddM3VPZji8hZ0RYrFVL96XVOR05eSUV2ZT7eSRbU7OBYzHMHHbhAmQ8Tn7rs6n3BfNgfO%2BiYQDY2p7pZcKdJw9GWtrb2ayt%2FdOGI4CoGQNHoxPLC2bZUASRh%2Fv76XLR%2Btc1oubOnNvS6e2ZM%2FU9mc1be1PvFTm2PSTrHDaaerOfNXZk18%2FFa%2B1Nn2juznSUbETXtuKVK9eEJnO3fsKGdVwF%2FnmShql8xcIAK8CkwH8xb%2FLWxL7Kc45zTSvu8TcEgd7NWrys4MEki5XyRCGQXtiUd0tL33%2BsP%2FSQbbNIJEgD05m9ZhgRx2LMrkuZp7qTfVIbDYHGSlaBISAQ%2BNAkhaXyek%2FizfIxgKk4lq%2BWcKR%2BW%2BGYWS42Cli%2BICHARIKEUoLKsz52AiiW9EZjeT5j9T8ax8VM3OhBAiRQcpqBeK4Hyd89ZBawgAX8r%2FgDnl5SPQFA%2FyoAAAAASUVORK5CYII%3D" alt="Agensi: Agent Crosshand"></a>
  <br>
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/uv-required-DE5FE9?logo=uv&logoColor=white" alt="uv required">
</p>

Kit để agent chính của bạn (Claude Code, Codex, Antigravity, …) giao việc cho các agent CLI khác chạy headless: Codex, Antigravity `agy`, Kiro, Copilot, hoặc CLI bạn tự thêm. Ngữ cảnh dùng chung nằm trong file của dự án, không phải trong phiên chat.

<p align="center">
  <a href="https://github.com/thai-nhg/agent-crosshand/blob/main/README.md">English</a> · <b>Tiếng Việt</b>
</p>

<p align="center">
  <a href="#demo">Demo</a> · <a href="#cấu-trúc">Cấu trúc</a> · <a href="#bắt-đầu-nhanh-npx">Bắt đầu nhanh</a> · <a href="#cài-bằng-uv">Cài bằng uv</a> · <a href="#dùng">Dùng</a> · <a href="#chọn-agent-tự-động-auto-và-panel">auto và panel</a> · <a href="#yêu-cầu">Yêu cầu</a> · <a href="#license">License</a>
</p>

## Demo

Claude Code giao việc review cho agent khác: codex hết quota nên lần gọi chuyển sang agy, và Claude kiểm lại các phát hiện trước khi báo cáo.

![Claude Code gọi delegate.py, codex hết quota, agy trả lời](https://raw.githubusercontent.com/thai-nhg/agent-crosshand/main/assets/demo-terminal.gif)

Phòng (`/ach-room`): kiro và agy mở trong cửa sổ terminal riêng và cùng làm một mục tiêu. Panel chỉ hiện đúng thực tế: trống khi chưa mở phòng, agent nào khởi động thì hiện agent đó, đóng phòng thì hết sơ đồ. Nó cũng cho thấy ai đang làm, dùng model nào, và chúng nhắn gì cho nhau; bạn cũng nhắn cho chúng được.

![Phòng: Claude Code mở kiro và agy, panel chế độ tối hiện sơ đồ và tin nhắn](https://raw.githubusercontent.com/thai-nhg/agent-crosshand/main/assets/demo-panel.gif)

Cả hai demo là mô phỏng: terminal và câu trả lời của agent được dựng sẵn; output của `delegate.py` và panel là thật.

## Cấu trúc

```text
SETUP.md                Các bước setup để agent tự làm theo
scripts/delegate.py     Chạy một agent CLI, chỉ in câu trả lời (chỉ đọc, trừ khi --write)
scripts/probe.py        Rà máy: tìm agent CLI và danh sách model (không gọi AI)
scripts/panel.py        Trang localhost: xem agent/model, sửa thứ tự ưu tiên, xem log
scripts/room.py         Phòng: các agent chạy trong terminal thật và nhắn cho nhau (Windows)
scripts/room_mcp.py     Phía agent của phòng: tin nhắn, bộ nhớ chung
scripts/console_win.py  Đọc và gõ vào một console Windows khác
scripts/install.py      Cài kit vào một dự án khác
agent_crosshand/        Lệnh `agent-crosshand` khi cài bằng `uv tool install` (install, upgrade, version)
pyproject.toml          Đóng gói cho uv (không có dependency)
templates/              AGENTS.md, STATE.md mẫu và lệnh /ach-overview, /ach-panel, /ach-probe, /ach-room cho Claude Code (commands/)
.agents/skills/ach/     Skill ach cho Codex ($ach) và agy (/ach)
crosshand/              Hướng dẫn agent và workflow (core, back-end, front-end, database)
assets/                 Logo và ảnh demo dùng trong README
tests/                  Test cho delegate.py và install.py (không gọi worker thật)
```

## Bắt đầu nhanh (npx)

Cài skill từ [skills.sh](https://skills.sh/thai-nhg/agent-crosshand):

```bash
npx skills add thai-nhg/agent-crosshand -g   # global: mọi dự án
npx skills add thai-nhg/agent-crosshand      # local: chỉ dự án này
```

Sau đó mở agent của bạn (Claude Code, Codex, ...) trong dự án và nói: **"Setup agent-crosshand cho dự án này"**.

Skill kiểm tra `uv` và các CLI worker, chạy lệnh cài bằng uv ở dưới, thêm rule cho phép, điền mục Project trong `AGENTS.md` và chạy thử từng worker. Thư mục `.claude/` và `.handoff/` được tạo trong dự án lúc cài.

## Cài bằng uv

```bash
uv tool install agent-crosshand   # global: một lần cho cả máy
agent-crosshand install           # local: chạy ở thư mục gốc của dự án
```

Từ thư mục khác: `agent-crosshand install <đường-dẫn-dự-án>`.

- `agent-crosshand` có trên PATH ở mọi thư mục. `agent-crosshand version` in phiên bản và commit.
- Cập nhật, chạy ở thư mục gốc của dự án: `agent-crosshand upgrade` (= `uv tool upgrade agent-crosshand` rồi cài lại vào dự án). Trên Windows lệnh thoát ngay và việc nâng cấp chạy tiếp sau đó, vì Windows khoá file `agent-crosshand.exe` đang chạy.
- Tự chép lại: mỗi lần cài ghi `.claude/crosshand-version.json`. Khi `delegate.py` hoặc panel chạy trong dự án và thấy bản `agent-crosshand` trên máy khác bản đã chép (kiểm tối đa 1 lần/giờ), nó tự chạy `agent-crosshand install <dự-án> --quiet` và in một dòng `[kit] .claude/ cập nhật …`. Lần chạy đó vẫn dùng code cũ, lần sau dùng code mới.
- Báo bản mới: `/ach-overview` và chân trang panel in một dòng khi có bản mới hơn bản đã chép: cài từ git thì so commit với GitHub (`git ls-remote`), cài từ PyPI thì so version với PyPI. Kết quả lưu 1 ngày trong `~/.agent-crosshand/update.json`, lần kiểm tra lỗi thì lưu 1 giờ; mất mạng thì im lặng.
- Phát hành (người bảo trì): tăng `version` trong `pyproject.toml`, commit, rồi `git tag vX.Y.Z && git push origin vX.Y.Z`. Workflow `.github/workflows/release.yml` chạy test, build, thử cài, đăng PyPI (Trusted Publishing, không lưu token) và tạo GitHub Release. Tag phải khớp version, PyPI không cho đăng lại cùng một version.

Lệnh cài: copy `delegate.py` và `crosshand/` vào `<dự-án>/.claude/`, tạo `AGENTS.md`, `CLAUDE.md` (`@AGENTS.md`) và `.handoff/STATE.md` nếu chưa có (nếu đã có `AGENTS.md` thì chỉ nối mục Dispatch; lần cài hoặc nâng cấp sau sẽ thay mục đó nếu bạn chưa sửa, đã sửa thì giữ nguyên và in một dòng `NOTE`), và thêm `.handoff/` vào `.gitignore` của dự án. Nó không sửa `settings.json`; với Claude Code, hãy tự thêm rule được in ra:

```json
"Bash(uv run .claude/delegate.py:*)",
"Bash(uv run .claude/probe.py:*)",
"Bash(uv run .claude/room.py:*)"
```

## Dùng

Agent chính gọi từ thư mục gốc của dự án, qua shell của nó:

```bash
uv run .claude/delegate.py auto "Review các thay đổi" --role reviewer --diff
uv run .claude/delegate.py kiro "Đọc src/app.py và tóm tắt trong 3 dòng"
uv run .claude/delegate.py agy "Review file src/auth.py" --model gemini-helium-high
uv run .claude/delegate.py codex "Review git diff hiện tại" --write
uv run .claude/delegate.py codex "Review các thay đổi" --role reviewer --diff --json
uv run .claude/delegate.py codex "Giải thích thêm phát hiện số 2" --session <id>
```

- Câu trả lời kết thúc bằng dòng `session: <id>`. Truyền lại bằng `--session <id>` để hỏi tiếp trong cùng phiên, worker không phải đọc lại dự án (brief khi đó bỏ câu "đọc AGENTS.md"). Luôn truyền id cụ thể, vì "phiên gần nhất" có thể là của lượt chạy song song khác. Review độc lập mới thì nên mở phiên mới.
- `--model <id>` và `--effort <mức>` áp dụng cho cả 4 worker; effort được kiểm theo danh sách probe rà được (codex có thêm `max`, `ultra`), không rà được thì dùng low/medium/high/xhigh. Không truyền thì mỗi CLI dùng cấu hình riêng. Copilot với model `auto` không nhận `--effort`, nên dùng kèm `--model`.
- `--json`: in `{agent, model, seconds, exit_code, session, tokens, answer, error}`. `tokens` là `{input, cached, output}` (input đã gồm phần cached); riêng kiro chỉ báo `{credits}`. Dù có `--json` hay không, mỗi lần gọi đều ghi một dòng (không kèm brief) vào `.handoff/log.jsonl`.
- `--diff`: nối danh sách file thay đổi (`git diff HEAD` cùng file chưa track) vào brief. File trông giống secret (`.env*`, `*.pem`, `*.key`, JSON có `private_key`…) bị bỏ ra và script in cảnh báo.
- `--timeout <giây>`: mặc định 900. Hết giờ thì worker và mọi tiến trình nó mở đều bị dừng.
- `--label <tên việc>`: gắn tên ngắn cho lần gọi; hiện trong tab Log (lọc được) và tab Đang chạy. Được ghi vào log, nên đừng để thông tin bí mật.
- `--dry-run`: in thứ tự agent mà lệnh sẽ thử (kể cả `auto`), không gọi AI, không ghi log.
- `auto` tự đẩy xuống cuối danh sách agent vừa lỗi quota/login, tới giờ reset mà thông báo lỗi nêu (vd "try again at 1:20 PM", "in 3h 20m", tối đa 7 ngày); lỗi không nêu giờ thì 30 phút (đổi bằng biến `CROSSHAND_COOLDOWN`, đơn vị phút; `0` = tắt). Khi agent đó chạy thành công lại thì thôi.
- Lỗi giữa chừng: quota, login, thiếu CLI, timeout và brief mà CLI không nhận được (quá dài, hoặc có ký tự bị cmd.exe đổi khi gửi tới agent `.cmd`) chuyển sang agent kế; lỗi tạm (5xx, overloaded, trả lời rỗng, exit khác 0 không kèm thông báo) thử lại cùng agent một lần trước (trừ khi nó đã sửa file); lỗi khác thì dừng (exit 1). Brief cho agent kế có thêm đoạn "Agent X dừng giữa chừng…": việc nó đã làm (từ nhật ký hoạt động) và các file nó đã sửa. Với `--write`, `--on-fail keep` (mặc định) để agent kế làm tiếp trên file dở, `--on-fail revert` trả các file đó về như lúc bắt đầu lần thử (không đụng file git đang bỏ qua; nếu bạn sửa một trong các file đó lúc worker đang chạy thì phần bạn sửa cũng bị trả về).
- `--fallback`: agent gọi đích danh (vd `codex`) gặp các lỗi trên thì đi tiếp theo danh sách tier của role (mặc định standard). Có `--session` thì phiên đó chỉ dùng cho agent đầu; agent sau mở phiên mới. Nếu agent khác trả lời thì câu trả lời kết thúc bằng `agent: <tên>`, giống `auto`.
- Exit 5: mọi agent đã thử đều hết quota/lỗi login/thiếu CLI/lỗi tạm. Câu trả lời liệt kê từng agent, lý do và giờ hết nguội; orchestrator tự làm task đó.
- `--gate`: sau khi worker trả lời, chạy lệnh kiểm tra ghi trong `.claude/gate.txt` (một dòng, vd `npm test`; dòng bắt đầu bằng `#` bị bỏ qua). Lỗi thì in 20 dòng cuối và trả exit 3. Lệnh lấy từ file, không từ tham số, để rule cho phép `delegate.py` không thành đường chạy lệnh tuỳ ý.
- `--review [agent]` (đi cùng `--write`): sau khi ghi xong, một agent khác (mặc định `auto`, bỏ qua agent vừa ghi) review diff ở chế độ chỉ đọc với role reviewer; kết quả in sau dòng `--- review (<agent>) ---`. Nếu agent bạn nêu tên chính là agent vừa ghi thì `auto` chọn agent khác. Reviewer không được dùng các tool `--allow` của lần ghi.
- Exit 6: worker đã xong, nhưng không có thay đổi nào để review, hoặc review không chạy được hay chưa xong (hết reviewer, lỗi, hoặc đang chờ với `needs:`); phần sau dòng `--- review` nói lý do. Review đã chạy xong thì vẫn exit 0, dù có phát hiện gì. Gate lỗi vẫn là exit 3.
- Skill, plugin, MCP: worker vẫn nạp cấu hình global của nó và tự quyết khi nào dùng. Tool cần duyệt mà chế độ headless không hỏi được thì worker dừng, câu trả lời kết thúc bằng `needs: allow <server>/<tool>` (hoặc `needs: answer <câu hỏi>` khi cần hỏi lại), kèm `session: <id>`, exit code 4. Duyệt xong thì gọi tiếp: `delegate.py <agent> "Đã duyệt, làm tiếp" --session <id> --allow <server>/<tool>`. Tool luôn cho phép thì thêm ở panel, tab Agents, nút "tool tự duyệt" (lưu trong `agents.json`, mục `allow`). Đã chạy thật trên agy và kiro; codex chưa thử được (hết quota); copilot `-p` trên máy thử không thấy tool của MCP user nên chưa có gì để duyệt.
- `--write` giữ khóa `.handoff/write.lock` trong lúc chạy; nếu worker khác đang ghi thì báo lỗi (exit 2). Khóa còn sót sau khi bị kill thì xóa tay.
- Brief luôn được nối thêm yêu cầu: mỗi phát hiện ghi `file:line`, cách đã kiểm chứng và độ chắc chắn; hành vi framework thì đọc tài liệu/mã nguồn local trước. Orchestrator vẫn phải tự kiểm lại phát hiện trước khi sửa.

- `--role <tên>`: bảo worker đóng vai theo một file trong `.claude/crosshand/` (trong repo kit là `crosshand/`). `--list-roles` in danh sách vai. Có các vai: `orchestrator`, `requirement`, `architecture`, `reviewer`, `testing`, `backend-dotnet`, `frontend-react`, `database`, và các workflow `workflow-feature`, `workflow-bugfix`, `workflow-code-review`, `workflow-cicd-review`. Gõ sai tên thì script in ra danh sách vai có sẵn.

### Chọn agent tự động (`auto`) và panel

Mỗi máy có agent và gói đăng ký khác nhau, nên model/effort không ghi cứng trong kit:

- Mỗi role có `tier:` trong frontmatter: `requirement`, `architecture` là `deep`; các role khác là `standard`.
- `uv run .claude/probe.py` rà PATH, rồi hỏi từng CLI tìm được danh sách model (`agy models`, `kiro-cli chat --list-models`, cache của codex, `copilot help config`). Không gọi AI. Kết quả ở `~/.agent-crosshand/agents.json`, dùng chung cho mọi dự án trên máy. File hỏng (sai JSON) thì script báo lỗi, thoát mã 2 và không ghi đè. Probe cũng kiểm tra đăng nhập mà không gọi AI (`codex login status`, `kiro-cli whoami`, `agy login --status`; copilot không có lệnh nên là "chưa rõ"), chỉ lưu kết quả ok/missing/unknown; agent chưa đăng nhập bị `auto` đẩy xuống cuối. `install.py` tự chạy probe. `--ping` gửi thử "Reply OK" để kiểm tra đăng nhập (tốn chút quota).
- `delegate.py auto --role X` lấy danh sách ưu tiên của tier đó, chạy agent đầu tiên có trên máy, gặp lỗi quota/login thì chuyển sang dòng tiếp theo. Xuống cuối danh sách: agent đang nguội, chưa đăng nhập, đang chạy đủ `CROSSHAND_MAX_PARALLEL` lần (mặc định 2), hoặc lỗi 3 lần liên tiếp trong 15 phút (nguội 10 phút; lỗi tiếp ngay sau đó thì gấp đôi, tối đa 60). Câu trả lời có thêm dòng `agent: <tên>`; muốn hỏi tiếp thì dùng tên đó kèm `--session`.
- Chưa sửa gì thì danh sách mặc định gồm mọi agent rà được theo thứ tự codex → agy → kiro → copilot, dùng model mặc định của CLI, effort high/medium/low cho deep/standard/fast.
- `uv run .claude/panel.py` mở trang `http://localhost:2310` (chỉ nghe `127.0.0.1`; cổng bận thì lấy cổng trống khác; có token ngẫu nhiên trong URL; Ctrl+C để tắt). Nút VI / EN ở góc phải đổi ngôn ngữ giao diện (lưu trong trình duyệt; mặc định theo ngôn ngữ trình duyệt):
  - **Sơ đồ** (tab mặc định): agent đang gọi worker ở trên (tự nhận biết lúc chạy: Claude Code, Codex, Kiro, agy; không nhận ra thì ghi "orchestrator"), bên dưới chỉ có các agent đang chạy, theo thứ tự khởi chạy, kèm model của chúng (nút Model: Hiện = thêm model trong danh sách ưu tiên / Tự động = chỉ model đang chạy / Ẩn). Không có gì chạy thì sơ đồ trống. Kéo để di chuyển, nút +/−/vừa khung. Bấm (hoặc Tab rồi Enter) vào agent để xem model, nguội tới lúc nào, token hôm nay/7 ngày, 5 lần gọi gần nhất và phiên có thể tiếp tục (nút chép lệnh; panel không tự chạy worker).
  - **Agents**: agent và model rà được, agent nào đang nghỉ (nguội tới lúc nào, hoặc chưa đăng nhập), nút Rà lại, form thêm agent mà probe không tìm ra (vd Kimi): lệnh chạy có `{brief}`, tham số chỉ đọc, tham số ghi, tham số model.
  - **Ưu tiên**: sắp xếp agent/model/effort cho từng tier, Lưu hoặc Về mặc định.
  - **Log**: thống kê `.handoff/log.jsonl` của dự án theo agent/model/role (lần gọi, lỗi, giây, tokens).
- Panel không tự mở. Từ shell bất kỳ: `uv run .claude/panel.py` (thêm `--overview` để in tóm tắt dạng chữ). Trong Claude Code, gõ `/ach` sẽ hiện 4 lệnh (install.py chép vào `.claude/commands/ach-*.md`):
  - `/ach-overview`: chạy thẳng `uv run .claude/panel.py --overview` và in tóm tắt (agent, số model, token hôm nay, agent đang nguội tới lúc nào, thứ tự ưu tiên từng tier, 5 lần gọi gần nhất, phiên dở có thể tiếp tục), không mở trình duyệt.
  - `/ach-panel`: chạy panel ở nền, mở tab trình duyệt và in URL; bảo Claude dừng khi xong.
  - `/ach-probe`: chạy thẳng `uv run .claude/probe.py` để rà lại CLI và model.
  - `/ach-room <mục tiêu>`: mở một phòng (xem dưới), chờ và báo kết quả; không có mục tiêu thì in trạng thái phòng.
  - Codex và agy: install.py chép thêm skill `.agents/skills/ach/SKILL.md` (cả hai CLI đều đọc thư mục này). Trong agy gõ `/ach overview`, trong Codex gõ `$ach overview` (Codex gọi skill bằng `$`). Với `panel`, agent mở panel trong cửa sổ riêng để không bị treo lượt chat.
- Xem worker đang làm gì (không tốn token, chỉ xem): tab **Đang chạy**, bấm "Xem" để thấy hoạt động cập nhật mỗi 2 giây (đọc file nào, gọi tool gì, đang viết gì). `delegate.py` đọc output của worker theo luồng và ghi bản tóm tắt vào `.handoff/running/<pid>.log`; khi xong, file chuyển sang `.handoff/sessions/` (giữ 20 lần gần nhất, đổi bằng `CROSSHAND_KEEP`, `0` = không giữ). Tab **Log**: nút "Xem" mở lại bản ghi đó; nút "Mở phiên" chép lệnh mở lại đúng phiên trong CLI gốc (vd `kiro-cli chat --resume-id <id>`) để dán vào terminal. Mở lại là tiếp tục cuộc trò chuyện, gõ gì worker sẽ làm tiếp. Bản ghi có thể chứa nội dung file worker đã đọc; `.handoff/` đã được gitignore.
- Agent tự thêm chỉ trả về stdout (không có tokens/session). Kit không kiểm chứng được chế độ chỉ đọc của chúng.

- Agent: `auto`, `agy`, `codex`, `kiro`, `copilot`, hoặc tên agent tự thêm. Mặc định chỉ đọc; `--write` cho phép ghi (Copilot chưa hỗ trợ).
- `agy`: không chọn `--model` thì dùng mặc định của agy; các model Gemini của nó dùng chung một hạn mức (xem `agy usage`). Hết hạn mức đó thì script thử một lần model đầu tiên của agy không phải Gemini (vd Claude), vì nhóm này có hạn mức riêng. Nếu cũng hết, hoặc gói của bạn không có model như vậy, thì sang agent kế (`auto`, hoặc `agy` có `--fallback`; không có cả hai thì thoát mã 5 kèm giờ hồi của cả hai). Không cần cài đặt gì, nhưng đổi gói agy xong hãy bấm Rà lại (hoặc `/ach-probe`). Biến `AGY_FALLBACK_MODEL` để chọn model khác. Không áp dụng khi có `--model` hoặc `--session`. Brief phải nêu đúng tên file cần đọc, vì ở chế độ headless agy không khám phá thư mục được.
- Chạy nhiều worker song song bằng job chạy nền (trong Claude Code: `run_in_background` của Bash).
- Việc nhỏ thì agent chính tự làm; chỉ giao khi việc nặng đọc/lặp hoặc cần ý kiến độc lập.

### Phòng: các agent tự nhắn cho nhau (Windows)

`delegate.py` giao một việc cho một agent. Phòng cho kiro và agy cùng làm một mục tiêu: mỗi agent chạy trong cửa sổ terminal thật của nó, như khi bạn tự mở, và chúng nhắn tin cho nhau. Không cần WSL, tmux hay Docker.

```bash
uv run .claude/room.py start "Tìm vì sao tổng giỏ hàng sai khi có mã giảm giá; thống nhất cách sửa"   # mở các cửa sổ, chạy đến khi stop
uv run .claude/room.py wait      # chờ đến khi có kết quả, câu hỏi hoặc yêu cầu quyền
uv run .claude/room.py send kiro "Giữ làm tròn 2 chữ số"
uv run .claude/room.py stop      # đóng các cửa sổ
```

Trong Claude Code: `/ach-room <mục tiêu>`. Trưởng phòng (`--lead`, mặc định là agent đầu trong `--agents`; bỏ trống thì mọi agent được hỗ trợ có trên máy đều vào phòng) báo kết quả.

- Bạn xem và gõ vào các cửa sổ được. Hub chỉ báo có tin mới khi agent đã xong lượt và ô nhập đang trống, nên không gõ đè lên câu bạn soạn dở hay vào câu hỏi quyền; chưa được thì tin nằm chờ.
- Agent chỉ đọc. `--writer kiro` cho một agent sửa file: nó hỏi trong cửa sổ mỗi lần, và giữ `.handoff/write.lock`. agy bị chặn cứng việc ghi file và chạy lệnh, vì chỉ dùng chế độ plan thì nó vẫn ghi file.
- Sau 20 tin của agent (`--max`) phòng tạm dừng; `resume` cho thêm chừng đó tin. Phòng tốn quota hơn một lần gọi `delegate.py`, vì mỗi tin là một lượt AI.
- Agent dừng mà chưa trả lời: câu cuối của nó được chuyển đi, có ghi là tự chuyển. Nếu các agent chờ lẫn nhau, hub nhắc agent còn nợ câu trả lời một lần, sau đó `wait` và panel sẽ báo.
- Bộ nhớ chung: trưởng phòng lưu được những điều có giá trị lâu dài (ai nói, căn cứ), mỗi điều một file Markdown trong `.handoff/memory/`; phòng sau thấy danh sách này. Nội dung giống mật khẩu hay key bị từ chối.
- Tab **Phòng** trên panel hiện sơ đồ phòng đang mở (từng agent đang làm gì, model nào; phòng đóng thì sơ đồ mất), tin nhắn, việc đang cần bạn và bộ nhớ (xoá được). Tab này dùng `GET /api/room` và `POST /api/room`.
- `start` ghi `.kiro/agents/crosshand-room.json` và `.agents/plugins/crosshand-room/` vào dự án rồi xoá khi xong; không đụng cấu hình CLI của bạn. Nếu hub bị tắt ngang, `room.py stop` sẽ dọn.
- Đã thử với kiro-cli 2.27.1 và agy 1.6.4. Hub nhận ra ô nhập theo cách CLI vẽ nó: nếu bản cập nhật đổi giao diện, tin sẽ nằm chờ và panel báo.

## Yêu cầu

`uv`, và các CLI cần dùng đã cài và đăng nhập: `agy`, `codex`, `kiro-cli`, `copilot`.

## License

MIT, xem [LICENSE](LICENSE).
