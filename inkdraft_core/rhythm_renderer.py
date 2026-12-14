"""在左上原点的页面坐标中排版，共享预检和矢量叠加的实际墨迹。"""

import hashlib
import io
import math
import random
import re
import threading
import zipfile
from dataclasses import dataclass, replace

import numpy as np
import pymupdf
from reportlab.pdfgen import canvas

from .engine import Box, CLOSING, PHRASES, FontInk, Shape, draw_box, hpack, math_box, stable_seed
from .math_nodes import normalize_math
from .latex_parser import LatexParseError, compile_region_content
from .font_registry import safe_symbol_text
from .schemas import GlyphStyleOptions, check_template_workload
from .strikethrough import STRIKE_STYLES, build_strikethrough_shapes, resolve_strike_style


_RHYTHM = dict(lean_deg=(.9, 0, 4.), lean_corr=(.72, 0, .98),
               arc_amp_pt=(2.2, 0, 10.), word_cluster=(.65, 0, 1.8),
               optical_gap=(.85, 0, 1.5), tempo_gain=(.05, 0, .25),
               left_margin_drift_pt=(2.4, 0, 14), letter_spacing_em=(0., -.16, .45))
_COLORS = {"ink-blue-black": (.075, .125, .18), "ink-navy": (.06, .14, .29)}
_PADDING = .8
_PDF_LOCK = threading.RLock()
_MAX_PAGE_EDGE_PT = 5000
_MAX_PAGE_PIXELS = 25_000_000
_MAX_ZIP_PIXELS = 100_000_000
_STRIP_HEIGHT_PX = 256
DEFAULT_EXPORT_DPI = 200


def default_leading_pt(size_pt):
    return size_pt * 1.65


def normalize_source_sha256(value):
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        raise ValueError("模板摘要须为 64 位 SHA-256 十六进制字符串")
    return value.lower()


def _page_pixels(rect, dpi):
    width, height = rect.width, rect.height
    if not (10 <= width <= _MAX_PAGE_EDGE_PT and 10 <= height <= _MAX_PAGE_EDGE_PT):
        raise ValueError(f"PDF 单页宽高须在 10 到 {_MAX_PAGE_EDGE_PT} pt 之间")
    if type(dpi) is not int or dpi < 1:
        raise ValueError("分辨率须为正整数")
    # 先判断面积下界，再将 DPI 换算成浮点数和实际像素边长。
    if dpi <= 72 * math.sqrt(_MAX_PAGE_PIXELS / (width * height)):
        pixels = math.ceil(width * dpi / 72) * math.ceil(height * dpi / 72)
        if pixels <= _MAX_PAGE_PIXELS:
            return pixels
    raise ValueError(f"当前分辨率超过单页 {_MAX_PAGE_PIXELS} 像素预算")


def _has_certification_signature(doc):
    pdf = pymupdf.mupdf.PdfDocument(doc.this)
    if pdf.pdf_trailer().pdf_dict_getp("Root/Perms/DocMDP").pdf_is_dict():
        return True
    # 有些文档仅在签名值中声明认证变换。按 PDF 对象读取，以便解析间接引用。
    for xref in range(1, doc.xref_length()):
        signature = pdf.pdf_load_object(xref)
        if signature.pdf_dict_gets("FT").pdf_to_name() == "Sig":
            signature = signature.pdf_dict_gets("V")
        if signature.pdf_dict_gets("Type").pdf_to_name() != "Sig":
            continue
        contents = signature.pdf_dict_gets("Contents")
        size = contents.pdf_to_str_len()
        if not size or not contents.pdf_objcmp(pymupdf.mupdf.pdf_new_string("\0" * size, size)):
            continue
        references = signature.pdf_dict_gets("Reference")
        for index in range(references.pdf_array_len()):
            ref = references.pdf_array_get(index)
            permission = ref.pdf_dict_getp("TransformParams/P")
            if (ref.pdf_dict_gets("TransformMethod").pdf_to_name() == "DocMDP"
                    and permission.pdf_is_int() and permission.pdf_to_int() in (1, 2, 3)):
                return True
    return False


def fillable_page_rects(doc):
    if doc.is_encrypted or doc.needs_pass:
        raise ValueError("PDF 已加密，无法保留原有密码保护进行填写")
    if not doc.permissions & pymupdf.PDF_PERM_MODIFY:
        raise ValueError("原 PDF 未授予修改权限，无法填写")
    if doc.metadata.get("encryption"):
        raise ValueError("PDF 已加密，填写时无法保留原有加密策略")
    if not 1 <= len(doc) <= 200:
        raise ValueError("PDF 页数须在 1 到 200 之间")
    if _has_certification_signature(doc):
        raise ValueError("该 PDF 包含已签署的数字认证签名，不允许叠加页面内容，请使用未签名的原始空白模板")
    rects = []
    for page in doc:
        rect = page.rect
        _page_pixels(rect, DEFAULT_EXPORT_DPI)
        rects.append(rect)
    return rects


