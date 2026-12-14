# Contributing to InkDraft Studio

欢迎提交缺陷修复、排版改进、测试用例与文档完善。提交前请先核对以下开发约定与合规红线。

## 开发环境准备

- Python 3.11+（CI 基准为 Python 3.12）
- Node.js 22+（用于构建 `studio_app/frontend`）

```sh
python -m venv .venv
# Linux / macOS: source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1

python -m pip install -e ".[dev,desktop,clipper]"
npm --prefix studio_app/frontend ci
npm --prefix studio_app/frontend run build
```

本地启动 Studio（默认端口 `127.0.0.1:8775`）：

```sh
python -m studio_app
```

## 提交前必须通过的检查

1. **前端类型检查与构建**：
   ```sh
   npm --prefix studio_app/frontend run build
   ```
2. **后端与引擎测试**：
   ```sh
   python -X utf8 -m pytest -v
   ```
3. **公开包红旗审计**：
   ```sh
   python -X utf8 scripts/build_public_release.py --output ./public_release/inkdraft-studio --require-frontend-dist --overwrite
   python -X utf8 scripts/build_public_release.py --scan-only ./public_release/inkdraft-studio
   ```

若新增或重命名源码模块、测试文件、工作流或文档文件，请同步更新 `scripts/build_public_release.py` 中的分发清单与 `tests/test_public_release_audit.py` 的断言，确保公开源码包完整性测试通过。

## 仓库红线

- **禁止提交字体二进制**：`fonts/` 目录仅允许跟踪 `fonts/README.md`，严禁提交 `.ttf`、`.otf`、`.woff`、`.woff2`、`.ttc` 等字体文件。新增开源字风时，请在 `inkdraft_core/font_registry.py` 中补充固定版本的下载 URL、精确字节数、SHA-256 摘要，并同步更新 `THIRD_PARTY_NOTICES.md`。
- **禁止提交隐私与本机路径**：严禁在代码、测试样本、截图元数据或文档中残留个人真实姓名、学号、真实作业原件、本机绝对路径或任何 API Key / Token。
- **契约目录只读同步**：`contracts/` 与 `contracts/contracts.lock.json` 来自上游 [`coursekit-contracts`](https://github.com/sqxart/coursekit-contracts)，请勿手工修改锁定文件。
- **保持纯 CPU 与本地优先**：核心渲染引擎（`inkdraft_core/`、`handwritten_lab/`）不得引入强依赖云端接口或 GPU 的重型运行时。

## Pull Request 规范

- 每个 PR 尽量聚焦单一问题或特性，并附带对应的单元测试或回归验证。
- 涉及界面或渲染效果的改动，建议在 PR 描述中附带脱敏后的前后对比截图。
- 提交代码即表示你同意你的贡献按本仓库的 **GNU AGPL-3.0** 许可（见 [LICENSE](LICENSE)）对外分发。
