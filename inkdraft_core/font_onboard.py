"""公开手写字体体检、覆盖率探测与参数标定工具（无私有预设与个人路径残留）。"""

from __future__ import annotations

import hashlib
import io
import re
from pathlib import Path
from typing import Any

import numpy as np
from fontTools.ttLib import TTFont

from .engine import FlattenPen

REF_HEIGHT_CHARS = "声波振幅能量位置"
REF_INK_CHARS = "的是一有在为解得故则声波位置"
PUNCT_PROBE = ",，。、；：（）()+-=[]./"
ASCII_MATH_PROBE = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ+-=()[].,;:|/"
SYMBOL_PROBE = "√\u0302∫∑∏≤≥≈∈∞→·×−±∩∪°℃αβγδεθλμπρσφωΔΩΣ"
ACADEMIC_PROBE = (
    "解证设令知由得故则且或若当对任意存在因为所以显然即有满足代入化简整理计算求解证明"
    "概率分布随机变量期望方差均值样本统计量估计量无偏有效一致似然密度函数区间独立同分布"
    "矩阵向量行列式特征值线性方程组图论顶点边权值路径回路连通实验原理仪器步骤数据误差结论"
)
# 开源常见硬笔参考墨面积基准（em^2），不绑定任何私有字库文件
_NEUTRAL_PEN_INK_AREA_EM2 = 0.135
_SLIM_PEN_INK_AREA_EM2 = 0.085
SUPPORTED_FONT_SUFFIXES = (".ttf", ".otf", ".woff", ".woff2")


def gb2312_level1_chars() -> list[str]:
    """利用 Python 内置 GB2312 编解码生成全部 3755 个国标一级常用简体汉字。"""
    chars = []
    for high in range(0xB0, 0xD8):
        for low in range(0xA1, 0xFF):
            if high == 0xD7 and low >= 0xFA:
                continue
            try:
                ch = bytes([high, low]).decode("gb2312")
                if len(ch) == 1 and "\u4e00" <= ch <= "\u9fff":
                    chars.append(ch)
            except UnicodeDecodeError:
                continue
    return chars


def _glyph_contours(tt: TTFont, cmap: dict, glyphset, ch: str) -> list[np.ndarray]:
    code = ord(ch)
    if code not in cmap:
        return []
    glyph_name = cmap[code]
    if glyph_name not in glyphset:
        return []
    pen = FlattenPen(glyphset)
    glyphset[glyph_name].draw(pen)
    pen._endPath()
    return pen.contours


def _contour_ink_area(contours: list[np.ndarray], upem: float) -> float:
    """计算归一化至 1 em^2 的字形实际墨面积，优先用可选 pyclipper，否则回退鞋带公式。"""
    if not contours:
        return 0.0
    try:
        import pyclipper  # type: ignore[import-not-found]

        scale = 4096.0 / max(float(upem), 1.0)
        polys = []
        for pts in contours:
            scaled = [[int(round(x * scale)), int(round(y * scale))] for x, y in pts]
            if len(scaled) >= 3:
                polys.append(scaled)
        if polys:
            simplified = pyclipper.SimplifyPolygons(polys, pyclipper.PFT_NONZERO)
            total = sum(abs(pyclipper.Area(p)) for p in simplified)
            return float(total) / (4096.0 * 4096.0)
    except Exception:
        pass

    area = 0.0
    inv_upem = 1.0 / max(float(upem), 1.0)
    for pts in contours:
        if len(pts) < 3:
            continue
        norm = pts * inv_upem
        x, y = norm[:, 0], norm[:, 1]
        area += 0.5 * abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))
    return area