def _number(value, low, high, label):
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError(f"{label} 须为 {low} 到 {high} 之间的有限数")
    return value


def _switch(value, label):
    if type(value) is not bool:
        raise ValueError(f"{label} 须为布尔值")
    return value


def _options(options, ink=None):
    if not isinstance(options, dict):
        raise ValueError("排版选项须为字典")
    preset = options.get("preset", "screen")
    if preset not in ("screen", "print"):
        raise ValueError("未知的墨色预设")
    color = options.get("ink_color", "ink-black")
    if color not in ("ink-black", *_COLORS):
        raise ValueError("未知的墨水颜色")
    seed = options.get("seed", 20261202)
    if type(seed) is not int:
        raise ValueError("随机种子须为整数")
    natural = _number(options.get("naturalness", 1.), 0, 2., "自然度")
    rhythm = options.get("rhythm", {})
    strike = options.get("strikethrough", {})
    if not isinstance(rhythm, dict) or not isinstance(strike, dict):
        raise ValueError("节律与涂改选项须为字典")
    r = {key: _number(rhythm.get(key, default), low, high, key)
         for key, (default, low, high) in _RHYTHM.items()}
    r["enabled"] = _switch(rhythm.get("enabled", True), "节律开关")
    s = dict(enabled=_switch(strike.get("enabled", False), "涂改开关"),
             rate=_number(strike.get("rate", .03), 0, .25, "涂改概率"),
             max_per_region=strike.get("max_per_region", 1), style=strike.get("style", "mixed"))
    if type(s["max_per_region"]) is not int or not 0 <= s["max_per_region"] <= 8:
        raise ValueError("每区涂改数须为 0 到 8 之间的整数")
    if s["style"] not in STRIKE_STYLES:
        raise ValueError("未知的涂改笔画")
    style = options.get("glyph_style", getattr(ink, "studio_glyph_style", {}))
    glyph_style = GlyphStyleOptions.model_validate(style).model_dump()
    patch_id = options.get("glyph_patch_id")
    if patch_id is not None:
        if not isinstance(patch_id, str) or not patch_id.strip():
            patch_id = None
        else:
            from .glyph_patch import validate_patch_id
            patch_id = validate_patch_id(patch_id.strip())
    return dict(seed=seed, glyph_style=glyph_style, naturalness=natural, rhythm=r, strikethrough=s,
                ink_color=color, glyph_patch_id=patch_id,
                color=_COLORS.get(color, (.14, .15, .16) if preset == "screen" else (.04, .045, .05)),
                pen_weight=1.0 if preset == "screen" else 1.12)


def _region_rect(coords, page_rect=None):
    if (not isinstance(coords, (list, tuple)) or len(coords) != 4
            or not all(type(v) in (int, float) and 0 <= v <= _MAX_PAGE_EDGE_PT for v in coords)):
        return None
    rect = pymupdf.Rect(coords)
    if rect.is_empty or page_rect is not None and not page_rect.contains(rect):
        return None
    return rect


