"""管理用户字体目录，以固定摘要核对可下载的开源字体。"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import sys
import tempfile
import threading
from collections import OrderedDict
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path, PureWindowsPath
from string import ascii_letters, digits
from types import MethodType
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from .schemas import GlyphStyleOptions
if TYPE_CHECKING:
    from .engine import FontInk


_ROOT = Path(__file__).resolve().parents[1]
MAX_FONT_BYTES = 50 * 1024 * 1024
_HOSTS = {"raw.githubusercontent.com", "github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"}
_LOCK = threading.RLock()
_LOCAL = threading.local()
_DETAILS = OrderedDict()


def _entry(key, family, filename, role, style_tag, url, size, digest, internal, tilt, pen, height):
    return dict(id=key, family=family, display_name=family, filename=filename, role=role, style_tag=style_tag,
                license="SIL OFL 1.1", url=url, bytes=size, sha256=digest,
                default_profile=dict(internal_em=internal, tilt_deg=tilt, pen_em=pen,
                                     reference_height_em=height))


OPEN_FONT_CATALOG: list[dict] = [
    _entry("maoken", "猫啃硬笔楷书简体", "MaokenYingBiKaiShuJ_0.20.ttf", "zh", "经典硬笔楷书",
           "https://raw.githubusercontent.com/maoken-fonts/MaokenYingBiKaiShuJ/862082834f1f8686db122f20bebc69d2bd787467/MaokenYingBiKaiShuJ_0.20.ttf",
           6394236, "68fb84b7a7eb2c1ffab59e7b75c90176c95bc1a078c4a1f66bd516c60ac75e1a", .011, .35, .025, .90),
    _entry("yisuhuasha", "一粟·画沙", "YisuHuasha-Regular.otf", "zh", "极细随笔连笔",
           "https://github.com/zjlgdx/yisu-fonts/releases/download/v1.010/YisuHuasha-Regular.otf",
           18855160, "401e358e6efbd41eaeac8e9582d613d69261dbfcfac7259386b1bc4de123a287", .011, .40, .024, .88),
    _entry("yshiwritten", "写意体简体", "YShiWrittenSC-Regular.ttf", "zh", "0.5mm 清秀中性笔",
           "https://github.com/Steve-Yuu/YShi-Written/releases/download/v0.100/YShiWrittenSC-Regular.ttf",
           3994192, "a982a892e780da2736c77b991bf1d40aa059d2fab46ed9ee9e796b2aa04a3a34", .010, .35, .024, .90),
    _entry("yisulouhen", "一粟·漏痕", "YisuLouhen-Regular.otf", "zh", "日常饱满中性笔",
           "https://github.com/zjlgdx/yisu-fonts/releases/download/v1.010/YisuLouhen-Regular.otf",
           16718852, "c1a4fe5e33669ef851eaeba09ebd860e7dc9b9c34de60befb91a77b7ea4652c7", .011, .40, .025, .89),
    _entry("jason8p", "清松手写体 8·随性", "JasonHandwriting8p.ttf", "zh", "随性日常原子笔",
           "https://raw.githubusercontent.com/jasonhandwriting/JasonHandwriting/e488583c07077850aa4a2a6280baa20374cccde2/JasonHandwriting8p.ttf",
           9500240, "368e64b89d468f72986a576674f8a4344c464d4d3f4596c93fe6692c70c18743", .011, .40, .024, .90),
    _entry("jason2max", "清松手写体 2·秀气", "JasonHandwriting2-Regular.ttf", "zh", "秀气连笔 · 2.6万字",
           "https://raw.githubusercontent.com/max32002/JasonHandWritingFonts/4825ddcd2f7b01288c8a61001d524346c28128f6/tw/JasonHandwriting2-Regular.ttf",
           19785768, "67c4e65ee9a39b1f98af6cc418778e16c111284b636ed9d2c1904138797b6c5b", .010, .35, .024, .90),
    _entry("jason9p", "清松手写体 9·文青", "JasonHandwriting9p.ttf", "zh", "清瘦微草文青风",
           "https://raw.githubusercontent.com/jasonhandwriting/JasonHandwriting/e488583c07077850aa4a2a6280baa20374cccde2/JasonHandwriting9p.ttf",
           9815492, "e0ea1e62955008e065e1e5fc7186dd8f0ba87303987038f34fbffe5600c06c55", .010, .35, .023, .90),
    _entry("yozai", "悠哉字体", "Yozai-Regular.ttf", "zh", "温润日常手写 · 2.6万字",
           "https://github.com/lxgw/yozai-font/releases/download/v0.868/Yozai-Regular.ttf",
           15605374, "25071998a0fe6a72f54c235e714986d259633e5ff670b1a2b5e264387f3316ac", .010, .35, .025, .90),
    _entry("longcang", "龙藏体", "LongCang-Regular.ttf", "zh", "轻灵快写行楷",
           "https://raw.githubusercontent.com/google/fonts/47d54ca1ebb14fd864695f1d39dc734f39017c33/ofl/longcang/LongCang-Regular.ttf",
           5162508, "e5bf2c3f24ef2327c6f136d8f73e2f9dfdf44896fdbeb35a9515f44777bb91bc", .011, .45, .024, .88),
    _entry("zhiyongdatong", "智勇大同体", "ZhiyongDatongFont.ttf", "zh", "潇洒钢笔行书",
           "https://raw.githubusercontent.com/Joker9-Create/ZhiyongDatongFont/d657f47751ec204139d523e3c94a692b742b462d/ZhiyongDatongFont.ttf",
           5196288, "b35414887f9481417731be3bdfbfd5d0be4d4f7b8f6cae0743d52d838e11a1ec", .012, .45, .026, .88),
    _entry("slidexiaxing", "演示夏行楷", "Slidexiaxing-Regular.ttf", "zh", "舒展清秀行楷",
           "https://raw.githubusercontent.com/maoken-fonts/slidefont/e6a0d2bcef0501849178b8c55047d80e26c6fedb/fonts/Slidexiaxing-Regular.ttf",
           10073644, "fac1f0ec044b63aa45c0775c17a2f03cbf6427b4bd7b93da87dde9e7e2020cfc", .012, .40, .028, .88),
    _entry("liujianmaocao", "钟齐流江毛草", "LiuJianMaoCao-Regular.ttf", "zh", "高潦草连笔快写",
           "https://raw.githubusercontent.com/google/fonts/47d54ca1ebb14fd864695f1d39dc734f39017c33/ofl/liujianmaocao/LiuJianMaoCao-Regular.ttf",
           4951804, "cab396b91a5b7c0b4005a35891180d06e6751f5ac261fe680aec65c1ae209033", .012, .50, .024, .88),
    _entry("zhimangxing", "钟齐志莽行书", "ZhiMangXing-Regular.ttf", "zh", "豪放手写行书",
           "https://raw.githubusercontent.com/google/fonts/47d54ca1ebb14fd864695f1d39dc734f39017c33/ofl/zhimangxing/ZhiMangXing-Regular.ttf",
           4063532, "644e0cae9b40f0b10ab729a01bd32032e3973bac22be3dccae01bf6ae7fde969", .012, .50, .030, .88),
    _entry("baocanmou", "包参谋慧庭手写体", "BaoCanMouHuiTing-Regular.ttf", "zh", "0.7mm 饱满签字笔",
           "https://raw.githubusercontent.com/baocanmou/baocanmou-huiting/0df0f3e7daf8a18cf8668276720a1b8c8e9fa651/fonts/ttf/BaoCanMouHuiTing-Regular.ttf",
           22375904, "7f12a7136449b904ad66ec3a49101fc3d49674d3b729134d18d1c6d8dad9022c", .011, .40, .028, .88),
    _entry("lxgwwenkaigb", "霞鹜文楷 GB", "LXGWWenKaiGB-Regular.ttf", "zh", "工整学霸楷书 · 4.7万字",
           "https://raw.githubusercontent.com/lxgw/LxgwWenkaiGB/20aa2b45ba613e011f101f767ea11395577bf8af/fonts/TTF/LXGWWenKaiGB-Regular.ttf",
           26170696, "5561d48097d92e5ab99fe7b1459d381bbcdff533bfc479207b089c6860c3990e", .009, .30, .024, .90),
    _entry("chenyuluoyan", "辰宇落雁体", "ChenYuluoyan-2.0-Thin.ttf", "math", "首选数学与英数",
           "https://raw.githubusercontent.com/Chenyu-otf/chenyuluoyan_thin/6e36815b0bec9f4f948298698d00b27a5f0b65c1/ChenYuluoyan-2.0-Thin.ttf",
           9522140, "1289e42a6d1ec995d0cb23aee89efc69fc95749fbd54a610057a3e992dc453db", .008, .25, .022, .85),
    _entry("reenie", "Reenie Beanie", "ReenieBeanie.ttf", "math", "细笔英文手写",
           "https://raw.githubusercontent.com/google/fonts/47d54ca1ebb14fd864695f1d39dc734f39017c33/ofl/reeniebeanie/ReenieBeanie.ttf",
           147036, "0ea608aa325bf9e11c9590cc0b63dcf7cd215e270784f1ebbe6fad4927b31ff8", .008, .25, .025, .82),
    _entry("gochi", "Gochi Hand", "GochiHand-Regular.ttf", "math", "饱满英文手写",
           "https://raw.githubusercontent.com/google/fonts/47d54ca1ebb14fd864695f1d39dc734f39017c33/ofl/gochihand/GochiHand-Regular.ttf",
           37352, "c46b029ab4846b2935e301af0b2cf85a1d74d2858e6a33636a3e64cf3cc4696b", .008, .25, .025, .82),
]
_BY_ID = {row["id"]: row for row in OPEN_FONT_CATALOG}
_BY_HASH = {row["sha256"]: row for row in OPEN_FONT_CATALOG}
_SYMBOLS = "αβγδεθλμπρσφωΔΣΩ±×÷≤≥≈≠∞∫∑∏√−°·∴∵⇒⇔←→∥∅⊥∠△∧∨¬…⋯∼∗"
# 固定摘要的十八个目录版本对正文探针和全部英数的覆盖已随清单核对。
_CATALOG_CJK_COUNTS = dict(
    maoken=120, yisuhuasha=120, yshiwritten=120, yisulouhen=120, jason8p=120, jason2max=120,
    jason9p=120, yozai=120, longcang=120, zhiyongdatong=120, slidexiaxing=120, liujianmaocao=120,
    zhimangxing=120, baocanmou=120, lxgwwenkaigb=120, chenyuluoyan=94, reenie=0, gochi=0,
)
_COMMON = "".join(dict.fromkeys(
    "的一是不了在人有我他这中大来上国个到说们为子和你地出道也时年得就那要下以生会自着去之过家学对可她里后小么心多天而能好都然没日于起还发成事只作当想看文无开手十用主行方又如前所本见经头面公同三已老从动长知民样现分将外间数记录实验测量周期误差摆线长度重力加速度平均值"))[:120]


def get_fonts_dir(override: Path | None = None, *, data_dir: Path | str | None = None) -> Path:
    """解析字体目录；默认使用用户数据目录并从发行包初始化公开字体。"""
    from .project_store import get_user_data_dir

    configured = override or os.environ.get("INKDRAFT_FONTS_DIR")
    directory = (Path(configured) if configured else get_user_data_dir(data_dir) / "fonts").resolve()
    if directory.is_relative_to(_ROOT / "assets"):
        raise ValueError("请选择独立的工作室字体目录")
    directory.mkdir(parents=True, exist_ok=True)
    if not configured:
        roots = (_ROOT,)
        if getattr(sys, "frozen", False):
            roots = (Path(getattr(sys, "_MEIPASS", _ROOT)), Path(sys.executable).resolve().parent)
        for font_id in ("maoken", "chenyuluoyan"):
            entry = _BY_ID[font_id]
            target = _path(directory, entry["filename"])
            if target.exists():
                continue
            # 只导入清单确认的 OFL 二进制，安装包中其余字体不参与初始化。
            for root in roots:
                source = root / "fonts" / target.name
                if not source.is_file() or source.stat().st_size != entry["bytes"]:
                    continue
                data = source.read_bytes()
                if hashlib.sha256(data).hexdigest() == entry["sha256"]:
                    try:
                        _atomic_save(target, data, overwrite=False)
                    except FileExistsError:
                        pass  # 另一入口已写入同名文件。
                    break
    return directory


def _path(directory, filename):
    if (not isinstance(filename, str) or PureWindowsPath(filename).name != filename
            or re.search(r'[<>:"/\\|?*\x00-\x1f]', filename) or filename.startswith(".")
            or re.match(r"^(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])\s*\.", filename, re.I)
            or Path(filename).suffix.lower() not in (".ttf", ".otf")):
        raise ValueError("字体名必须是单个合法的 .ttf 或 .otf 文件名")
    path = directory / filename
    if path.is_symlink() or path.resolve().parent != directory:
        raise ValueError("字体路径不能指向目录外")
    return path


def _stamp(path):
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino


def _inspect(data):
    from fontTools.pens.boundsPen import BoundsPen
    from fontTools.ttLib import TTFont

    try:
        with TTFont(io.BytesIO(data)) as font:
            if font.flavor or "cmap" not in font or not font.getBestCmap():
                raise ValueError
            glyphs = font.getGlyphSet()
            cmap = font.getBestCmap()
            for name in dict.fromkeys(cmap.values()):
                if name == ".notdef" or name not in glyphs:
                    continue
                pen = BoundsPen(glyphs)
                glyphs[name].draw(pen)
                if pen.bounds is not None:
                    break
            else:
                raise ValueError
            family = font["name"].getBestFamilyName() if "name" in font else None
            return family or "未命名字体", frozenset(cmap)
    except Exception as exc:
        raise ValueError("字体损坏或缺少有效的字符映射与字形") from exc


def _role_fields(role, cjk, ascii_ratio, has_han=False):
    if role is None:
        if cjk >= .6:
            role = "mixed" if ascii_ratio >= .8 else "zh"
        else:
            role = "zh" if has_han and ascii_ratio < .8 else "math"
    labels = {"zh": "中文正文", "math": "数学 / 英数", "mixed": "中文 + 数学通用"}
    return dict(role=role, role_label=labels[role], recommended_for_body=cjk >= .6 or has_han,
                recommended_for_math=ascii_ratio >= .8, cjk_coverage=round(cjk, 2),
                ascii_coverage=round(ascii_ratio, 2))


def _details(path):
    with _LOCK:
        path = _path(path.parent, path.name)
        key = (path, _stamp(path))
        if key in _DETAILS:
            _DETAILS.move_to_end(key)
            return _DETAILS[key]
        data = path.read_bytes()
    family, cmap = _inspect(data)
    digest = hashlib.sha256(data).hexdigest()
    entry = _BY_HASH.get(digest)
    canonical = entry and path == path.with_name(entry["filename"])
    info = dict(id=entry["id"] if canonical else path.name, filename=path.name, family=family,
                display_name=entry["family"] if entry else family,
                style_tag=entry["style_tag"] if entry else "",
                size_bytes=len(data), sha256=digest, installed=True, verified_hash=bool(entry),
                source="catalog" if entry else "custom")
    info.update(_role_fields(entry["role"] if canonical else None,
                             _coverage(_COMMON, cmap)["ratio"], _coverage(ascii_letters + digits, cmap)["ratio"],
                             not canonical and any(0x3400 <= cp <= 0x9fff for cp in cmap)))
    with _LOCK:
        _DETAILS[key] = info, cmap
        if len(_DETAILS) > 64:
            _DETAILS.popitem(last=False)
    return info, cmap


def _font_files(directory):
    with _LOCK:
        return sorted((p for p in directory.iterdir() if p.suffix.lower() in (".ttf", ".otf")
                       and not p.is_symlink() and p.is_file()), key=lambda p: p.name.casefold())


def _installed_files(directory):
    files = {}
    for path in _font_files(directory):
        try:
            files[path] = _details(path)[0].copy()
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            files[path] = None
    return files


def list_installed_fonts(fonts_dir=None):
    """按文件名列出目录内可用字体，略过其他文件及损坏字体。"""
    return [row for row in _installed_files(get_fonts_dir(fonts_dir)).values() if row is not None]


def list_catalog_with_status(fonts_dir=None):
    """合并清单与本地状态，并附上用户拖入的字体。"""
    directory = get_fonts_dir(fonts_dir)
    files = _installed_files(directory)
    installed = {row["id"]: row for row in files.values() if row is not None}
    rows = []
    for entry in OPEN_FONT_CATALOG:
        state = installed.pop(entry["id"], dict(installed=False, verified_hash=False,
                                                size_bytes=0, source="catalog"))
        conflict = directory / entry["filename"] in files and not state["installed"]
        coverage = _role_fields(entry["role"], _CATALOG_CJK_COUNTS.get(entry["id"], 0) / len(_COMMON),
                                float(entry["id"] in _CATALOG_CJK_COUNTS))
        rows.append({**entry, **coverage, **state, "filename_conflict": conflict, "default_profile": entry["default_profile"].copy()})
    rows.extend(installed.values())
    return sorted(rows, key=lambda row: (not row["recommended_for_body"], row["role"] == "math"))


def _atomic_save(path, data, *, overwrite=True):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        pending = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            pending.unlink(missing_ok=True)
            raise
    try:
        if overwrite:
            os.replace(pending, path)
        elif os.name == "nt":
            os.rename(pending, path)  # Windows 在目标已存在时拒绝重命名。
        else:
            os.link(pending, path)
    finally:
        pending.unlink(missing_ok=True)


def _check_url(url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in _HOSTS or parsed.username is not None or parsed.port not in (None, 443):
        raise ValueError("字体下载地址不在允许的 HTTPS 来源中")
    return url


class _CatalogRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, _check_url(newurl))


def download_catalog_font(font_id, fonts_dir, *, timeout=60):
    """校验本地镜像或固定网络来源，只安装到空缺的目标文件名。"""
    if font_id not in _BY_ID:
        raise ValueError("未知的开源字体编号")
    entry = _BY_ID[font_id]
    path = _path(get_fonts_dir(fonts_dir), entry["filename"])

    def matches(data):
        return len(data) == entry["bytes"] and hashlib.sha256(data).hexdigest() == entry["sha256"]

    def installed():
        try:
            existing = _path(path.parent, path.name).read_bytes()
        except FileNotFoundError:
            return None
        if not matches(existing):
            raise ValueError(f"同名字体文件 {path.name} 发生冲突，SHA-256 与清单不符，已保留现有文件")
        return _details(path)[0].copy()

    with _LOCK:
        current = installed()
        if current is not None:
            return current
    data = None
    for folder in filter(None, os.environ.get("INKDRAFT_OFL_MIRROR_DIRS", "").split(";")):
        mirror = Path(folder.strip()).resolve()
        assets = _ROOT / "assets"
        if mirror.is_relative_to(assets) and mirror not in (assets / "fonts", assets / "hardpen_sources"):
            continue
        candidate = mirror / entry["filename"]
        if candidate.is_symlink() or not candidate.is_file() or candidate.stat().st_size != entry["bytes"]:
            continue
        candidate_data = candidate.read_bytes()
        if matches(candidate_data):
            data = candidate_data
            break
    if data is None:
        with build_opener(_CatalogRedirect()).open(_check_url(entry["url"]), timeout=timeout) as response:
            _check_url(response.geturl())
            data = response.read(entry["bytes"] + 1)
        if not matches(data):
            raise ValueError("开源字体文件长度或 SHA-256 校验失败")
    with _LOCK:
        current = installed()
        if current is not None:
            return current
        try:
            _atomic_save(path, data, overwrite=False)
        except FileExistsError:
            # 其他进程也可能在本次检查与提交之间写入字体目录。
            current = installed()
            if current is None:
                raise ValueError("同名字体文件刚刚发生变化，请重试")
            return current
        return _details(path)[0].copy()


def upload_user_font(filename: str, content: bytes, fonts_dir: Path) -> dict:
    """检查扩展名、字形与字节大小，原子安装用户选择的字体。"""
    path = _path(get_fonts_dir(fonts_dir), filename)
    if not isinstance(content, bytes) or not 0 < len(content) <= MAX_FONT_BYTES:
        raise ValueError("字体内容须为非空字节，且不超过 50 MB")
    _inspect(content)
    with _LOCK:
        _atomic_save(path, content)
        return _details(path)[0].copy()


def _by_id(font_id, directory):
    entry = _BY_ID.get(font_id)
    path = _path(directory, entry["filename"] if entry else font_id)
    info, cmap = _details(path)
    if entry and info["sha256"] != entry["sha256"]:
        raise ValueError("已安装文件与所选开源字体摘要不符")
    return path, info, cmap


def delete_user_font(font_id: str, fonts_dir: Path) -> bool:
    """仅删除字体目录内指定的文件。"""
    with _LOCK:
        directory = get_fonts_dir(fonts_dir)
        try:
            path = _by_id(font_id, directory)[0] if font_id in _BY_ID else _path(directory, font_id)
            path.unlink()
        except FileNotFoundError:
            return False
        return True


def _coverage(probe, cmap):
    covered = [ch for ch in probe if ord(ch) in cmap]
    return dict(total=len(probe), covered=covered, missing=[ch for ch in probe if ord(ch) not in cmap],
                ratio=len(covered) / len(probe) if probe else 1.0)


def doctor_fonts(fonts_dir: Path, font_id: str | None = None, probe_text: str | None = None) -> dict:
    """报告依赖可用性、真实码位覆盖及用户探针的缺字。"""
    dependencies = {name: find_spec(name) is not None
                    for name in ("pymupdf", "reportlab", "fontTools", "numpy", "PIL")}
    try:
        from .math_weight import dependency
        dependency()
    except (ImportError, ValueError):
        dependencies["pyclipper"] = False
    else:
        dependencies["pyclipper"] = True
    directory = get_fonts_dir(fonts_dir)
    paths = ([_path(directory, _BY_ID.get(font_id, {}).get("filename", font_id))] if font_id is not None else
             _font_files(directory))
    rows = []
    for path in paths:
        try:
            _, info, cmap = _by_id(font_id if font_id is not None else path.name, directory)
            missing = _coverage(dict.fromkeys(probe_text or ""), cmap)["missing"]
            rows.append(dict(info, healthy=True, codepoint_count=len(cmap), chinese=_coverage(_COMMON, cmap),
                             ascii=_coverage(ascii_letters + digits, cmap), math=_coverage(_SYMBOLS, cmap),
                             missing_chars=missing))
        except FileNotFoundError:
            rows.append(dict(filename=path.name, healthy=False, error="字体文件不存在"))
        except OSError:
            rows.append(dict(filename=path.name, healthy=False, error="无法读取字体文件"))
        except (ValueError, ImportError) as exc:
            rows.append(dict(filename=path.name, healthy=False, error=str(exc)))
    return dict(dependencies=dependencies, fonts=rows)


_SYMBOL_SCALES = {"∑": 0.74, "∏": 0.84, "≤": 0.72, "≥": 0.72, "λ": 1.30}
_THIN_SYMBOLS = frozenset("∑")
_THIN_TARGET_AREA = 0.65


class _SelectiveSymbolInk:
    """为借用的非 ASCII 数学符号去多余描边、做比例协调，并在可用时通过 pyclipper 减细 ∑。"""

    def __init__(self, providers):
        self._by_char = {ch: provider for chars, provider in providers for ch in chars}
        self.signature = tuple((p.profile["font_sha256"], chars) for chars, p in providers)
        primary = providers[0][1]
        self.path, self.profile, self.calibration = primary.path, primary.profile, primary.calibration

    def raw(self, ch):
        """读取当前符号所属字源的原始轮廓。"""
        provider = self._by_char.get(ch)
        return provider.raw(ch) if provider else None

    def glyph(self, ch, size, seed, natural=1, preview=False, math_mode=False):
        """按已核对的字源分派符号。"""
        return self._by_char[ch].glyph(ch, size, seed, natural, preview, math_mode)


def _has_clipper():
    from .math_weight import dependency

    try:
        dependency()
    except (ImportError, ValueError):
        return False
    return True


def _style_provider(provider, style, role, clipper, *, symbol_chars=""):
    """在独立字源上校准字面和笔重，拓扑保护失败时沿用该字原轮廓。"""
    from .math_weight import FilledWeightInk

    profile = provider.profile
    height = style[f"{role}_reference_height_em"]
    if height is not None:
        provider.calibration *= height / profile.get("reference_height_em", .90)
        profile["reference_height_em"] = height
    for name in ("internal_em", "tilt_deg"):
        value = style[f"{role}_{name}"]
        if value is not None:
            profile[name] = value
    outline = profile.get("outline_em", 0.0)
    profile["outline_em"] = outline
    ratio = style[f"{role}_weight_ratio"]
    width = style["math_width_scale"] if role == "math" and not symbol_chars else 1.
    thin_chars = None
    if _THIN_SYMBOLS.intersection(symbol_chars) and ratio == 1:
        ratio, thin_chars = _THIN_TARGET_AREA, _THIN_SYMBOLS
    weighted = None
    if clipper and ratio < 1:
        thin_profile = dict(profile, outline_em=0, weight_target_area_ratio=ratio)
        weighted = FilledWeightInk(provider.path, thin_profile, provider.pen_paths)
        weighted.calibration = provider.calibration
    if weighted is None and width == 1:
        return False

    def glyph(self, ch, size, seed, natural=1, preview=False, math_mode=False):
        box = None
        if weighted and (thin_chars is None or ch in thin_chars) and self.raw(ch):
            try:
                box = weighted.glyph(ch, size, seed, natural, preview, math_mode)
            except ValueError:
                pass
            else:
                for shape in box.shapes:
                    shape.outline_width = size * outline
                for record in box.records:
                    record["outline_pt"] = size * outline
        if box is None:
            box = type(self).glyph(self, ch, size, seed, natural, preview, math_mode)
        if width != 1 and box.shapes:
            box = replace(box, width=box.width * width, shapes=[
                replace(shape, contours=[points * (width, 1.) for points in shape.contours])
                for shape in box.shapes])
        return box

    provider.glyph = MethodType(glyph, provider)
    return weighted is not None


def safe_symbol_text(text, source):
    """首选原字和已核准的符号字源，仅替换确实缺失的等价字符。"""
    for ch, alternative in (("⋯", "…"), ("∼", "~"), ("∗", "*")):
        if ch in text and not source.raw(ch) and ch not in source.symbol_chars:
            if (source.raw(alternative) or alternative in source.symbol_chars
                    or alternative in (source.profile.get("shared_symbol_chars") or ())):
                text = text.replace(ch, alternative)
    return text


def _catalog_symbol_fallbacks(directory: Path, exclude_paths: set[Path], needed: str) -> list[tuple[Path, str]]:
    """按目录顺序从已安装且经哈希校验的开源字体中，为仍缺失的非 ASCII 数学符号寻找受控回退。"""
    if not needed:
        return []
    remaining = list(dict.fromkeys(needed))
    picks: list[tuple[Path, str]] = []
    for entry in OPEN_FONT_CATALOG:
        cand = directory / entry["filename"]
        if cand in exclude_paths or cand.is_symlink() or not cand.is_file():
            continue
        try:
            if cand.stat().st_size != entry["bytes"]:
                continue
            info, cmap = _details(cand)
        except (OSError, ValueError):
            continue
        if info["sha256"] != entry["sha256"]:
            continue
        covered = "".join(c for c in remaining if ord(c) in cmap)
        if covered:
            picks.append((cand, covered))
            remaining = [c for c in remaining if c not in covered]
            if not remaining:
                break
    return picks


def _basic_symbol_paths():
    """目录字体均无原字可借时，用明确的数学笔画构造这些基础符号。"""
    head = [[.59, .20], [.95, .50], [.59, .80]]
    left_head = [[1 - x, y] for x, y in head]
    bars = [[[.16, y], [.81, y]] for y in (.38, .62)]
    axis = [[.05, .50], [.95, .50]]
    ring = [[.48 + .32 * math.cos(i * math.pi / 12), .48 + .40 * math.sin(i * math.pi / 12)]
            for i in range(25)]

    def dots(points):
        return [[[x, y], [x + .012, y + .025]] for x, y in points]

    return {
        "⇒": [*bars, head], "⇔": [*bars, head, left_head],
        "→": [axis, head], "←": [axis, left_head],
        "∅": [ring, [[.10, .92], [.86, .04]]], "¬": [[[.08, .42], [.85, .42], [.85, .68]]],
        "∴": dots([(.43, .20), (.10, .72), (.77, .72)]),
        "∵": dots([(.10, .20), (.77, .20), (.43, .72)]),
        "∧": [[[.06, .77], [.43, .19], [.83, .77]]],
        "∨": [[[.06, .19], [.43, .77], [.83, .19]]],
        "∥": [[[x, .15], [x - .08, .85]] for x in (.30, .63)],
        "⊥": [[[.47, .15], [.47, .78]], [[.10, .78], [.84, .78]]],
        "∠": [[[.75, .16], [.08, .76], [.88, .76]]],
        "△": [[[.45, .12], [.07, .79], [.84, .79], [.45, .12]]],
        "…": dots([(.08, .51), (.45, .51), (.82, .51)]),
        "*": [[[.40, .15], [.40, .72]], [[.12, .29], [.68, .58]], [[.12, .58], [.68, .29]]],
    }


def _make_ink(body, math_path, overrides, directory, style, clipper):
    from .engine import FontInk, attach_math_font

    paths = json.loads(Path(__file__).with_name("pen_paths_public.json").read_text(encoding="utf-8"))
    info, body_map = _details(body)
    entry = _BY_HASH.get(info["sha256"], OPEN_FONT_CATALOG[0])
    profile = dict(entry["default_profile"], id=info["id"])
    profile.update(overrides)
    if style["body_outline_em"]:
        profile["outline_em"] = style["body_outline_em"]
    ink = FontInk(body, profile, paths)
    body_thinning = _style_provider(ink, style, "body", clipper)
    math_info, math_map = _details(math_path)
    chen = math_info["sha256"] == _BY_ID["chenyuluoyan"]["sha256"]
    attach_math_font(ink, math_path, allow_shared_symbols=True, shared_symbol_chars="−",
                     math_source_id="chen-legible" if chen else None)
    source = ink.math_ink
    source.profile["outline_em"] = style["math_outline_em"]
    for key in ("rule_em", "rule_min_pt", "pen_em"):
        source.profile[key] *= style["math_rule_scale"]
    op_scale = style["large_op_scale"]
    scales = dict(source.profile.get("glyph_scale", {}))
    for ch in "∑∏":
        scales[ch] = scales.get(ch, 1.) * op_scale
    source.profile["glyph_scale"] = scales
    # 只为明确列出的符号查其他字源，不从其他字体补汉字或英数。
    wanted = [c for c in _SYMBOLS + "\u0302" if c != "−" and ord(c) not in math_map]
    body_chars = "".join(c for c in wanted if ord(c) in body_map)
    picks = [(body, body_chars)] if body_chars else []
    picks.extend(_catalog_symbol_fallbacks(directory, {body, math_path},
                                          "".join(c for c in wanted if c not in body_chars)))
    providers = []
    symbol_thinning = []
    for path, chars in picks:
        sym_profile = {k: v for k, v in source.profile.items() if k != "font_sha256"}
        ref = "0123456789" if set(chars) <= {"\u0302", "·", "…", "⋯", "°"} else chars
        sym_scales = {**scales, **_SYMBOL_SCALES}
        for ch in "∑∏":
            sym_scales[ch] = _SYMBOL_SCALES[ch] * op_scale
        sym_profile.update(id="math-symbol-ofl-" + path.stem, reference_glyphs=ref, glyph_scale=sym_scales)
        provider = FontInk(path, sym_profile, {})
        if _style_provider(provider, style, "math", clipper, symbol_chars=chars):
            symbol_thinning.append(chars)
        providers.append((chars, provider))
    if providers:
        source.symbol_ink = _SelectiveSymbolInk(providers)
        source.symbol_chars = frozenset(source.symbol_ink._by_char)
    # 明确的笔形只补目录组合；纯自定义字体继续按实际字源报告缺字。
    extra_paths = _basic_symbol_paths() if info["verified_hash"] or math_info["verified_hash"] else {}
    source.pen_paths = {**source.pen_paths, **extra_paths}
    source.profile["shared_symbol_chars"] = ["−", *extra_paths]
    math_thinning = _style_provider(source, style, "math", clipper)
    ink.studio_style_signature = (tuple(sorted(style.items())), tuple(sorted(overrides.items())),
                                  clipper, body_thinning, math_thinning, tuple(symbol_thinning))
    ink.studio_glyph_style = style
    # 原生均值横线按来源编号采样等号笔宽，自定义字源用其摘要标识。
    ink.math_ink.profile.setdefault("source_id", math_info["sha256"])
    return ink


def render_font_signature(ink):
    """标识本次渲染的正文、数学字体、符号字源及可选个人笔迹补丁。"""
    symbols = ink.math_ink.symbol_ink
    base = (ink.profile["font_sha256"], ink.math_ink.profile["font_sha256"],
            symbols.signature if symbols else (), ink.studio_style_signature)
    patch_id = getattr(ink, "glyph_patch_id", None)
    if patch_id:
        return (*base, patch_id, getattr(ink, "glyph_patch_sha256", None))
    return base


def load_studio_ink(body_font_id: str, math_font_id: str | None, fonts_dir: Path,
                    style_overrides: dict | None = None, glyph_style: dict | None = None) -> FontInk:
    """按路径和文件版本缓存字源，每个线程独享原生引擎的可变字形状态。"""
    overrides = {} if style_overrides is None else style_overrides
    if not isinstance(overrides, dict) or overrides.keys() - {"internal_em", "tilt_deg", "pen_em", "reference_height_em", "outline_em"}:
        raise ValueError("不支持的字体样式参数")
    for name, value in overrides.items():
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0 or name == "reference_height_em" and value == 0:
            raise ValueError(f"字体参数 {name} 必须为有效非负数，参考高度必须大于零")
    style = GlyphStyleOptions.model_validate({} if glyph_style is None else glyph_style).model_dump()
    clipper = _has_clipper()
    with _LOCK:
        directory = get_fonts_dir(fonts_dir)
        body = _by_id(body_font_id, directory)[0]
        math_path = _by_id(math_font_id, directory)[0] if math_font_id else body
        candidates = (directory / entry["filename"] for entry in OPEN_FONT_CATALOG)
        fallback_sig = tuple((p.name, _stamp(p)) for p in candidates
                             if p not in (body, math_path) and not p.is_symlink() and p.is_file())
        key = (body, _stamp(body), math_path, _stamp(math_path), tuple(sorted(overrides.items())),
               tuple(sorted(style.items())), clipper, fallback_sig)
        if getattr(_LOCAL, "key", None) != key:
            _LOCAL.ink = _make_ink(body, math_path, overrides, directory, style, clipper)
            _LOCAL.key = key
        return _LOCAL.ink