def _measure_font_metrics(tt: TTFont) -> dict[str, Any]:
    cmap = tt.getBestCmap() or {}
    glyphset = tt.getGlyphSet()
    upem = float(tt["head"].unitsPerEm) if "head" in tt else 1000.0
    if upem <= 0:
        raise ValueError("字体 head.unitsPerEm 须为正数")

    heights = []
    for ch in REF_HEIGHT_CHARS:
        c = _glyph_contours(tt, cmap, glyphset, ch)
        if c:
            pts = np.concatenate(c)
            heights.append(float(np.ptp(pts[:, 1])) / upem)
    if not heights:
        for ch in "0123456789":
            c = _glyph_contours(tt, cmap, glyphset, ch)
            if c:
                pts = np.concatenate(c)
                heights.append(float(np.ptp(pts[:, 1])) / upem)

    ink_areas = []
    for ch in REF_INK_CHARS:
        c = _glyph_contours(tt, cmap, glyphset, ch)
        if c:
            ink_areas.append(_contour_ink_area(c, upem))
    if not ink_areas:
        for ch in "0123456789abce":
            c = _glyph_contours(tt, cmap, glyphset, ch)
            if c:
                ink_areas.append(_contour_ink_area(c, upem))

    return {
        "upem": int(upem),
        "median_height_em": round(float(np.median(heights)), 4) if heights else 0.85,
        "median_ink_area_em2": round(float(np.median(ink_areas)), 5) if ink_areas else _NEUTRAL_PEN_INK_AREA_EM2,
    }


def _name_table_info(tt: TTFont) -> dict[str, Any]:
    info: dict[str, Any] = {"family": "", "subfamily": "", "full_name": "", "version": ""}
    if "name" in tt:
        name = tt["name"]
        for nid, key in ((1, "family"), (2, "subfamily"), (4, "full_name"), (5, "version")):
            rec = name.getDebugName(nid)
            if rec:
                info[key] = str(rec)
    fs_type = int(tt["OS/2"].fsType) if "OS/2" in tt else 0
    warnings = []
    if fs_type & 0x0002:
        warnings.append("fsType 含禁止嵌入位 (0x0002)，仅限本地个人测试")
    if fs_type & 0x0200:
        warnings.append("fsType 含仅位图嵌入位 (0x0200)，不建议直接公开打包")
    info["fsType"] = fs_type
    info["fsType_warnings"] = warnings
    return info