def _validate(config, page_rects=None, digest=None):
    """按填写区下标保留局部错误，无法可靠定位保护区时停止整份模板叠加。"""
    errors = []

    def error(message, index=None, status="INVALID_REGION"):
        errors.append(dict(message=message, index=index, status=status))

    if not isinstance(config, dict):
        error("模板配置须为字典")
        return errors
    count = config.get("page_count")
    if type(count) is not int or count < 1:
        error("页数须为正整数")
        return errors
    if page_rects is not None and len(page_rects) != count:
        error("模板页数与原 PDF 不符")
    try:
        source = normalize_source_sha256(config.get("source_sha256"))
        if source is not None and digest is not None and source != digest:
            error("模板摘要与原 PDF 不符")
    except ValueError as exc:
        error(str(exc))
    ids, fills, protected = {}, [], []
    for key in ("regions", "protected_regions"):
        rows = config.get(key, [] if key == "protected_regions" else None)
        if not isinstance(rows, list):
            error(f"{key} 须为区域列表")
            continue
        for i, row in enumerate(rows):
            index = i if key == "regions" else None
            if not isinstance(row, dict):
                error("区域配置须为字典", index)
                continue
            identifier = row.get("id")
            if not isinstance(identifier, str) or not identifier.strip():
                error("区域缺少有效编号", index)
            elif identifier in ids:
                error(f"区域编号重复：{identifier}", index)
                error(f"区域编号重复：{identifier}", ids[identifier])
            else:
                ids[identifier] = index
            page, coords = row.get("page"), row.get("rect")
            if type(page) is not int or not 1 <= page <= count or page_rects is not None and page > len(page_rects):
                error("区域页码超出范围", index)
                continue
            rect = _region_rect(coords, page_rects[page - 1] if page_rects is not None else None)
            if rect is None:
                error("区域须有四个有限坐标，且非空并位于页面内", index)
                continue
            if key == "protected_regions":
                protected.append((page, rect, identifier))
                continue
            if row.get("kind", "text") not in ("math", "text"):
                error("未知的填写区类型", i)
            for field, limit in (("size_pt", _MAX_PAGE_EDGE_PT), ("leading_pt", default_leading_pt(_MAX_PAGE_EDGE_PT))):
                if field in row and (type(row[field]) not in (int, float) or not 0 < row[field] <= limit):
                    error(f"{field} 须为不超过 {limit:g} pt 的正数", i)
            fills.append((page, rect, i))
    for page, rect, index in fills:
        for protected_page, guard, name in protected:
            if page == protected_page and rect.intersects(guard):
                error(f"填写区与保护区 {name} 相交", index, "INTERSECTS_PROTECTED")
    return errors


def validate_template_config(config: dict, pdf_bytes: bytes | None = None) -> dict:
    """校验模板；提供原 PDF 时同时校验摘要、页数和实际页面边界。"""
    if isinstance(config, dict):
        try:
            check_template_workload(config)
        except ValueError as exc:
            errors = [dict(message=str(exc), index=None, status="INVALID_REGION")]
            return dict(valid=False, ok=False, errors=errors)
    if pdf_bytes is None:
        errors = _validate(config)
    else:
        with _PDF_LOCK, pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
            errors = _validate(config, fillable_page_rects(doc), hashlib.sha256(pdf_bytes).hexdigest())
    return dict(valid=not errors, ok=not errors, errors=errors)


def _bounds(box, weight):
    """按每条轮廓自己的笔宽计算边界，包含淡墨误字和划改线。"""
    batches = {}
    for shape in box.shapes:
        radius = max(shape.stroke, shape.outline_width) * weight / 2
        batches.setdefault(radius, []).extend(shape.contours)
    if not batches:
        return (0., 0., 0., 0.)
    lows, highs = [], []
    for radius, contours in batches.items():
        points = np.concatenate(contours)
        lows.append(points.min(axis=0) - radius)
        highs.append(points.max(axis=0) + radius)
    return tuple(float(v) for v in (*np.min(lows, axis=0), *np.max(highs, axis=0)))


@dataclass
class _Unit:
    box: Box
    text: str
    group: int
    bounds: tuple


# 英文单词和数字整体断行，汉字按词组关系调节间距。
_WORDS = set(PHRASES) | set("实验 测量 周期 摆长 摆球 重力 加速度 相对 不确定度 平均 重复 经过 数据 计时 记录".split())
_TOKEN = re.compile(r"[A-Za-z0-9]+(?:['’.-][A-Za-z0-9]+)*|[^\S\n]+|" +
                    "|".join(re.escape(w) for w in sorted(_WORDS, key=lambda w: (-len(w), w))) + r"|.", re.S)


def _han(ch):
    return len(ch) == 1 and "\u3400" <= ch <= "\u9fff"


