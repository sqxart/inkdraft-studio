"""离线整理网页答案，保留正文与公式各自的语法。"""

import re

from .latex_parser import _escaped


MAX_CONTENT_CHARS = 200_000
AI_PROMPT_TEMPLATE: str = r"""请读图解题，直接输出 InkDraft Studio 自由整页作业可用的 Markdown + LaTeX。
每题以「## 第1题」这样的题号开头，正文简洁，一行写一步。行内公式用 $...$，
独立推导每步单独用 $$...$$。分数用 \frac{分子}{分母}，根号用 \sqrt{内容}。
请省去代码围栏、**加粗**、### 子标题、--- 分割线、aligned 对齐环境和表格。"""

_OPEN = re.compile(r"\$\$?|\\[\[(]")
_CLOSE = {"$": "$", "$$": "$$", r"\(": r"\)", r"\[": r"\]"}
_ENV = re.compile(r"\\begin\{(aligned|align\*?|gather\*?|cases)\}")
_ROW_TOKEN = re.compile(r"\\(?:begin|end)\{[^{}]+\}|\\\\(?:\[[^\]\n]*\])?|\\.|[{}&]")
_STYLE = re.compile(r"\\(?:displaystyle|textstyle)(?![A-Za-z])[ \t]*")
_ANNOTATION = re.compile(r"\\(?:nonumber|notag)\b|\\(?:label|tag)\{[^{}]*\}")
_BOX_TOKEN = re.compile(r"\\boxed\s*\{|\\.|[{}]")
_PARENS = r"\([A-Za-z0-9+* .^-]{1,40}\)"
_ATOM = rf"(?:{_PARENS}|[0-9]+|[A-Za-z])"
_PLAIN = re.compile(
    rf"(?P<url>https?://[^\s，。；、！？]+)|"
    rf"(?<![A-Za-z0-9_./\\])(?:√(?P<root>{_ATOM})|"
    rf"(?P<base>[A-Za-z])\^(?P<power>{_PARENS}|[0-9]+)|"
    rf"(?P<num>{_ATOM})/(?P<den>{_ATOM}))(?![A-Za-z0-9_/\\]|\.[A-Za-z0-9])"
)
_UNITS = {"m/s", "km/h", "rad/s", "kg/m", "mol/L", "g/cm", "N/m", "J/K",
          "m/h", "g/L", "g/m", "W/m", "N/s", "J/s", "V/m", "A/m", "C/s"}
_UNIT_SYMBOLS = frozenset("msghLNKJWVACFT")
_COPY_CHARS = str.maketrans({"\u200b": "", "\ufeff": "", "\xa0": " ", "＋": "+",
                             "－": "-", "＝": "=", "／": "/", "＾": "^", "＊": "*",
                             "＜": "<", "＞": ">", "（": "(", "）": ")"})


def _unbox(expr):
    """只剥去配对的外壳，保留嵌套分组和上下标的作用范围。"""
    stack, cuts = [], []
    for token in _BOX_TOKEN.finditer(expr):
        value = token[0]
        if value.endswith("{") and (value == "{" or value.startswith(r"\boxed")):
            stack.append(token)
        elif value == "}" and stack:
            opening = stack.pop()
            if opening[0] != "{":
                before = opening.start() - 1
                while before >= 0 and expr[before].isspace():
                    before -= 1
                after = token.end()
                while after < len(expr) and expr[after].isspace():
                    after += 1
                grouped = ((before >= 0 and expr[before] in "^_")
                           or (after < len(expr) and expr[after] in "^_"))
                cuts.append((opening.start(), opening.end() - int(grouped)))
                if not grouped:
                    cuts.append(token.span())
    pos, parts = 0, []
    for start, end in sorted(cuts):
        parts.append(expr[pos:start])
        pos = end
    return "".join([*parts, expr[pos:]])


def _rows(expr, cases):
    """仅拆最外层的对齐符，保留内嵌矩阵、文本及转义符号。"""
    rows, parts = [], []
    depth = pos = 0
    for token in _ROW_TOKEN.finditer(expr):
        value = token[0]
        if value == "{" or value.startswith(r"\begin{"):
            depth += 1
        elif value == "}" or value.startswith(r"\end{"):
            depth -= 1
        elif depth == 0 and (value == "&" or value.startswith(r"\\")):
            parts.append(expr[pos:token.start()])
            pos = token.end()
            if value == "&":
                if cases:
                    parts.append(r"\quad ")
            else:
                rows.append("".join(parts).strip())
                parts.clear()
    rows.append(("".join(parts) + expr[pos:]).strip())
    return [row for row in rows if row]


def _clean_formula(expr, display, stats, warnings):
    cleaned = _unbox(_STYLE.sub("", expr))
    if cleaned != expr:
        stats["markdown_cleaned"] += 1
    env = _ENV.search(cleaned) if display else None
    if env:
        end = cleaned.find(r"\end{" + env[1] + "}", env.end())
        if end < 0:
            warnings.append("多行公式环境未闭合，请检查开始与结束标记。")
        else:
            rows = _rows(_ANNOTATION.sub("", cleaned[env.end():end]), env[1] == "cases")
            if rows:
                prefix = _ANNOTATION.sub("", cleaned[:env.start()]).strip()
                suffix = _ANNOTATION.sub("", cleaned[end + len(env[1]) + 6:]).strip()
                stats["environments_expanded"] += 1
                # 短的分段函数名可随分支重写；长公式前后文各出现一次。
                if env[1] == "cases" and prefix.endswith("=") and len(prefix) <= 32 and not suffix:
                    return [prefix + row for row in rows]
                rows[0] = prefix + rows[0]
                rows[-1] += suffix
                return rows
    return [cleaned]


