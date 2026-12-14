# InkDraft Studio

[简体中文](#简体中文) · [English](#english)

## 简体中文

InkDraft Studio 是一款**纯 CPU 本地运行**的手写实验报告与理工科作业渲染工作室，提供 **「模板填空 / 贴答」** 与 **「自由整页作业」** 两种模式：
- **模板填空 / 贴答**：上传空白 PDF 或 JPG/PNG 题目原图，支持一键**自动探框**定位空白答题区与**拍照/扫描仿真融合**（`clean-scan` / `desk-photo`），叠加手写正文与 LaTeX 公式并保证框外原件零像素改动。
- **自由整页作业**：无需空白底图，直接撰写 Markdown + LaTeX（`# 身份栏` + `## 题号`），支持 `\begin{cases}`、`\begin{aligned}`、`\vec`、`\sqrt[n]{}`、`\lim` 与**手写三线表**（含跨页自动续表重复表头），可叠加横线纸、方格纸与真实扫描/俯拍成像效果。
- **手绘实验图表与数据记录表（v1.0.9）**：零重依赖纯 `Pillow + NumPy` 2x 超采样输出 300 DPI 透明图层，支持 ```` ```handchart ```` 与 ```` ```handtable ```` 代码块及前端生成器，支持 CSV/JSON/键值简写输入、多组曲线、误差棒、线性与二次多项式最小二乘拟合（含 $R^2$ 与手写方程标注）、毫米坐标纸/主网格底纹与三线/方格实验记录表，流式分页并融入横线吸附与纸墨光学融合。
- **轻量个人笔迹补丁（v1.0.9）**：一键生成带四角定位靶标与淡基线的 A4 采集纸 PDF（数字 `0-9` × 3 变体、28 个高频数理符号 × 2 变体、扩展符号及姓名/学号/自定义签名长格），实拍或扫描导入后自动透视纠偏、去底漂白与切字，开启后按确定性种子挑选本人笔迹变体随行着色与微旋转融合（默认关闭，未启用时零影响）。
- **自定义纸张与电子扫描版**：支持导入单页、首页+续页多页 PDF 或轮换池信笺，提供 **`原图直用` / `实拍拉直` / `电子扫描版` / `保留环境`** 四种模式；电子扫描引擎可去阴影漂白至纯白底并保留彩印校徽抬头，支持逐行横线拉平与基线吸附（`snap_to_lines`）、300 DPI 空白纸导出及脱敏 `.inkpaper.zip` 纸张分享包。
- **工程持久化与双轨 AI**：支持保存/导入 `.inkdraft.json` v1.0 完整工程、浏览器 `IndexedDB` 自动防丢草稿与 `Ctrl+Z` / `Ctrl+Y` 撤销栈；内置零成本**复制 `PromptEnvelope`** 给网页免费 AI，及可选**系统 Keyring 加密 BYOK 外挂**。

![PDF 模板填写前后效果对比](docs/screenshots/before-after-comparison.png)

![自由整页作业与纸墨拍照仿真对比](docs/screenshots/freeform-homework-comparison.png)

自由作业至少需要一行正文、题目或公式。单行和单个公式最多 4096 个字符，每份作业最多 120 题、200 页。输入 `\$` 可显示美元符号。预览会标出缺字和超出纸面的笔迹，修正后即可严格导出。

### 路径一：普通同学（下载即用独立桌面版）

1. **下载与解压**：前往 [GitHub Releases](https://github.com/sqxart/inkdraft-studio/releases)（或直达[最新版下载页](https://github.com/sqxart/inkdraft-studio/releases/latest)）下载 `InkDraftStudio-windows-x64.zip`，**完整解压**到任意可写目录（支持中文与空格路径，请勿在压缩包内直接双击运行）。
2. **双击启动**：双击解压目录内的 `InkDraftStudio.exe`（或同目录 `start_studio.bat`），应用会打开独立桌面窗口（`pywebview` + 本机 WebView2；若系统未安装 WebView2 Runtime，会友好提示并自动改用系统默认浏览器打开）。便携 `.exe` 专注桌面 GUI 工作台；如需命令行与 Agent Skill 接入，请按下方路径二运行。
3. **开箱体验**：
   - 便携包已随附 2 套 SIL OFL 1.1 开源字体（**猫啃硬笔楷书简体**作默认简体正文，**辰宇落雁体**作数学与英数辅字风），可在 **字体管理** 中按需在线下载其余 16 款或拖入自有 `.ttf`/`.otf` 字体；
   - 点击 **载入 3 秒示例** 体验模板填空，或切换 **自由整页作业 → 载入概率论示例**，配合 `Ctrl+Z` / `Ctrl+Y`、**工程** 弹窗（本地库与 `.inkdraft.json` 导出/导入）与 **AI 助手** 一站式完成排版与 PDF 导出。
   - 用户工程、自动草稿与运行日志均独立写入 `%LOCALAPPDATA%\InkDraft\`，不会污染程序安装目录。

### 路径二：开发者 / AI Agent（源码运行、CLI 与 Skill 接入）

1. **源码运行 Studio**：

   ```sh
   python -m pip install -e .
   # 如需源码方式启用独立桌面窗口或求和号轮廓精修，可改用：
   # python -m pip install -e ".[desktop,clipper]"
   npm --prefix studio_app/frontend ci && npm --prefix studio_app/frontend run build
   python -m studio_app
   ```

   默认服务地址为 `http://127.0.0.1:8775`（被占用时自动顺延），关闭终端或 `Ctrl+C` 停止。
2. **统一 CLI（`inkdraft`，遵循 `coursekit/cli-envelope v1.0` 与 0~9 退出码）**：

   完成上面的 `python -m pip install -e .`（或 `pip install .`）即可全局调用 `inkdraft` 命令；若仅通过 `pip install -r requirements.txt` 安装依赖，也可直接运行 `python -m inkdraft_core.cli ...`：

   ```sh
   inkdraft styles --json
   inkdraft render --packet ./my_packet --out ./out/homework.pdf --paper lined-paper --imaging clean-scan --strict --json
   inkdraft render --input ./homework.md --out ./out/homework.pdf --style maoken --math-style chenyuluoyan --json
   inkdraft prompt-render --envelope ./prompt_envelope.json --out ./prompt.md --json
   inkdraft font-audit --font ./custom.ttf --pack-id my-pen --json
   ```

   `AssignmentPacket` 消费默认强制校验 **`stage == "solved"` 且 `review.human_confirmed == true`**，否则严格返回退出码 `7`（`PACKET_NOT_READY`）；路径穿越或契约错误返回退出码 `6`。
3. **Agent Skill**：仓库已内置符合 `agentskills.io` 规范的 [`skills/inkdraft/SKILL.md`](skills/inkdraft/SKILL.md)，涵盖子命令用法、0~9 退出码表、人工确认安全门禁及简体字风避坑指南。将 `skills/inkdraft/` 目录链接或复制到你的 Agent 技能目录（如 `.agents/skills/inkdraft/`）即可直接挂载调用。

### 编辑和检查一份表单

| 能力 | 在工作室中怎么用 |
| --- | --- |
| 可视化 PDF 框选设计器 | 上传 PDF，翻到目标页，分别画出填写区和保护区。选中一个框后可拖动、缩放，或在右侧按点数设置坐标、字号、行距。导出模板可保存区域并供同一原稿复用。 |
| 自然文本与 LaTeX | 在正文中用 `$…$` 插入行内公式，用 `$$…$$` 另起一行。数学区可以直接输入公式。语法错误会显示在编辑器中，并给出行和列。 |
| 整篇书写节律 | 在 **字风与节律** 中启用 `page-flow-v2`，调整字倾、行弧、字间距和左边距漂移。相同字体、内容、参数与种子可以复现排版。**自然涂改** 默认关闭，开启后可混用单斜划、双斜划、波纹双横划、打叉和团涂，也可固定一种手势，设置频率与每区或每题上限。 |
| 字形与笔重精调 | 分别调整正文和公式的字面高度、笔重与倾斜，也可单独调整公式字宽、结构线和求和连乘大小。展开 **字形与笔重精调** 即可边调边预览。 |
| 我的风格预设库 | 把当前字体搭配、节律、字形和涂改参数保存到浏览器。点击名称即可应用，支持更新、删除以及 JSON 导入和导出。 |
| AI 答案整理 | 在自由作业中复制 **AI 答题提示词**，交给解题工具。把答案粘进编辑器，点击 **智能整理 AI 答案** 即可在本机整理公式和 Markdown。可选转换纯文本分数和根号，整理后可一键撤销。 |
| 自定义纸张与电子扫描 | 在纸张管理器导入图片或多页 PDF，按需选择 **原图直用**、**实拍拉直**、**电子扫描版**（纯白保彩去阴影、逐行横线拉平）或 **保留环境**（Coons 曲面贴合），拖拽四角与基线完成标定，开启 **吸附纸张横线** 自动对线书写；支持导出 300 DPI 打印级空白纸及脱敏 `.inkpaper.zip` 分享包。 |
| 实时预检与红框定位 | 修改内容或区域后，底栏更新预检状态。点开 **预检详情**，选择一条错误即可跳到对应页并定位红框。缺字时换字体，溢出时调整区域或字号，保护区冲突时移动填写框。严格导出要求预检通过；单独确认的草稿可能裁去越界笔迹或留下空区。 |
| 字体管理 | 清单记录 18 款 SIL OFL 1.1 字体（15 款覆盖极细随笔、清秀中性笔、日常随性、工整楷书与高潦草连笔的中文正文 + 3 款数学/英数）的来源、大小和 SHA-256。按需下载并核对文件，或拖入自己的字体，再用 **字体诊断** 查看缺字。正文和数学下拉框按用途分组，选择英数字体写中文时会提示缺字风险。已安装开源字体间支持受控数学符号回退与求和号笔重协调。 |
| 自由整页作业与画布直操微调 | 顶栏切换到 **自由整页作业**，点击 **载入概率论示例** 即可体验。用 `# 身份栏` 生成每页居中身份栏，用 `## 题号` 启用整题原子分页，独立公式按真实墨迹上下对称留白（支持全局公式上下间距）；重点标注默认关闭。开启画布顶部 **画布微调** 后，可直接在纸面上单击、Shift 多选或拉框多选任意公式、正文行与身份栏，自由拖放位置（支持「联动顺移」与「纯自由拖放」及方向键 1pt 精调）、拖四角矢量缩放，并针对选中区域单独微调局部行距、段前距、字距与倾角；导出 PDF/PNG 与纸墨预览完全一致。 |
| 手绘图表与实验数据记录表 | 在自由整页编辑器中打开 **手绘图表 / 实验表** 生成器，或直接写入 ```` ```handchart ```` / ```` ```handtable ```` 代码块（支持 CSV、JSON 与键值简写）。可一键绘制毫米坐标纸/主网格底纹、多组散点曲线、误差棒、线性或二次多项式拟合（自动标注 $R^2$ 与手写方程），以及手绘方格/三线实验记录表，实时预览并与纸底墨色融合导出。 |
| 轻量个人笔迹补丁 | 打开 **个人笔迹补丁** 弹窗导出 A4 采集纸 PDF，用自己的笔填好数字 `0-9`、常用数理符号及姓名/学号/签名格后拍照或扫描上传。系统自动识别四角靶标完成透视纠偏、去底漂白与切字，按内容寻址保存在本机数据目录；在字风面板按需启用对应补丁，即可将本人笔迹变体自然混入公式与正文（默认关闭）。 |

![可视化 PDF 模板设计器](docs/screenshots/studio-designer.png)

![手写预览与字风节律](docs/screenshots/studio-handwriting-preview.png)

![原稿与手写卷帘对比](docs/screenshots/studio-preview-split.png)

### LaTeX 速查

| 输入 | 用途 |
| --- | --- |
| `T_i^2`、`x_{i+1}` | 上下标。多字符下标用大括号。 |
| `\frac{a}{b}`、`\sqrt{l/g}` | 分式与平方根，可嵌套。其他次数的根可写成 `x^{1/n}`。 |
| `\bar{T}`、`\hat{g}`、`\abs{x}` | 均值横线、帽标和绝对值。 |
| `\sum_{i=1}^{n} T_i`、`\int_0^1 x dx`、`\prod_i a_i` | 带上下限的求和、积分与连乘。 |
| `\pi`、`\Delta`、`\leq`、`\approx`、`\sin` | 希腊字母、关系符和常用函数。 |
| `\begin{pmatrix}1&0\\0&2\end{pmatrix}` | 支持 `matrix`、`pmatrix`、`bmatrix`。用 `&` 分列、`\\` 换行，最多八行八列。 |

### 模板格式

下面的 `template.json` 可导入两页单摆示例。页码从 1 开始，`rect` 依次为左、上、右、下边界，以页面左上角为原点，单位是 PDF 点（72 点等于 1 英寸）。填写区和保护区使用各自唯一的 ID。工作室导出时会补上原稿的 `source_sha256`，再次导入时核对文件。

```json
{
  "page_count": 2,
  "regions": [
    {"id": "r_purpose", "page": 1, "kind": "text", "rect": [54, 274, 541, 525], "size_pt": 14, "leading_pt": 24},
    {"id": "r_formula", "page": 1, "kind": "math", "rect": [54, 597, 541, 750], "size_pt": 17, "leading_pt": 27}
  ],
  "protected_regions": [
    {"id": "header", "page": 1, "rect": [43, 147, 552, 200]}
  ]
}
```

`examples/content_studio.json` 按区域 ID 保存原始字符串。点击 **导出模板** 可保存区域和原文，公式写到一半也能备份。导出的 JSON 把页面和区域放在顶层，把原文放在 `contents`，可直接导回工作室。导入也接受含 `template` 和 `contents` 两个字段的 JSON。[示例文件](examples/README.md)

### CourseKit 生态互链

InkDraft Studio 可独立使用，也可作为本地排版渲染终端与以下 CourseKit 开源项目协同工作：

- **[coursekit-contracts](https://github.com/sqxart/coursekit-contracts)**：跨工具共享的 JSON Schema 契约唯一真源（`AssignmentPacket`、`PromptEnvelope`、`CLIEnvelope`）、黄金测试样例与 `0~9` 退出码规范。
- **[exam-sprint-workbench](https://github.com/sqxart/exam-sprint-workbench)**（CourseHub）：本地优先的课程知识库与备考工作台，支持导出经人工核对确认的 `AssignmentPacket` 与 `PromptEnvelope`，交由 `inkdraft` CLI 或 InkDraft Studio 完成手写排版与 PDF 渲染。

### 字体、源码构建与许可

源码仓库和源码发布包均不含独立字体二进制。官方 Windows 便携包预装 2 款通过 SHA-256 校验的 SIL OFL 1.1 开源字体（**猫啃硬笔楷书简体** `maoken` + **辰宇落雁体** `chenyuluoyan`）及 `OFL.txt`；字体管理器内置 18 款 SIL OFL 1.1 开源字体清单（15 款全谱系中文手写正文：猫啃硬笔楷书简体、一粟·画沙、写意体简体、一粟·漏痕、清松手写体 8·随性 / 2·秀气 / 9·文青、悠哉字体、龙藏体、智勇大同体、演示夏行楷、钟齐流江毛草、钟齐志莽行书、包参谋慧庭手写体、霞鹜文楷 GB，以及 3 款数学/英数：辰宇落雁体、Reenie Beanie、Gochi Hand）。自有字体可直接放入 `fonts/`，也可以用 `INKDRAFT_FONTS_DIR` 指定可写目录。首次从清单下载需要网络，已安装的字体可以离线使用。[字体来源与第三方通知](THIRD_PARTY_NOTICES.md)

Git 检出后先安装 Python 依赖（桌面端构建还需 `.[desktop]` 中的 `pywebview`），再用 Node.js 22 构建网页。源码 Release ZIP 已含网页。Windows 打包命令会在独立目录编译网页并生成 `dist/InkDraftStudio-windows-x64.zip` 与 `.sha256` 校验文件，已有网页构建时可加 `-SkipFrontendBuild`。

```sh
npm --prefix studio_app/frontend ci
npm --prefix studio_app/frontend run build
```

```powershell
python -m pip install -e ".[desktop]" pyinstaller
powershell -ExecutionPolicy Bypass -File studio_app/packaging/build_windows_exe.ps1
```

严格预检、渲染和字体诊断都在本地运行。本项目遵循 **GNU AGPL-3.0** 开源许可（见根目录 [LICENSE](LICENSE)）；Windows 便携分发包随附完整 `LICENSE`、`THIRD_PARTY_NOTICES.md`、`OFL.txt` 与对应源码说明 `SOURCE.md`。发布包含 PyMuPDF 的衍生软件或部署网络服务时，请遵守 AGPL-3.0 的相应源码提供与声明要求，或确认已获得适用的 Artifex 商业许可。[PyMuPDF 许可说明](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright) · [第三方依赖清单](THIRD_PARTY_NOTICES.md) · [更新日志](CHANGELOG.md) · [贡献指南](CONTRIBUTING.md) · [安全策略](SECURITY.md) · [Agent Skill 文档](skills/inkdraft/SKILL.md)

## English

InkDraft Studio is a **CPU-only local desktop & web workspace** combining two handwriting workflows:
- **Template Fill / Overlay**: upload a blank PDF or JPG/PNG worksheet, run one-click **auto region detection**, draw writing/protected boxes, and overlay handwriting with `clean-scan` / `desk-photo` realism while keeping every pixel outside writing boxes untouched.
- **Freeform Homework**: write Markdown + LaTeX directly (`# header` + `## question`), including `\begin{cases}`, `\begin{aligned}`, `\vec`, `\sqrt[n]{}`, `\lim`, and **three-line tables** with automatic page-continuation headers, lined/grid paper, and scan/photo realism.
- **Hand-Drawn Lab Charts & Data Tables (v1.0.9)**: zero-heavy-dependency `Pillow + NumPy` 2x-supersampled 300 DPI RGBA rendering for ```` ```handchart ```` and ```` ```handtable ```` blocks plus an interactive generator dialog—supporting CSV/JSON/key-value shorthand, multi-series curves, error bars, linear/quadratic least-squares fits ($R^2$ + equation annotations), millimeter/major grids, and ruled/three-line data tables fused into paper realism.
- **Lightweight Personal Glyph Patches (v1.0.9)**: generate a printable A4 collection sheet PDF with concentric corner targets and faint baselines (digits `0-9` × 3 variants, 28 STEM symbols × 2 variants, extra symbols, and name/student-ID/signature boxes); upload a photo or scan for automatic perspective rectification, background bleaching, glyph extraction, and deterministic per-glyph blending (disabled by default with zero baseline drift).
- **Custom Paper Library & Electronic Scan**: import single sheets, first-page + continuation multi-page PDFs, or rotation pools with four unified modes (**Original**, **Rectified**, **Electronic Scan**, and **Scene Warp**); the pure-white color-preserving scan engine bleaches shadows cleanly while preserving colored headers, straightens ruled lines row-by-row with `snap_to_lines` baseline alignment, exports 300 DPI printable blank sheets, and shares sanitized `.inkpaper.zip` packs.
- **Project Persistence & Dual-Track AI**: save/load `.inkdraft.json` v1.0 projects, `IndexedDB` autosave drafts, `Ctrl+Z` / `Ctrl+Y` undo/redo, zero-cost **copy `PromptEnvelope`** for web AI, and optional **keyring-backed BYOK**.

![Before and after PDF form fill](docs/screenshots/before-after-comparison.png)

![Freeform homework with lined scan and desk-photo realism](docs/screenshots/freeform-homework-comparison.png)

A freeform document needs at least one line of body text, a question, or a formula. Each line and formula can contain up to 4,096 characters. Each document supports up to 120 questions and 200 pages. Use `\$` for a literal dollar sign. Resolve missing glyphs and clipped ink in the preview before strict export.

### Path A: Students & Everyday Users (Portable Windows Desktop App)

1. Download `InkDraftStudio-windows-x64.zip` from [GitHub Releases](https://github.com/sqxart/inkdraft-studio/releases) ([latest release](https://github.com/sqxart/inkdraft-studio/releases/latest)) and extract it completely to a writable directory (spaces and CJK paths are supported).
2. Double-click `InkDraftStudio.exe` (or `start_studio.bat`) to launch the standalone `pywebview` desktop window (falls back gracefully to your system browser if WebView2 Runtime is missing). The portable `.exe` focuses on the desktop GUI; use Path B below for CLI and Agent Skill workflows.
3. Two SIL OFL 1.1 fonts (`Maoken` for Simplified Chinese body text and `ChenYuluoyan` for math/Latin) come bundled ready to use; user projects, autosaves, and logs live in `%LOCALAPPDATA%\InkDraft\`.

### Path B: Developers & AI Agents (Source, Unified CLI & Agent Skill)

1. Run from source (`http://127.0.0.1:8775` by default):

   ```sh
   python -m pip install -e .
   # Optional desktop window (`pywebview`) & Clipper stroke thinning:
   # python -m pip install -e ".[desktop,clipper]"
   npm --prefix studio_app/frontend ci && npm --prefix studio_app/frontend run build
   python -m studio_app
   ```

2. Unified CLI (`inkdraft`, compliant with `coursekit/cli-envelope v1.0` & exit codes `0..9`):

   Installing with `python -m pip install -e .` (or `pip install .`) registers the `inkdraft` command; if you only ran `pip install -r requirements.txt`, invoke `python -m inkdraft_core.cli ...` instead:

   ```sh
   inkdraft styles --json
   inkdraft render --packet ./my_packet --out ./out/homework.pdf --paper lined-paper --imaging clean-scan --strict --json
   inkdraft prompt-render --envelope ./prompt_envelope.json --out ./prompt.md --json
   inkdraft font-audit --font ./custom.ttf --pack-id my-pen --json
   ```

   Consuming `AssignmentPacket` enforces `stage == "solved"` and `review.human_confirmed == true` (otherwise exit code `7`).
3. **Agent Skill**: Link or copy `skills/inkdraft/` into your agent's skills directory (for example `.agents/skills/inkdraft/`) to enable the [`skills/inkdraft/SKILL.md`](skills/inkdraft/SKILL.md) `agentskills.io` workflow.

### Working with a form

| Feature | How to use it |
| --- | --- |
| Visual PDF designer | Upload a PDF, turn to a page and draw writing or protected regions. Drag or resize a box, or enter its exact coordinates, point size and line spacing in the inspector. Export its template to reuse the layout. |
| Prose and LaTeX | Use `$…$` for inline math and `$$…$$` for display math in a paragraph. A math region also accepts a bare expression. The editor reports the line and column of a parsing error. |
| Page-wide handwriting rhythm | `page-flow-v2` controls slant, baseline curvature, spacing and margin drift. Keep the fonts, content, settings and seed to reproduce a result. Optional strikethroughs have a frequency, a stroke style and a limit per region. They start disabled. |
| Live preflight | Click an issue in the bottom panel to jump to its red box. Choose a font that covers the missing characters, enlarge a box on overflow, or move it away from a protected area. Strict export requires a passing check. An explicitly confirmed draft can clip overflow or leave a region empty. |
| Glyphs and saved styles | Tune body and math glyph height, stroke weight, tilt, formula width and rule thickness. Save several styles locally and import or export them as JSON. Font selectors group installed faces by writing role. |
| AI answer preparation | Copy the answer prompt or normalize a pasted answer locally. Plain-text fraction and root conversion is optional. Undo restores the source. Hand-drawn annotations are off by default. Enable them in the paper and layout inspector. Corrections can mix five gestures or use one fixed gesture. |
| Font manager | The download catalog records sources, sizes and SHA-256 digests for 18 SIL OFL 1.1 fonts (15 Simplified Chinese handwriting faces spanning ultra-fine everyday pen, casual cursive, neat Kai and rapid scribble styles, plus 3 math/Latin faces). Install on demand or drop in your own file. Run the character coverage check, select separate body and math fonts, and rely on controlled OFL symbol fallback with calibrated `\sum` stroke weight. |
| Freeform homework & direct canvas tweaking | Switch to **自由整页作业** (Freeform homework) in the top bar and click **载入概率论示例** (Load sample). Use `#` for a centered per-page header and `##` for atomic question pagination. Display formulas use symmetric ink spacing (adjustable globally), and hand-drawn annotations start disabled. Toggle **画布微调** (Canvas Tweak) to click, Shift-select, or marquee-select any formula, text line, or header directly on the A4 sheet—drag to reposition (in flow-follow or free mode, plus 1pt arrow keys), drag corners for true vector scaling, or tune local line spacing, spacing before, tracking, and rotation with WYSIWYG export. |
| Custom paper library & electronic scan | Import images or multi-page PDFs in the Paper Manager, pick **原图直用** (Original), **实拍拉直** (Rectified), **电子扫描版** (pure-white color-preserving scan & line straightening), or **保留环境** (Coons scene warp), calibrate corners and ruled baselines visually, enable **吸附纸张横线** (`snap_to_lines`) to align ink onto ruled lines, export 300 DPI printable blank sheets, and share sanitized `.inkpaper.zip` packs. |
| Hand-drawn charts & lab tables | Open the **手绘图表 / 实验表** generator in Freeform mode or write ```` ```handchart ```` / ```` ```handtable ```` fenced blocks using CSV, JSON, or key-value shorthand. Plot multi-series curves, error bars, linear/quadratic least-squares fits ($R^2$ + handwritten equation), millimeter or major grids, and ruled or three-line data tables fused with paper realism. |
| Personal glyph patches | Export the A4 collection template PDF from the **个人笔迹补丁** dialog, write digits `0-9`, common math symbols, and optional signature slots, then upload a photo or scan. Perspective rectification, background bleaching, and cell segmentation store a content-addressed patch pack locally; enable it in the style inspector to blend your own handwritten variants seamlessly (disabled by default). |

The three interface screenshots above show the designer, handwriting controls and split view. Drag the divider in split view to compare the same spot on the original and the rendered page.

### LaTeX reference

| Input | Meaning |
| --- | --- |
| `T_i^2`, `x_{i+1}` | Subscripts and superscripts. Group a multi-character index with braces. |
| `\frac{a}{b}`, `\sqrt{l/g}` | Fractions and square roots, including nested expressions. Use `x^{1/n}` for an nth root. |
| `\bar{T}`, `\hat{g}`, `\abs{x}` | Overbar, hat and absolute value. |
| `\sum_{i=1}^{n} T_i`, `\int_0^1 x dx`, `\prod_i a_i` | Sums, integrals and products with limits. |
| `\pi`, `\Delta`, `\leq`, `\approx`, `\sin` | Greek letters, relations and common functions. |
| `\begin{pmatrix}1&0\\0&2\end{pmatrix}` | `matrix`, `pmatrix` and `bmatrix` accept up to eight rows and columns. Separate columns with `&` and rows with `\\`. |

### Template files

The JSON example above can be imported into the two-page sample. Pages start at 1. Rectangles use `[left, top, right, bottom]` in PDF points measured from the top left. Each inch is 72 points. Give each region a unique ID. **导出模板** (Export template) saves geometry, the original PDF's `source_sha256`, and editable text under `contents`, including unfinished formulas. Import accepts this backup or a JSON object with separate `template` and `contents` fields. [Sample PDF, template and content](examples/README.md)

### CourseKit Ecosystem

InkDraft Studio works standalone and integrates with the broader open-source CourseKit ecosystem:

- **[coursekit-contracts](https://github.com/sqxart/coursekit-contracts)**: single source of truth for shared JSON Schemas (`AssignmentPacket`, `PromptEnvelope`, `CLIEnvelope`), golden fixtures, and exit codes `0..9`.
- **[exam-sprint-workbench](https://github.com/sqxart/exam-sprint-workbench)** (CourseHub): local-first course knowledge base and exam prep workbench that exports human-confirmed `AssignmentPacket` bundles and `PromptEnvelope` prompts for InkDraft Studio.

### Fonts, builds and licenses

The source repository and source archive ship without font binaries. The official Windows portable archive bundles two SHA-256-verified SIL OFL 1.1 fonts (Maoken YingBi KaiShu J `maoken` for Simplified Chinese body text and ChenYuluoyan `chenyuluoyan` for math/Latin) alongside `OFL.txt`. The catalog offers 18 SIL OFL 1.1 fonts on demand: 15 Simplified Chinese handwriting faces (Maoken YingBi KaiShu J, Yisu Huasha, YShi Written SC, Yisu Louhen, Jason Handwriting 8p / 2 / 9p, Yozai, Long Cang, Zhiyong Datong, Slide Xiaxing, Liu Jian Mao Cao, Zhi Mang Xing, BaoCanMou HuiTing, LXGW WenKai GB) and 3 math/Latin faces (ChenYuluoyan, Reenie Beanie, Gochi Hand). Place your own licensed files in `fonts/` or set `INKDRAFT_FONTS_DIR` to another writable folder. Catalog downloads require a connection. Installed fonts, previews and exports work offline. [Font sources and licenses](THIRD_PARTY_NOTICES.md)

For a Git checkout, install the Python requirements (include `.[desktop]` for the desktop `pywebview` window) and build the frontend with Node.js 22. The source release already includes the built frontend.

```sh
npm --prefix studio_app/frontend ci
npm --prefix studio_app/frontend run build
```

To build the Windows portable archive, run the commands below on x64 Windows. The script builds the frontend in a separate directory and writes `dist/InkDraftStudio-windows-x64.zip` along with its `.sha256` checksum. Pass `-SkipFrontendBuild` to package an existing frontend build.

```powershell
python -m pip install -e ".[desktop]" pyinstaller
powershell -ExecutionPolicy Bypass -File studio_app/packaging/build_windows_exe.ps1
```

InkDraft Studio is licensed under **GNU AGPL-3.0** (see [LICENSE](LICENSE)). PyMuPDF is likewise available under **AGPL-3.0 or an Artifex commercial license**. Before distributing an application or running it as a network service, review the corresponding-source requirements of GNU AGPL-3.0 or the terms of your commercial agreement. [PyMuPDF licensing](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright) · [Third-party notices](THIRD_PARTY_NOTICES.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Security Policy](SECURITY.md)