class _Layout:
    def __init__(self, row, ink, options):
        self.width = row["rect"][2] - row["rect"][0]
        self.height = row["rect"][3] - row["rect"][1]
        self.size = row.get("size_pt", 14)
        self.leading = row.get("leading_pt", default_leading_pt(self.size))
        self.ink = ink
        self.math_size = self.size * options["glyph_style"]["math_size_ratio"]
        self.natural = options["naturalness"]
        self.seed = stable_seed(options["seed"] if self.natural else 0, row["id"])
        self.rhythm = options["rhythm"]
        self.strength = self.natural if self.rhythm["enabled"] else 0.
        self.strike = options["strikethrough"]
        self.weight = options["pen_weight"]
        self.missing = set()
        self.lines = []
        self.group = 0

    def unit(self, box, text=""):
        self.missing.update(r["char"] for r in box.records if r.get("source") == "MISSING_PREVIEW")
        return _Unit(box, text, self.group, _bounds(box, self.weight))

    def formula(self, ast):
        seed = stable_seed(self.seed, "公式", self.group)
        source = self.ink.math_ink
        # 原生帽号会严格取字；预览要同时保留基字及所有缺字诊断。
        def preview_marks(item):
            if isinstance(item, str):
                return safe_symbol_text(item, source)
            if isinstance(item, tuple):
                # 常用的上标小圆也可用当前字源自带的度号表示。
                if item[0] == "sup" and item[2] == "∘" and not source.raw("∘") and source.raw("°"):
                    return [preview_marks(item[1]), "°"]
                if item[0] == "hat" and not source.raw("\u0302") and "\u0302" not in source.symbol_chars:
                    self.missing.add("\u0302")
                    return ("sup", preview_marks(item[1]), "\u0302")
                if item[0] == "bar" and not source.raw("="):
                    self.missing.add("=")
                    return [preview_marks(item[1]), "="]
                return tuple(preview_marks(child) for child in item)
            if isinstance(item, list):
                return [preview_marks(child) for child in item]
            return item
        node = preview_marks(normalize_math(ast))
        return self.unit(math_box(node, self.ink, self.math_size, seed, self.natural, preview=True))

    def gap(self, previous, unit):
        if not previous:
            return 0.
        size = self.size
        base = size * .08
        if not self.strength:
            return base
        air = previous.box.width - previous.bounds[2] + unit.bounds[0]
        optical = (size * .05 - air) * self.rhythm["optical_gap"] if previous.box.shapes and unit.box.shapes else 0.
        cluster = (-.05 if previous.group == unit.group else .025) * size * self.rhythm["word_cluster"]
        return max(-min(previous.box.width, unit.box.width) * .3,
                   base + self.strength * (optical + cluster + size * self.rhythm["letter_spacing_em"]))

    def positions(self, units, final=False):
        cursor = 0.
        previous = None
        positions = []
        for i, unit in enumerate(units):
            gap = self.gap(previous, unit)
            if final and i:
                gap += self.size * self.rhythm["tempo_gain"] * self.strength * i / max(1, len(units) - 1)
            cursor += gap
            positions.append(cursor)
            cursor += unit.box.width
            previous = unit
        return positions, cursor

    def text_unit(self, piece, index):
        seed = stable_seed(self.seed, self.group, index)
        if not piece.isascii() or len(piece) == 1 or piece.isspace():
            return self.unit(self.ink.run(piece, self.size, seed, self.natural, preview=True), piece)
        # 单词内也按字形侧边和整体字距排版，换行时仍将整个词作为一盒。
        letters = [self.unit(self.ink.run(ch, self.size, stable_seed(seed, i), self.natural, preview=True), ch)
                   for i, ch in enumerate(piece)]
        positions, width = self.positions(letters)
        baseline = max(letter.box.baseline for letter in letters)
        box = Box(width, baseline + max(letter.box.height - letter.box.baseline for letter in letters), baseline)
        for x, letter in zip(positions, letters):
            placed = letter.box.shifted(x, baseline - letter.box.baseline)
            box.shapes.extend(placed.shapes)
            box.records.extend(placed.records)
        return self.unit(box, piece)

    def wrap(self, units):
        """按最终字距预留段末加速，避头标点已与前一个单元成组。"""
        line, used = [], 0.
        available = self.width - 2 * _PADDING
        # 先按普通行精确断行，仅最后一行使用段末加速。
        for unit in units:
            gap = self.gap(line[-1], unit) if line else 0.
            if line and used + gap + unit.box.width > available:
                self.lines.append(("text", line))
                line, used, gap = [], 0., 0.
            line.append(unit)
            used += gap + unit.box.width
        if line:
            if len(line) > 1 and self.positions(line, True)[1] > available:
                self.lines.append(("text", line[:-1]))
                line = line[-1:]
            self.lines.append(("final", line))

    def paragraphs(self, segments):
        units = []
        after_newline = False
        for segment in segments:
            kind = segment["kind"]
            if kind == "newline":
                if units:
                    self.wrap(units)
                elif after_newline or not self.lines:
                    self.lines.append(("blank", []))
                units = []
                after_newline = True
                continue
            after_newline = False
            if kind == "display_math":
                self.wrap(units)
                units = []
                self.group += 1
                self.lines.append(("display", [self.formula(segment["math"])]))
            elif kind == "inline_math":
                self.group += 1
                units.append(self.formula(segment["math"]))
            else:
                for token in _TOKEN.findall(segment["text"]):
                    self.group += 1
                    pieces = token if _han(token[0]) else [token]
                    for i, piece in enumerate(pieces):
                        unit = self.text_unit(piece, i)
                        if piece in CLOSING and units:
                            previous = units[-1]
                            combined = hpack([previous.box, unit.box], self.size * .035)
                            units[-1] = replace(previous, box=combined, bounds=_bounds(combined, self.weight))
                        else:
                            units.append(unit)
        self.wrap(units)
        if after_newline:
            self.lines.append(("blank", []))

    def corrections(self):
        config = self.strike
        changes = []
        if not (self.natural and config["enabled"] and config["rate"] and config["max_per_region"]):
            return changes
        candidates, letters = [], []
        for line_no, (kind, line) in enumerate(self.lines):
            if kind not in ("text", "final"):
                continue
            visible = False
            for index, unit in enumerate(line):
                if _han(unit.text) and not unit.text.isnumeric() and self.ink.raw(unit.text):
                    letters.append(unit.text)
                    if visible:
                        candidates.append((line_no, index))
                visible |= bool(unit.box.shapes)
        if not candidates:
            return changes
        rng = random.Random(stable_seed(self.seed, "涂改"))
        candidates = [candidate for candidate in candidates if rng.random() < config["rate"]]
        rng.shuffle(candidates)
        previous_style = None
        for line_no, index in candidates:
            kind, line = self.lines[line_no]
            correct = line[index]
            choices = [c for c in dict.fromkeys(letters) if c != correct.text]
            if not choices:
                choices = [c for c in "大小多少左右日月" if c != correct.text and self.ink.raw(c)]
            if not choices:
                continue
            wrong = self.ink.run(rng.choice(choices), self.size, rng.randrange(2**32), self.natural)
            for shape in wrong.shapes:
                shape.ink_delta = .09
            x0, y0, x1, y1 = _bounds(wrong, self.weight)
            style = resolve_strike_style(config["style"], rng, previous_style)
            wrong.shapes.extend(build_strikethrough_shapes(x0, y0, x1, y1, self.size, rng, style, self.natural))
            box = hpack([wrong, correct.box], self.size * .10)
            line[index] = replace(correct, box=box, bounds=_bounds(box, self.weight))
            if self.positions(line, kind == "final")[1] > self.width - 2 * _PADDING:
                line[index] = correct
                continue
            previous_style = style
            changes.append((line, index, correct))
            if len(changes) == config["max_per_region"]:
                break
        return changes

    def compose(self):
        """以同一基线拼行，刚性旋转整行；用实际墨迹预留行间和四周净空。"""
        top, last_bottom = _PADDING, 0.
        lean, drift = 0., 0.
        rng = random.Random(self.seed)
        shapes = []
        for kind, units in self.lines:
            if kind == "blank":
                top += self.leading
                continue
            r = self.rhythm
            corr = r["lean_corr"]
            lean = max(-1., min(1., corr * lean + math.sqrt(1 - corr**2) * rng.uniform(-1, 1)))
            drift = .7 * drift + .3 * rng.uniform(-1, 1)
            angle = math.radians(lean * r["lean_deg"] * self.strength)
            rotation = np.array([[math.cos(angle), -math.sin(angle)], [math.sin(angle), math.cos(angle)]])
            arc = rng.uniform(-1, 1) * r["arc_amp_pt"] * self.strength
            positions, width = self.positions(units, kind == "final")
            baseline = max(u.box.baseline for u in units)
            line = Box(width, 0., baseline)
            for x, unit in zip(positions, units):
                t = (x + unit.box.width / 2) / max(width, .01)
                y = baseline - unit.box.baseline + arc * 4 * t * (1 - t)
                for shape in unit.box.shapes:
                    contours = [(p + [x, y]) @ rotation.T for p in shape.contours]
                    line.shapes.append(replace(shape, contours=contours))
            x0, y0, x1, y1 = _bounds(line, self.weight)
            ink_width, ink_height = x1 - x0, y1 - y0
            if kind in ("display", "math"):
                left = max(_PADDING, (self.width - ink_width) / 2)
            else:
                left = _PADDING + (1 + drift) * r["left_margin_drift_pt"] * self.strength
                left = max(_PADDING, min(left, self.width - ink_width - _PADDING))
            if kind == "math":
                y = max(_PADDING, (self.height - ink_height) / 2)
            else:
                if kind == "display":
                    top += self.size * .38
                # 保持短字、标点和上下伸部相对行基线的位置。
                y = max(top + y0, last_bottom + self.size * .16 if last_bottom else _PADDING)
            shapes.extend(line.shifted(left - x0, y - y0).shapes)
            last_bottom = y + ink_height
            top = max(top + self.leading, last_bottom + self.size * (.45 if kind == "display" else .16))
        return Box(self.width, self.height, 0., shapes)