def _plain(match):
    value = match[0]
    if match["url"] or value in _UNITS:
        return value
    if match["root"]:
        return "$\\sqrt{" + match["root"].strip("()") + "}$"
    if match["base"]:
        power = match["power"]
        exponent = power if len(power) == 1 else "{" + power.strip("()") + "}"
        return "$" + match["base"] + "^" + exponent + "$"
    a, b = match["num"], match["den"]
    if a in _UNIT_SYMBOLS and b in _UNIT_SYMBOLS:
        return value
    if (a.isdigit() and b.isdigit() and
            (len(a) == 4 or max(len(a), len(b)) == 2 and 1 <= int(a) <= 12 and 1 <= int(b) <= 31)):
        return value
    return "$\\frac{" + a.strip("()") + "}{" + b.strip("()") + "}$"


def normalize_ai_markdown(raw_text: str, *, auto_convert_plain_math: bool = False) -> dict:
    """按公式边界清洗网页答案，返回转换计数、修改摘要及待核对提示。"""
    if len(raw_text) > MAX_CONTENT_CHARS:
        raise ValueError(f"答案长度不得超过 {MAX_CONTENT_CHARS} 个字符")
    stats = dict(delimiters_converted=0, markdown_cleaned=0, environments_expanded=0, plain_math_converted=0)
    warnings = []
    text = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    fence = re.fullmatch(r"\s*```(?:markdown|latex)?[ \t]*\n(.*?)\n[ \t]*```\s*", text, re.I | re.S)
    if fence:
        text = fence[1]
        stats["markdown_cleaned"] += 1

    # 临时标记不会与原文重合，因而跨行公式也不会进入正文替换规则。
    marker = "\x00"
    while marker in text:
        marker += marker
    formulas, parts = [], []
    pos = start = 0
    while opening := _OPEN.search(text, pos):
        delim = opening[0]
        pos = opening.end()
        if _escaped(text, opening.start()):
            continue
        parts.append(text[start:opening.start()])
        close = _CLOSE[delim]
        end = text.find(close, pos)
        while end >= 0 and _escaped(text, end):
            end = text.find(close, end + len(close))
        display = delim in ("$$", r"\[")
        independent = False
        if end < 0:
            warnings.append(f"公式 {delim} 未闭合，请核对末尾的 {close}。")
            formula = text[opening.start():]
            pos = len(text)
        else:
            pos = end + len(close)
            expr = text[opening.end():end]
            if delim == r"\(":
                expr = expr.replace("\n", " ")
            old_count = stats["environments_expanded"]
            rows = _clean_formula(expr, display, stats, warnings)
            expanded = stats["environments_expanded"] != old_count
            if delim.startswith("\\"):
                stats["delimiters_converted"] += 1
            independent = display and (expanded or delim == r"\[")
            if independent:
                formula = "\n".join("$$\n" + row.strip() + "\n$$" for row in rows)
            else:
                dollar = "$$" if display else "$"
                formula = dollar + rows[0] + dollar
        if independent and opening.start() and text[opening.start()-1] != "\n":
            parts.append("\n")
        parts.append(f"{marker}{len(formulas)}{marker}")
        if independent and pos < len(text) and text[pos] != "\n":
            parts.append("\n")
        formulas.append(formula)
        start = pos
    text = "".join([*parts, text[start:]])
    translated = text.translate(_COPY_CHARS)
    stats["markdown_cleaned"] += int(translated != text)
    text = translated

    rules = [
        (r"(?m)^([ \t]*)>[ \t]+", r"\1"),
        (r"(?m)^[ \t]*(?:-{3,}|\*{3,}|_{3,})[ \t]*(?:\n|$)", ""),
        (r"(?m)^([ \t]*)[-*•][ \t]+", r"\1"),
        (r"\*\*([^*\n]+)\*\*|__([^_\n]+)__", lambda m: m[1] or m[2]),
        (r"(?<![A-Za-z0-9*])\*(?!\s)([^*\n]*?\S)\*(?![A-Za-z0-9*])", r"\1"),
        (r"`([^`\n]+)`", r"\1"),
        (r"(?m)^([ \t]*)#{3,6}[ \t]+(?=(?:第\s*[\d一二三四五六七八九十]+\s*题|\d+[.、）)]))", r"\1## "),
        (r"(?m)^([ \t]*)#{3,6}[ \t]+", r"\1"),
        (r"\n(?:[ \t]*\n){2,}", "\n\n"),
    ]
    for pattern, replacement in rules:
        text, count = re.subn(pattern, replacement, text)
        stats["markdown_cleaned"] += count
    if auto_convert_plain_math:
        def convert(match):
            result = _plain(match)
            stats["plain_math_converted"] += int(result != match[0])
            return result
        text = _PLAIN.sub(convert, text)
    text = re.sub(marker + r"(\d+)" + marker, lambda m: formulas[int(m[1])], text)
    labels = ("转换网页公式分隔符", "清理排版标记", "展开多行公式环境", "转写纯文本公式")
    changes = [f"{label} {n} 处" for label, n in zip(labels, stats.values()) if n]
    if text != raw_text and not changes:
        changes.append("统一换行符")
    if len(text) > MAX_CONTENT_CHARS:
        warnings.append("转换后的作业超过单篇长度限制，请按题拆分。")
    return dict(markdown=text, changed=text != raw_text, stats=stats, changes=changes, warnings=warnings)