def audit_font_bytes(data: bytes, filename: str) -> dict[str, Any]:
    """对字体字节流执行完整覆盖率探测与默认排版参数标定。"""
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_FONT_SUFFIXES:
        raise ValueError(f"不支持的字体格式：{suffix or '未知'}（仅支持 .ttf/.otf/.woff/.woff2）")

    def probe_set(chars: list[str] | str, cmap: dict, glyphset) -> dict[str, Any]:
        missing = []
        empty = []
        total = len(chars)
        for ch in chars:
            if ord(ch) not in cmap:
                missing.append(ch)
            elif not _glyph_contours(tt, cmap, glyphset, ch):
                empty.append(ch)
        covered = total - len(missing) - len(empty)
        return {
            "total": total,
            "covered": covered,
            "coverage_ratio": round(covered / max(total, 1), 4),
            "missing_count": len(missing),
            "empty_count": len(empty),
            "missing_sample": "".join(missing[:80]),
            "empty_sample": "".join(empty[:40]),
        }

    digest = hashlib.sha256(data).hexdigest()
    try:
        with TTFont(io.BytesIO(data)) as tt:
            cmap = tt.getBestCmap() or {}
            if not cmap:
                raise ValueError("字体缺少有效的 Unicode cmap 字符映射")
            glyphset = tt.getGlyphSet()
            meta = _name_table_info(tt)
            metrics = _measure_font_metrics(tt)

            gb_cov = probe_set(gb2312_level1_chars(), cmap, glyphset)
            acad_cov = probe_set(list(dict.fromkeys(ACADEMIC_PROBE)), cmap, glyphset)
            punct_cov = probe_set(PUNCT_PROBE, cmap, glyphset)
            ascii_cov = probe_set(ASCII_MATH_PROBE, cmap, glyphset)
            sym_cov = probe_set(SYMBOL_PROBE, cmap, glyphset)

            native_math_ready = (
                ascii_cov["missing_count"] == 0
                and ascii_cov["empty_count"] == 0
                and bool(_glyph_contours(tt, cmap, glyphset, "√"))
                and bool(_glyph_contours(tt, cmap, glyphset, "|"))
            )
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"字体文件解析失败或已损坏：{exc}") from exc

    area = metrics["median_ink_area_em2"]
    rel_ink = area / _NEUTRAL_PEN_INK_AREA_EM2
    if area <= _SLIM_PEN_INK_AREA_EM2:
        stroke_class = "细笔硬笔"
        rec_pen_em = 0.021
        rec_math_weight = round(max(0.45, min(0.70, area / _SLIM_PEN_INK_AREA_EM2 * 0.65)), 2)
    elif rel_ink < 0.85:
        stroke_class = "偏细中性笔"
        rec_pen_em = 0.023
        rec_math_weight = round(max(0.65, min(0.90, rel_ink)), 2)
    elif rel_ink <= 1.25:
        stroke_class = "常规中性笔"
        rec_pen_em = 0.025
        rec_math_weight = 1.0
    else:
        stroke_class = "偏粗钢笔/行书"
        rec_pen_em = 0.028
        rec_math_weight = 1.0

    cjk_ratio = gb_cov["coverage_ratio"]
    ascii_ratio = ascii_cov["coverage_ratio"]
    if cjk_ratio >= 0.60 and ascii_ratio >= 0.85:
        rec_role = "mixed"
    elif cjk_ratio >= 0.25:
        rec_role = "zh"
    else:
        rec_role = "math"

    ref_height_em = round(max(0.80, min(0.95, metrics["median_height_em"])), 2)
    calibrated_profile = {
        "internal_em": 0.010 if rec_role != "math" else 0.008,
        "tilt_deg": 0.35 if rec_role != "math" else 0.25,
        "pen_em": rec_pen_em,
        "reference_height_em": ref_height_em,
    }

    punct_missing = punct_cov["missing_sample"] + punct_cov["empty_sample"]
    use_body_punct = not any(ch in punct_missing for ch in ",，、;；")

    return {
        "file_name": Path(filename).name,
        "sha256": digest,
        "size_bytes": len(data),
        "metadata": meta,
        "metrics": {
            **metrics,
            "relative_ink_area": round(rel_ink, 3),
        },
        "coverage": {
            "gb2312_level1_3755": gb_cov,
            "academic_core": acad_cov,
            "punctuation": punct_cov,
            "ascii_math": ascii_cov,
            "math_symbols_greek": sym_cov,
        },
        "calibrated_profile": calibrated_profile,
        "recommendations": {
            "stroke_class": stroke_class,
            "recommended_role": rec_role,
            "recommended_math_weight_ratio": rec_math_weight,
            "recommended_math_style": "native-self" if native_math_ready else "chenyuluoyan",
            "native_math_potential": native_math_ready,
            "recommended_reference_height_em": ref_height_em,
            "use_body_math_punctuation": use_body_punct,
            "studio_ready": gb_cov["coverage_ratio"] >= 0.85 or ascii_cov["coverage_ratio"] >= 0.90,
        },
    }


def inspect_font_file(font_path: Path) -> dict[str, Any]:
    """对本地字体文件执行安全体检与覆盖率/笔重参数标定。"""
    resolved = Path(font_path)
    if not resolved.is_file() or resolved.is_symlink():
        raise ValueError(f"字体文件不存在或为非法链接：{font_path}")
    data = resolved.read_bytes()
    report = audit_font_bytes(data, resolved.name)
    report["font_file"] = resolved.name
    return report


def build_public_font_profile(report: dict[str, Any], pack_id: str, label: str | None = None) -> dict[str, Any]:
    """根据字体体检报告生成公开可复用的标定参数配置（不含本机绝对路径与私有依赖）。"""
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", pack_id):
        raise ValueError("pack_id 仅允许小写字母、数字、连字符和下划线，长度 1..32")
    rec = report["recommendations"]
    family = report["metadata"].get("family") or pack_id
    return {
        "id": pack_id,
        "label": label or family,
        "category": f"自定义手写 · {rec['stroke_class']}",
        "file_name": report["file_name"],
        "sha256": report["sha256"],
        "role": rec["recommended_role"],
        "default_profile": dict(report["calibrated_profile"]),
        "math_weight_ratio": rec["recommended_math_weight_ratio"],
        "native_math_potential": rec["native_math_potential"],
        "use_body_math_punctuation": rec["use_body_math_punctuation"],
    }