class _LayoutInk:
    """排版轨迹写在此对象上，取字和轮廓缓存始终使用原字源。"""

    def __init__(self, ink):
        self._source = ink
        if ink.math_ink is None:
            self.math_ink = self
            self.profile = {"rule_min_pt": .30, "rule_em": .028,
                            "source_id": ink.profile["font_sha256"], **ink.profile}

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._source, name)


def _empty_record(row, page_rects):
    page = row.get("page")
    page = page if type(page) is int and 1 <= page <= len(page_rects) else None
    coords = row.get("rect")
    rect = _region_rect(coords, page_rects[page - 1] if page else None)
    return dict(id=row.get("id") if isinstance(row.get("id"), str) else None, page=page,
                rect=coords if rect is not None else None, status="OK",
                missing_chars=[], latex_errors=[], ink_bounds_pt=None, line_count=0,
                strikethrough_count=0, overflow_pt=dict.fromkeys(("right", "bottom", "left", "top"), 0.))


def _prepare(doc, pdf_bytes, config, contents, ink, opts, *, data_dir=None):
    page_rects = fillable_page_rects(doc)
    if isinstance(config, dict):
        check_template_workload(config)
    errors = _validate(config, page_rects, hashlib.sha256(pdf_bytes).hexdigest())
    rows = config.get("regions") if isinstance(config, dict) else None
    rows = rows if isinstance(rows, list) else []
    global_errors = [err for err in errors if err["index"] is None]
    if not isinstance(contents, dict):
        raise ValueError("填写内容须按区域编号组织")
    ids = {row["id"] for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)}
    if contents.keys() - ids:
        global_errors.append(dict(message="填写内容含有模板外的区域编号", index=None, status="INVALID_REGION"))
    results, staged, missing = [], [], set()
    patch_id = opts.get("glyph_patch_id")
    if patch_id and getattr(ink, "glyph_patch_id", None) != patch_id:
        from .glyph_patch import attach_glyph_patch
        ink = attach_glyph_patch(ink, patch_id, data_dir=data_dir)
    ink = _LayoutInk(ink)
    for index, row in enumerate(rows):
        row = row if isinstance(row, dict) else {}
        record = _empty_record(row, page_rects)
        results.append(record)
        invalid = global_errors + [e for e in errors if e["index"] == index]
        if invalid:
            record.update(status=invalid[0]["status"], message=invalid[0]["message"])
            continue
        if row["id"] not in contents or not isinstance(contents[row["id"]], str):
            record.update(status="INVALID_REGION", message="填写区缺少对应的文本内容")
            continue
        kind = row.get("kind", "text")
        raw = contents[row["id"]]
        if kind == "text" and not raw:
            continue
        try:
            block = compile_region_content(raw, kind)
            if kind == "math" and block["math"] is None:
                continue
            layout = _Layout(row, ink, opts)
            changes = []
            if kind == "math":
                layout.lines.append(("math", [layout.formula(block["math"])]))
            else:
                layout.paragraphs(block["segments"])
                changes = layout.corrections()
            box = layout.compose()
            bounds = _bounds(box, opts["pen_weight"])
            # 涂改服从最终旋转后的真实边界。空间不足时恢复该行原字再测量。
            while changes and (min(bounds[:2]) < 0 or bounds[2] > layout.width or bounds[3] > layout.height):
                line, at, original = changes.pop()
                line[at] = original
                box = layout.compose()
                bounds = _bounds(box, opts["pen_weight"])
        except LatexParseError as exc:
            record.update(status="LATEX_ERROR", latex_errors=[exc.to_dict()])
            continue
        except (ValueError, KeyError) as exc:
            record.update(status="INVALID_REGION", message=f"无法排版此区域：{exc}")
            continue
        x0, y0, x1, y1 = bounds
        rect = pymupdf.Rect(row["rect"])
        overflow = dict(right=max(0., x1 - rect.width), bottom=max(0., y1 - rect.height),
                        left=max(0., -x0), top=max(0., -y0))
        record.update(ink_bounds_pt=[x0 + rect.x0, y0 + rect.y0, x1 + rect.x0, y1 + rect.y0] if box.shapes else None,
                      missing_chars=sorted(layout.missing), line_count=len(layout.lines),
                      strikethrough_count=len(changes), overflow_pt=overflow)
        if layout.missing:
            record["status"] = "MISSING_GLYPHS"
            missing.update(layout.missing)
        elif any(overflow.values()):
            record["status"] = "OVERFLOW"
        if box.shapes:
            staged.append((row["page"] - 1, rect, box))
    count = sum(r["status"] != "OK" for r in results) or len(global_errors)
    report = dict(ok=not count, error_count=count, warning_count=0, missing_unique=sorted(missing),
                  regions=results, template_errors=errors)
    if global_errors:
        report["document_errors"] = global_errors
    return report, staged


