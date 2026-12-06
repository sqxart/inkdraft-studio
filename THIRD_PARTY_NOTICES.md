# InkDraft Studio 第三方通知 / Third-party notices

本项目自身源码遵循 **GNU Affero General Public License v3.0 (AGPL-3.0)**（完整正文见根目录 [LICENSE](LICENSE)）。源码发布包包含网页构建、契约目录、依赖清单和下载字体所需的元数据。Windows 便携版还包含 Python 解释器及运行库。以下许可分别适用于所列组件。

The project itself is licensed under **GNU AGPL-3.0** (see [LICENSE](LICENSE)). The source archive includes the built web UI, locked contracts, and font catalog metadata. The Windows archive also includes Python and its runtime dependencies. Consult the upstream license for each component and the notices accompanying the exact wheels and npm packages used for a build.

## Python 运行依赖

`requirements.txt` 给出直接依赖的版本范围。PyMuPDF 与底层 MuPDF 适用 **GNU AGPL-3.0 / Artifex 商业双许可**。对外分发便携程序或提供网络服务时，请按实际使用的许可核查相应源码提供、版权声明等要求。商业授权由 Artifex 单独提供。[PyMuPDF 许可说明](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright) · [Artifex 授权](https://artifex.com/licensing/) · [AGPL-3.0 正文](https://www.gnu.org/licenses/agpl-3.0.html)

| 组件 | 用途 | 许可和来源 |
| --- | --- | --- |
| CPython | Windows 便携解释器和标准库 | PSF License Version 2，随附模块另有声明。[Python 许可](https://docs.python.org/3/license.html) |
| PyMuPDF、MuPDF | 读取 PDF、叠加页面、栅格化、导出 PNG | AGPL-3.0 或商业许可。[Artifex](https://artifex.com/licensing/) |
| NumPy | 笔迹点列和页面像素计算 | 主项目 BSD-3-Clause。发行轮包还含其他许可组件，如 OpenBLAS。以对应轮包的 `LICENSE` 及附录为准。[NumPy](https://github.com/numpy/numpy/blob/main/LICENSE.txt) |
| fontTools | 读取字体名称、字符映射和轮廓 | MIT。[fontTools](https://github.com/fonttools/fonttools/blob/main/LICENSE) |
| ReportLab | 绘制矢量叠加层 | BSD 系列，见发行包 `license.txt`；其附带的字体有独立条款。[ReportLab](https://www.reportlab.com/dev/open_source/) |
| Pillow | 图像读写、元数据检查 | MIT-CMU（历史 PIL/Secret Labs 条款）；各编解码库另有许可。[Pillow](https://pillow.readthedocs.io/en/stable/about.html#license) |
| FastAPI | 本机 HTTP 接口 | MIT。[FastAPI](https://github.com/fastapi/fastapi/blob/master/LICENSE) |
| Starlette | 路由、响应、静态资源和测试客户端，后端直接使用 | BSD-3-Clause。[Starlette](https://github.com/encode/starlette/blob/master/LICENSE.md) |
| Uvicorn | ASGI 服务 | BSD-3-Clause。[Uvicorn](https://github.com/encode/uvicorn/blob/master/LICENSE.md) |
| Pydantic、pydantic-core | 请求结构及字段校验 | MIT。[Pydantic](https://github.com/pydantic/pydantic/blob/main/LICENSE) · [pydantic-core](https://github.com/pydantic/pydantic-core) |
| pywebview | Windows 独立桌面窗口与原生文件对话框 | BSD-3-Clause。[pywebview](https://github.com/r0x0r/pywebview/blob/master/LICENSE) |
| pythonnet、clr-loader | Python 与 .NET / WebView2 桥接层 | MIT。[pythonnet](https://github.com/pythonnet/pythonnet/blob/master/LICENSE) |
| keyring、pywin32-ctypes | 可选 BYOK 凭据的系统安全密钥环存储 | MIT / BSD-3-Clause。[keyring](https://github.com/jaraco/keyring/blob/main/LICENSE) |
| httpx | 可选 BYOK 客户端 HTTP 调用与契约测试 | BSD-3-Clause。[HTTPX](https://github.com/encode/httpx/blob/master/LICENSE.md) |
| pyclipper 1.4.0（可选） | 减细回退字体的求和号轮廓。未安装时使用去除多余描边的原轮廓。 | Python 封装 MIT，底层 Clipper 采用 Boost Software License 1.0。[pyclipper](https://github.com/fonttools/pyclipper) |

Python 依赖按平台解析。下表覆盖运行、测试和打包环境中的其余依赖。便携包内的 `_internal/licenses/PYTHON_COMPONENTS.md` 记录该次构建收集到的 Python 发行包版本，同目录按包保存上游提供的许可文件。源码环境可用 `python -m pip inspect` 导出安装版本及元数据。Python 轮包带入的原生库和数据文件仍适用其中附带的许可。

| 用途 | 包与许可 |
| --- | --- |
| ASGI、网络和文本 | anyio、h11、charset-normalizer、annotated-doc 采用 MIT。Click、idna 采用 BSD-3-Clause。Windows 终端使用的 colorama 采用 BSD-3-Clause。 |
| 公式解析与桌面运行时 | lark 采用 MIT；pywebview 与 pythonnet 运行时涉及的 bottle、proxy-tools 采用 MIT，cffi 采用 MIT-0，pycparser 采用 BSD-3-Clause。 |
| 类型和观测 | annotated-types、typing-inspection 采用 MIT。typing-extensions 采用 PSF-2.0。opentelemetry-api 采用 Apache-2.0。 |
| 测试与契约校验 | pytest、iniconfig、pluggy、six 采用 MIT。Pygments 采用 BSD-2-Clause。HTTPX、httpcore 与 python-dateutil 采用 BSD-3-Clause。arrow 与 tzdata 采用 Apache-2.0。certifi 的证书集合采用 MPL-2.0。jsonschema、jsonschema-specifications、referencing、attrs、rpds-py、jsonpointer、rfc3339-validator、rfc3986-validator、rfc3987-syntax、isoduration、fqdn、uri-template、webcolors 等契约校验依赖分别采用 MIT / BSD / Apache-2.0 / ISC 等非 GPL 许可。 |
| Windows 单目录打包 | PyInstaller 主体采用 GPL-2.0-or-later，含引导程序分发例外，部分文件采用 Apache-2.0。pyinstaller-hooks-contrib 依文件采用 GPL 系列及其例外或 Apache-2.0。[PyInstaller 许可与例外](https://pyinstaller.org/en/stable/license.html) · [社区钩子](https://github.com/pyinstaller/pyinstaller-hooks-contrib) |
| 构建工具 | altgraph、pefile、setuptools 采用 MIT。pywin32-ctypes 采用 BSD-3-Clause。packaging 可按 Apache-2.0 或 BSD-2-Clause 使用。 |

## 网页与构建工具

源码 ZIP 和 Windows 便携包的 `licenses/frontend/` 随附网页运行依赖的上游许可正文。解压后可离线查阅 `react/LICENSE`、`react-dom/LICENSE`、`scheduler/LICENSE` 和 `lucide-react/LICENSE`。

`studio_app/frontend/package-lock.json` 记录每个 npm 包的确切版本、下载地址、完整性摘要和许可。下列分组包含锁文件中的直接及间接依赖，平台名称不同的本机二进制按包前缀列出。Node.js 22 和 npm 用于编译。最终网页由 Python 提供，无需启动 Node.js 服务。[Node.js 许可和组件清单](https://github.com/nodejs/node/blob/main/LICENSE) · [npm CLI 许可](https://github.com/npm/cli/blob/latest/LICENSE)

| 直接依赖 | 用途 | 许可和来源 |
| --- | --- | --- |
| react、react-dom | 工作台与浏览器视图 | MIT，Facebook, Inc. and its affiliates。[React](https://github.com/facebook/react/blob/main/LICENSE) |
| lucide-react | 工具栏及检查器图标 | ISC，Lucide Contributors；源自 Feather 的图标保留 Cole Bemis 的 MIT 声明。[Lucide / Feather](https://lucide.dev/license) |
| typescript | 类型检查和编译 | Apache-2.0。[TypeScript](https://github.com/microsoft/TypeScript/blob/main/LICENSE.txt) |
| vite、@vitejs/plugin-react | 前端构建与 React 转换 | MIT。[Vite](https://github.com/vitejs/vite/blob/main/LICENSE.md) · [React 插件](https://github.com/vitejs/vite-plugin-react) |
| @types/react、@types/react-dom | TypeScript 类型声明 | MIT。[DefinitelyTyped](https://github.com/DefinitelyTyped/DefinitelyTyped/blob/master/LICENSE) |

| 其余锁定包 | 许可 |
| --- | --- |
| `@babel/` 下的 code-frame、compat-data、core、generator、helper-compilation-targets、helper-globals、helper-module-imports、helper-module-transforms、helper-plugin-utils、helper-string-parser、helper-validator-identifier、helper-validator-option、helpers、parser、plugin-transform-react-jsx-self、plugin-transform-react-jsx-source、template、traverse、types | MIT |
| `@jridgewell/` 下的 gen-mapping、remapping、resolve-uri、sourcemap-codec、trace-mapping；`@rolldown/pluginutils` | MIT |
| esbuild 和 `@esbuild/*` 平台包，rollup 和 `@rollup/rollup-*` 平台包 | MIT |
| `@types/` 下的 babel__core、babel__generator、babel__template、babel__traverse、estree、prop-types | MIT |
| browserslist、convert-source-map、csstype、debug、escalade、fdir、fsevents、gensync、js-tokens、jsesc、json5、loose-envify、ms、nanoid、node-releases、picomatch、postcss、react-refresh、scheduler、tinyglobby、update-browserslist-db | MIT |
| electron-to-chromium、lru-cache、picocolors、semver、yallist | ISC |
| baseline-browser-mapping | Apache-2.0 |
| source-map-js | BSD-3-Clause |
| caniuse-lite 浏览器兼容性数据 | CC-BY-4.0。[数据来源及署名](https://github.com/browserslist/caniuse-lite/blob/main/LICENSE) |

## 十八款可选开源字体

以下十八款字体（15 款全谱系中文手写正文 + 3 款数学与英数）均采用 **SIL Open Font License 1.1**。工作室按用户选择下载指定版本，核对文件大小与 SHA-256 后写入字体目录。公开源码仓库不打包字体二进制。Windows 绿色便携包仅附带通过文件名与 SHA-256 白名单校验的 SIL OFL 1.1 字体，以包内 `SOURCE.md` 和 `fonts/` 实存为准，并随附完整的 `OFL.txt`。再分发字体软件时须随附版权声明与 OFL 正文，并留意保留字体名称。使用字体生成的文档可自行选择文档许可。[SIL OFL 1.1 正文](https://openfontlicense.org/open-font-license-official-text/)

| 字体 / Family | 清单 ID | 工作室用途 | 上游与许可文件 |
| --- | --- | --- | --- |
| 猫啃硬笔楷书简体 / Maoken YingBi KaiShu J | `maoken` | 中文正文，经典硬笔楷书 | [猫啃字体 / OFL.txt](https://github.com/maoken-fonts/MaokenYingBiKaiShuJ/blob/862082834f1f8686db122f20bebc69d2bd787467/OFL.txt) |
| 一粟·画沙 / Yisu Huasha | `yisuhuasha` | 中文正文，极细随笔连笔 | [yisu-fonts / LICENSE](https://github.com/zjlgdx/yisu-fonts/blob/main/LICENSE) |
| 写意体简体 / YShi Written SC | `yshiwritten` | 中文正文，0.5mm 清秀中性笔 | [YShi-Written / LICENSE](https://github.com/Steve-Yuu/YShi-Written/blob/main/LICENSE) |
| 一粟·漏痕 / Yisu Louhen | `yisulouhen` | 中文正文，日常饱满中性笔 | [yisu-fonts / LICENSE](https://github.com/zjlgdx/yisu-fonts/blob/main/LICENSE) |
| 清松手写体 8·随性 / Jason Handwriting 8p | `jason8p` | 中文正文，随性日常原子笔 | [JasonHandwriting / README](https://github.com/jasonhandwriting/JasonHandwriting) |
| 清松手写体 2·秀气 / Jason Handwriting 2 (Max 补字) | `jason2max` | 中文正文，秀气连笔 2.6 万字 | [JasonHandWritingFonts / SIL OFL 1.1](https://github.com/max32002/JasonHandWritingFonts/blob/4825ddcd2f7b01288c8a61001d524346c28128f6/SIL_Open_Font_License_1.1.txt) |
| 清松手写体 9·文青 / Jason Handwriting 9p | `jason9p` | 中文正文，清瘦微草文青风 | [JasonHandwriting / README](https://github.com/jasonhandwriting/JasonHandwriting) |
| 悠哉字体 / Yozai | `yozai` | 中文正文，温润日常手写 2.6 万字 | [lxgw/yozai-font / OFL.txt](https://github.com/lxgw/yozai-font/blob/main/OFL.txt) |
| 龙藏体 / Long Cang | `longcang` | 中文正文，轻灵快写行楷 | [Google Fonts / OFL.txt](https://github.com/google/fonts/blob/main/ofl/longcang/OFL.txt) |
| 智勇大同体 / Zhiyong Datong | `zhiyongdatong` | 中文正文，潇洒钢笔行书 | [ZhiyongDatongFont / LICENSE.txt](https://github.com/Joker9-Create/ZhiyongDatongFont/blob/d657f47751ec204139d523e3c94a692b742b462d/LICENSE.txt) |
| 演示夏行楷 / Slide Xiaxing | `slidexiaxing` | 中文正文，舒展清秀行楷 | [演示字体系列 / OFL.txt](https://github.com/maoken-fonts/slidefont/blob/e6a0d2bcef0501849178b8c55047d80e26c6fedb/OFL.txt) |
| 钟齐流江毛草 / Liu Jian Mao Cao | `liujianmaocao` | 中文正文，高潦草连笔快写 | [Google Fonts / OFL.txt](https://github.com/google/fonts/blob/main/ofl/liujianmaocao/OFL.txt) |
| 钟齐志莽行书 / Zhi Mang Xing | `zhimangxing` | 中文正文，豪放手写行书 | [Zhi Mang Xing Project Authors / OFL.txt](https://github.com/google/fonts/blob/main/ofl/zhimangxing/OFL.txt) |
| 包参谋慧庭手写体 / BaoCanMou HuiTing | `baocanmou` | 中文正文，0.7mm 饱满签字笔 | [baocanmou-huiting / OFL.txt](https://github.com/baocanmou/baocanmou-huiting/blob/0df0f3e7daf8a18cf8668276720a1b8c8e9fa651/OFL.txt) |
| 霞鹜文楷 GB / LXGW WenKai GB | `lxgwwenkaigb` | 中文正文，工整学霸楷书 4.7 万字 | [lxgw/LxgwWenkaiGB / OFL.txt](https://github.com/lxgw/LxgwWenkaiGB/blob/20aa2b45ba613e011f101f767ea11395577bf8af/OFL.txt) |
| 辰宇落雁体 / ChenYuluoyan | `chenyuluoyan` | 数学与英数，2.0 Thin | [Chenyu-otf / license.txt](https://github.com/Chenyu-otf/chenyuluoyan_thin/blob/6e36815b0bec9f4f948298698d00b27a5f0b65c1/license.txt) |
| Reenie Beanie | `reenie` | 数学与英数，细笔英文手写 | [James Grieshaber / OFL.txt](https://github.com/google/fonts/blob/main/ofl/reeniebeanie/OFL.txt) |
| Gochi Hand | `gochi` | 数学与英数，饱满英文手写 | [Juan Pablo del Peral / OFL.txt](https://github.com/google/fonts/blob/main/ofl/gochihand/OFL.txt) |

For the pinned font URLs, byte counts and SHA-256 digests, see the catalog in `inkdraft_core/font_registry.py`. A font added by drag and drop retains its author's own terms. Check those terms before sharing the font file.
