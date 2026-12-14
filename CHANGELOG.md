# Changelog

本文件记录 InkDraft Studio 公开版本的主要变更。格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循 [Semantic Versioning](https://semver.org/lang/zh-CN/)。

## [1.0.9] - 2026-12-14

### Added
- **手绘坐标曲线图与实验数据记录表引擎**（`inkdraft_core/hand_chart.py`）：
  - 基于纯 `Pillow + NumPy` 2x 超采样渲染 300 DPI 透明 RGBA 图层，零新增重型依赖；
  - 支持 CSV、JSON 与键值简写输入，支持多组曲线、误差棒、线性与二次多项式最小二乘拟合（含 $R^2$ 与手写方程标注）、毫米坐标纸/主网格底纹，以及方格/三线手绘实验记录表；
  - 自由整页模式支持 ```` ```handchart ```` 与 ```` ```handtable ```` 代码块流式分页、横线吸附与纸墨物理光学融合；
  - 新增 `POST /api/handchart/preview` 接口及前端「手绘图表/实验表」生成器弹窗。
- **轻量个人笔迹补丁采集与融合**（`inkdraft_core/glyph_patch.py`）：
  - 一键生成带四角同心定位靶标与淡基线的 A4 采集纸 PDF，覆盖数字 `0-9`（每字 3 变体）、28 个高频数理符号（每符 2 变体）、4 个扩展符号及姓名/学号/自定义签名长格；
  - 复用透视纠偏与电子扫描去底漂白引擎自动切字、去噪裁剪并估算基线偏移，按内容寻址落盘至本机数据目录 `glyph_patches/<patch_id>/`；
  - `RenderOptions` / `FreeformLayoutOptions` 新增可选 `glyph_patch_id`（默认关闭、零漂移），开启后按确定性种子挑选本人笔迹变体随行着色与微旋转融合；
  - 新增 `/api/glyph-patches*` 全套接口及前端「个人笔迹补丁」采集管理弹窗。
- **开源工程与 CI 配套**：
  - 新增 `.github/workflows/ci.yml` 日常 PR/push 持续集成工作流（前端构建、公开包红旗审计与测试套件）；
  - 补齐 `CONTRIBUTING.md`、`SECURITY.md`、`CHANGELOG.md` 与 `.github/ISSUE_TEMPLATE/`，并在 `release.yml` 中纳入 `v1.0.9` 新增测试套件。

### Changed
- 更新中英文 `README.md`，补充 `v1.0.9` 新能力说明及与 `coursekit-contracts`、`exam-sprint-workbench` 的生态互链。

## [1.0.8] - 2026-12-07

### Added
- 首个公开发行版（Windows x64 便携桌面包、本地 Web 工作台、统一 `inkdraft` CLI 与 `skills/inkdraft/SKILL.md`）。
- **模板填空 / 贴答**与**自由整页作业**双模式工作台，支持 LaTeX 数学排版（`cases`、`aligned`、矩阵、三线表与跨页续表）、整篇书写节律 `page-flow-v2`、自然涂改、画布直操微调与严格预检门禁。
- **自定义纸张库与纯白保彩电子扫描引擎**：统一支持 `原图直用` / `实拍拉直` / `电子扫描版` / `保留环境` 四模式、逐行横线拉平与基线吸附（`snap_to_lines`）、300 DPI 空白纸导出及脱敏 `.inkpaper.zip` 分享包。
- **工程持久化与双轨 AI**：支持 `.inkdraft.json` v1.0 工程、IndexedDB 自动防丢草稿、本地风格预设库、`PromptEnvelope` 离线提示词复制与系统 Keyring 加密 BYOK。
- **契约兼容与发布审计**：锁定 `coursekit-contracts` v1.0 Schema 与 0~9 退出码、`AssignmentPacket` 人工确认门禁，以及 `scripts/build_public_release.py` 公开源码红旗审计流水线。