def preflight_document(pdf_bytes: bytes, template_cfg: dict, content_map: dict[str, str],
                       ink: FontInk, options: dict, *, data_dir=None) -> dict:
    """只读排版并报告逐区状态，墨迹边界使用页面绝对坐标，单位为点。"""
    opts = _options(options, ink)
    with _PDF_LOCK, pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        return _prepare(doc, pdf_bytes, template_cfg, content_map, ink, opts, data_dir=data_dir)[0]


class RenderError(ValueError):
    """严格导出失败时仍可取得所有区域的详细预检。"""

    def __init__(self, preflight):
        self.preflight = preflight
        details = "、".join(f"{r['id']}（{r['message'] if r['status'] == 'OCCLUDED' else r['status']}）"
                           for r in preflight["regions"] if r["status"] != "OK")
        super().__init__(f"文档预检失败：{details or '模板配置无效'}")


def _overlay(page, rect, box, opts):
    stream = io.BytesIO()
    cv = canvas.Canvas(stream, pagesize=(rect.width, rect.height), invariant=1, pageCompression=1)
    draw_box(cv, box, 0, 0, rect.height, opts["color"], opts["pen_weight"])
    cv.showPage()
    cv.save()
    rotation = page.rotation
    visible = page.rect
    with pymupdf.open(stream=stream.getvalue(), filetype="pdf") as overlay:
        if rotation:
            page.set_rotation(0)
        try:
            # 两个 page.rect 都以物理点计量。未旋转页的 PDF 变换包含
            # UserUnit 及可视裁剪框相对于 MediaBox 的原点偏移。
            to_visible = pymupdf.Matrix(rotation)
            turned = page.rect * to_visible
            to_visible.e = visible.x0 - turned.x0
            to_visible.f = visible.y0 - turned.y0
            target = (rect * ~to_visible) & page.rect
            pdf_to_page = page.transformation_matrix
            placed = ((target * ~pdf_to_page) * pdf_to_page) * to_visible
            if target.is_empty or not all(abs(a - b) <= .5 for a, b in zip(placed, rect)):
                raise ValueError("填写区映回可视页面时超出页框或坐标误差超过 0.5 pt")
            page.show_pdf_page(target, overlay, 0, rotate=rotation, overlay=True)
        finally:
            if rotation:
                page.set_rotation(rotation)


