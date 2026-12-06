---
name: inkdraft
description: InkDraft Studio 统一手写作业与实验报告排版渲染技能。用于查询可用手写字风、校验并渲染 AssignmentPacket v1.0 或 Markdown/LaTeX 手写稿为高保真手写 PDF、渲染 PromptEnvelope v1.0，以及对自定义字体执行覆盖率审计与参数标定。
license: AGPL-3.0-or-later
compatibility: Python 3.11+ (inkdraft CLI)
---

# InkDraft Studio Agent Skill

`inkdraft` 是面向 CPU-only 环境的手写作业与实验报告矢量渲染引擎 CLI。所有子命令均支持 `--json` 参数，严格按 `coursekit/cli-envelope v1.0` 输出 UTF-8（无 BOM）结构化 JSON，并严格遵循 0~9 退出码规范。

## 1. 核心安全门禁（必读）

1. **AssignmentPacket 人工确认门禁（Exit Code 7）**：
   - 使用 `inkdraft render --packet <dir>` 消费上游交接包时，**仅接受** `stage == "solved"` 且 `review.human_confirmed == true` 的已确认作业包。
   - 若处于 `questions_only`、`draft` 或 `review.human_confirmed != true`，CLI 会立即拒绝渲染并返回退出码 **`7`（`PACKET_NOT_READY`）**，不得绕过。
2. **契约与路径隔离门禁（Exit Code 6）**：
   - 严禁篡改 `contracts/` 目录内的 Schema。
   - `packet.json` 内所有素材相对路径不得包含 `..`、`.`、反斜杠、盘符或符号链接/目录联接；违反者返回退出码 **`6`（`CONTRACT_INVALID`）**。
3. **不覆盖原件原则**：
   - `--out` 指定的输出 PDF 路径不得与输入模板、原图或 `--packet` 内任何资产路径相同。

## 2. 子命令速查（推荐一律附带 `--json`）

### 2.1 查询可用字风与纸张预设 (`styles`)

```bash
inkdraft styles --json
inkdraft styles --fonts-dir ./fonts --json
```

返回 `installed`（已安装字体与 `cjk_coverage` / `ascii_coverage`）、`catalog`（18 套 SIL OFL 开源字风目录）、`native_math_sources`、`paper_presets`（`none`, `white-paper`, `lined-paper`, `grid-paper`）与 `imaging_presets`（`none`, `clean-scan`, `desk-photo`）。

### 2.2 渲染 AssignmentPacket 或手写稿 (`render`)

```bash
# 渲染已人工确认的 AssignmentPacket v1.0（自由整页或 template_overlay 模式）
inkdraft render --packet ./my_packet --out ./output/homework.pdf --paper lined-paper --imaging clean-scan --strict --json

# 直接渲染 Markdown + LaTeX 手写稿
inkdraft render --input ./homework.md --out ./output/homework.pdf --style maoken --math-style chenyuluoyan --paper grid-paper --imaging clean-scan --json

# 模板区域叠加渲染（配合 --template 与空白底图 --pdf）
inkdraft render --input ./content.json --template ./template.json --pdf ./blank_sheet.pdf --out ./output/filled.pdf --strict --json
```

关键参数：
- `--strict`：开启严格预检门禁。若存在缺字（`MISSING_GLYPHS`）或区域溢出（`OVERFLOW`），拒绝输出 PDF 并返回错误信封（非 `--strict` 模式下允许输出草稿）。
- `--style` / `--math-style`：分别指定中文正文与数学/英数字风 ID；缺省时正文优先选择全字库简体手写体（如 `maoken`），数学辅字风优先配对 `chenyuluoyan`。
- `--paper` / `--imaging`：叠加真实纸纹与扫描/桌面俯拍（`clean-scan` / `desk-photo`）成像融合。

### 2.3 渲染 PromptEnvelope v1.0 (`prompt-render`)

```bash
inkdraft prompt-render --envelope ./prompt_envelope.json --out ./prompt.md --json
```

按确定性模板将 `coursekit/prompt-envelope v1.0` 渲染为可直接复制给网页端免费 AI 的 Markdown 提示词。若信封包含敏感信息或 Schema 非法，返回退出码 `6`。

### 2.4 自定义字体覆盖率审计与标定 (`font-audit`)

```bash
inkdraft font-audit --font ./custom_font.ttf --pack-id my-handwriting --label "我的手写体" --out ./font_report.json --json
```

输出 `cjk_coverage`、`ascii_coverage`、缺失常用汉字列表，以及可直接用于手写引擎的 `public_profile` 标定参数。

## 3. 退出码对照表（0~9）

| 退出码 | `status` | `error.type` | 含义与处理建议 |
|---|---|---|---|
| `0` | `ok` | `null` | 成功完成，`data` 包含渲染/审计结果 |
| `1` | `error` | `INTERNAL` | 未预期内部错误，检查输入文件完整性与 stderr |
| `2` | `error` | `USAGE` | 参数错误、LaTeX 语法错误、内容超限或输出路径冲突 |
| `3` | `error` | `AUTH_CHALLENGE` | 保留码（外部认证挑战） |
| `4` | `error` | `ANTI_SPIDER` | 保留码（反爬受阻） |
| `5` | `error` | `BUSY` | 保留码（资源忙） |
| `6` | `error` | `CONTRACT_INVALID` | Schema 校验失败、路径穿越、软链逃逸或含敏感键 |
| `7` | `error` | `PACKET_NOT_READY` | `AssignmentPacket` 未完成解题或 `review.human_confirmed != true` |
| `8` | `error` | `DEPENDENCY_MISSING` | 字体目录缺少可用 `.ttf/.otf` 字体或必要依赖缺失 |
| `9` | `partial` | `PARTIAL` | 部分成功（保留码） |

## 4. 字风审计与排版避坑指南

1. **简体中文正文切勿误选仅数学/繁体覆盖字体**：
   - `chenyuluoyan`（辰宇落雁体）常用简体覆盖率约 `0.78`，仅推荐作为 `--math-style` 数学与英数辅字风；
   - 中文正文请优先使用 `maoken`（`cjk_coverage = 1.0`）或其他 `role == "zh"` 全字库字体，避免触发 `MISSING_GLYPHS` 警告。
   - 导入未知 `.ttf`/`.otf` 前先跑一次 `inkdraft font-audit --font <file> --json`，确认 `cjk_coverage >= 0.95` 再投入长篇作业渲染。
2. **Markdown + LaTeX 规范写法**：
   - 每道大题以 `## 第N题` 开头；行内公式用 `$...$`，独立公式用 `$$...$$`。
   - 支持 `\begin{cases}...\end{cases}`、`\begin{aligned}`/`align`/`gather`、`\vec{...}`、`\sqrt[n]{...}`、`\lim_{...}`，以及 Markdown 表格 / `\begin{tabular}` 三线表。
   - 避免在正文中残留 `**加粗**`、`---` 分割线或外层 ```markdown 代码围栏（可先经前端「整理」或 `normalize_ai_markdown` 清洗）。
3. **超页与溢出处理**：
   - 若 `render --json` 返回 `data.overflow_check.overflow_warnings`（如 `OVERFLOW` / `CLIPPED` / `AUTO_SCALED`），可调小 `text_size_pt` / `leading_pt`，或通过 `condense_overflow` `PromptEnvelope` 精简冗长过渡文字后再渲染。
4. **隐私与合规边界**：
   - 严禁在 `PromptEnvelope`、`.inkdraft.json` 或日志中写入任何 API Key、口令或个人隐私信息。
   - 渲染结果仅用于辅助整理与学习记录，不得用于代考或违规提交。