def _page_check(src, out, regions):
    if (src.mediabox, src.cropbox, src.rotation, src.rect) != (out.mediabox, out.cropbox, out.rotation, out.rect):
        raise ValueError("原页尺寸或方向发生变化")
    original = src.get_contents()
    current = out.get_contents()
    original_ids = set(original)
    if original != ([x for x in current if x in original_ids] if regions else current):
        raise ValueError("原始页面内容流顺序发生变化")
    if any(src.parent.xref_stream_raw(x) != out.parent.xref_stream_raw(x) for x in original):
        raise ValueError("原始页面内容流发生变化")
    outside, inside = 0, {}
    if regions:
        if src.get_text() != out.get_text():
            raise ValueError("原页文字发生变化")
        outside, inside = _region_deltas(src, out, regions)
    return dict(page=src.number + 1, outside_region_max_delta=outside, inside_max_delta=inside,
                original_content_streams_preserved=True, template_text_unchanged=True)


def _region_deltas(src, out, regions):
    zoom = pymupdf.Matrix(2, 2)
    device = (src.rect * zoom).irect
    masks, ink_masks = [], {}
    for region in regions:
        rect = pymupdf.Rect(region["rect"])
        masks.append((rect * zoom).irect)
        ink = rect & pymupdf.Rect(region["ink_bounds_pt"])
        if not ink.is_empty:
            ink_masks[region["id"]] = (ink * zoom).irect
    inside = dict.fromkeys(ink_masks, 0)
    before, after = src.get_displaylist(), out.get_displaylist()
    outside = 0
    for top in range(device.y0, device.y1, _STRIP_HEIGHT_PX):
        clip = pymupdf.Rect(device.x0, top, device.x1, min(top + _STRIP_HEIGHT_PX, device.y1)) * ~zoom
        a, b = (dl.get_pixmap(matrix=zoom, colorspace=pymupdf.csRGB, alpha=False, clip=clip)
                for dl in (before, after))
        if a.irect != b.irect:
            raise ValueError("原页与输出页的像素条带尺寸不同")
        old, new = (np.frombuffer(p.samples_mv, np.uint8).reshape(p.height, p.width, 3) for p in (a, b))
        delta = np.subtract(old, new, dtype=np.int16)
        np.abs(delta, out=delta)
        # 先读取所有区的墨迹差，再清除填写区，避免相交的遮罩影响相邻区的读数。
        for region_id, mask in ink_masks.items():
            overlap = mask & a.irect
            if not overlap.is_empty:
                pixels = delta[overlap.y0 - a.y:overlap.y1 - a.y, overlap.x0 - a.x:overlap.x1 - a.x]
                inside[region_id] = max(inside[region_id], int(pixels.max()))
        for mask in masks:
            overlap = mask & a.irect
            if not overlap.is_empty:
                delta[overlap.y0 - a.y:overlap.y1 - a.y, overlap.x0 - a.x:overlap.x1 - a.x] = 0
        outside = max(outside, int(delta.max()))
        if outside > 3:
            raise ValueError(f"第 {src.number + 1} 页填写区外像素差为 {outside}")
    return outside, inside


def render_document_pdf(pdf_bytes: bytes, template_cfg: dict, content_map: dict[str, str],
                        ink: FontInk, options: dict, *, allow_preview_fallback: bool = True, data_dir=None) -> tuple[bytes, dict]:
    """在原页副本上叠加填写区矢量；草稿的越界笔迹裁剪在填写区内。"""
    opts = _options(options, ink)
    with _PDF_LOCK, pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        report, staged = _prepare(doc, pdf_bytes, template_cfg, content_map, ink, opts, data_dir=data_dir)
        if not report["ok"] and not allow_preview_fallback:
            raise RenderError(report)
        for page, rect, box in staged:
            _overlay(doc[page], rect, box, opts)
        data = doc.tobytes(no_new_id=True, garbage=0) if staged else pdf_bytes
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as src, pymupdf.open(stream=data, filetype="pdf") as out:
            checks = []
            for original, output in zip(src, out):
                regions = [r for r in report["regions"] if r["page"] == original.number + 1 and r["ink_bounds_pt"]]
                checks.append(_page_check(original, output, regions))
    occluded = [key for page in checks for key, delta in page["inside_max_delta"].items() if delta == 0]
    if occluded:
        for region in report["regions"]:
            if region["id"] in occluded and region["status"] == "OK":
                region.update(status="OCCLUDED", message="笔迹被原 PDF 的不透明表单域或图层完全遮挡")
                report["error_count"] += 1
        report["ok"] = False
        if not allow_preview_fallback:
            raise RenderError(report)
    return data, dict(preflight=report, preview=not report["ok"], pages=checks, occluded_regions=occluded,
                      outside_region_max_delta=max(r["outside_region_max_delta"] for r in checks))


def _png(doc, number, dpi):
    if type(number) is not int or not 1 <= number <= len(doc):
        raise ValueError("页码从 1 开始，须在文档页数范围内")
    page = doc[number - 1]
    _page_pixels(page.rect, dpi)
    return page.get_pixmap(dpi=dpi, alpha=False).tobytes("png")


def render_pdf_page_png(pdf_bytes: bytes, page_number: int, dpi: int = 144) -> bytes:
    """返回指定页面的高清 PNG 字节。"""
    with _PDF_LOCK, pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        return _png(doc, page_number, dpi)


def export_pdf_pages_png_zip(pdf_bytes: bytes, dpi: int = DEFAULT_EXPORT_DPI) -> bytes:
    """按一基页码命名，在内存中打包全部页面。"""
    stream = io.BytesIO()
    with _PDF_LOCK, pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc, zipfile.ZipFile(stream, "w") as archive:
        if sum(_page_pixels(page.rect, dpi) for page in doc) > _MAX_ZIP_PIXELS:
            raise ValueError(f"PNG 导出超过总像素预算 {_MAX_ZIP_PIXELS}，请降低分辨率")
        for page in range(1, len(doc) + 1):
            archive.writestr(zipfile.ZipInfo(f"page_{page:02d}.png"), _png(doc, page, dpi))
    return stream.getvalue()
