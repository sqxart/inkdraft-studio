"""将自然文本与常用 LaTeX 转换为可序列化的原生数学节点。"""

import re
from bisect import bisect_right

from .math_nodes import normalize_math


class LatexParseError(ValueError):
    """保留原文位置，偏移从零开始，行列从一开始。"""

    def __init__(self, message: str, line: int, column: int, offset: int, snippet: str):
        self.message = message
        self.line = line
        self.column = column
        self.offset = offset
        self.snippet = snippet
        super().__init__(f"第 {line} 行第 {column} 列：{message}")

    def to_dict(self):
        return vars(self).copy()


class _Source:
    def __init__(self, text, line=1, column=1):
        self.text = text
        self.line = line
        self.column = column
        self.starts = [0, *(m.end() for m in re.finditer(r"\r\n|[\r\n]", text))]

    def position(self, offset):
        row = bisect_right(self.starts, offset) - 1
        return self.line + row, offset - self.starts[row] + (1 if row else self.column)

    def error(self, offset, message):
        row = bisect_right(self.starts, offset) - 1
        end = self.starts[row + 1] if row + 1 < len(self.starts) else len(self.text)
        snippet = self.text[self.starts[row]:end].rstrip("\r\n")
        return LatexParseError(message, *self.position(offset), offset, snippet)


_GREEK = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma tau upsilon phi chi psi omega".split()
_SYMBOLS = dict(zip(_GREEK, "αβγδεζηθικλμνξοπρστυφχψω", strict=True))
_SYMBOLS.update({name.title(): char.upper() for name, char in _SYMBOLS.items()})
_SYMBOLS.update(zip(
    "varepsilon varphi vartheta varrho varpi varsigma pm mp times div cdot le leq ge geq neq ne approx equiv sim propto infty partial nabla in notin subset subseteq cup cap to rightarrow leftarrow Rightarrow Leftrightarrow forall exists circ degree ldots cdots dots prime".split(),
    "ϵϕϑϱϖς±∓×÷·≤≤≥≥≠≠≈≡∼∝∞∂∇∈∉⊂⊆∪∩→→←⇒⇔∀∃∘°…⋯…′", strict=True))
_SYMBOLS.update({name: name for name in
                 "sin cos tan cot sec csc arcsin arccos arctan ln log exp lim max min sup inf det arg Pr Var Cov gcd lcm mod sgn rank tr diag ker dim Re Im".split()})
_SYMBOLS.update({",": " ", ";": " ", ":": " ", " ": " ", "!": "", "quad": " ", "qquad": "  "})
_SYMBOLS.update({ch: ch for ch in "{}$%&#_|"})
_SYMBOLS.update(zip(
    "therefore because implies iff longrightarrow longleftarrow mapsto mid parallel perp angle triangle "
    "land lor neg emptyset varnothing ast star vert lvert rvert colon dots ldots cdots vdots".split(),
    "∴∵⇒⇔→←→|∥⊥∠△∧∨¬∅∅**|||:…………", strict=True))
_MODIFIERS = frozenset("\\" + name for name in (
    "displaystyle textstyle scriptstyle scriptscriptstyle limits nolimits big Big bigg Bigg "
    "bigl bigr Bigl Bigr biggl biggr Biggl Biggr").split())
_TOKEN = re.compile(r"\\(?:[A-Za-z]+|[\s\S])|[^\s]")
_DELIMS = {"(": "(", ")": ")", "[": "[", "]": "]", r"\{": "{", r"\}": "}", "|": "|", ".": "",
           r"\vert": "|", r"\lvert": "|", r"\rvert": "|"}
_OPERATORS = {r"\int", r"\sum", r"\prod"}
_BODY_END = {"+", "-", "−", "=", ",", ";", "，", "；"}


def _node(name, *args):
    return {"op": name, "args": list(args)}


def _sequence(items):
    """连续文字合并为一个字串，保留结构节点及其左右顺序。"""
    parts, chars = [], []
    for item in items:
        if isinstance(item, str):
            if item:
                chars.append(item)
        else:
            if chars:
                parts.append("".join(chars))
                chars.clear()
            parts.append(item)
    if chars:
        parts.append("".join(chars))
    return parts[0] if len(parts) == 1 else parts


class _Parser:
    def __init__(self, source, start, end):
        self.source = source
        self.tokens = [(m[0], m.start(), m.end()) for m in _TOKEN.finditer(source.text, start, end)
                       if m[0] not in _MODIFIERS]
        self.tokens.append(("", end, end))
        self.i = 0

    @property
    def token(self):
        return self.tokens[self.i][0]

    @property
    def pos(self):
        return self.tokens[self.i][1]

    def take(self):
        value = self.token
        self.i += 1
        return value

    def fail(self, message, pos=None):
        raise self.source.error(self.pos if pos is None else pos, message)

    def expr(self, stops):
        parts = []
        while self.token and self.token not in stops:
            parts.append(self.term(stops))
        return _sequence(parts)

    def group(self, left, right, label):
        pos = self.pos
        if self.token != left:
            self.fail(f"{label}需要以 {left} 开始")
        self.take()
        body = self.expr({right})
        if self.token != right:
            self.fail(f"{label}未闭合，缺少 {right}", pos)
        if not body or isinstance(body, str) and not body.strip():
            self.fail(f"{label}内容不能为空")
        self.take()
        return body

    def literal(self):
        """文本包装保留空格和嵌套花括号；转义符号按字面读取。"""
        pos = self.pos
        if self.token != "{":
            self.fail("文本参数需要花括号")
        self.take()
        start = pos + 1
        depth = 1
        while self.token:
            end = self.pos
            token = self.take()
            depth += (token == "{") - (token == "}")
            if not depth:
                return re.sub(r"\\([{}$%&#_])", r"\1", self.source.text[start:end])
        self.fail("文本花括号未闭合", pos)

    def term(self, stops):
        if self.token == r"\lim" and self.i + 1 < len(self.tokens) and self.tokens[self.i + 1][0] == "_":
            self.take()  # \lim
            self.take()  # _
            if not self.token or self.token in stops:
                self.fail("极限下标缺少内容", self.pos)
            lower = self.atom(stops)
            if self.token == "_":
                self.fail("重复下标", self.pos)
            body = self.expr(stops | _BODY_END)
            return _node("lim", lower, body or None)
        large = self.token in _OPERATORS
        base = self.take()[1:] if large else self.atom(stops)
        scripts = {}
        while self.token in ("_", "^"):
            pos = self.pos
            mark = self.take()
            if mark in scripts:
                self.fail("重复下标" if mark == "_" else "重复上标", pos)
            if not self.token or self.token in stops:
                self.fail("上下标缺少内容", pos)
            scripts[mark] = self.atom(stops)
        if large:
            body = self.expr(stops | _BODY_END)
            return _node(base, scripts.get("_"), scripts.get("^"), body or None)
        for mark, op in (("_", "sub"), ("^", "sup")):
            if mark in scripts:
                base = _node(op, base, scripts[mark])
        return base

    def atom(self, stops):
        token, pos = self.token, self.pos
        if token == "{":
            return self.group("{", "}", "花括号")
        if token == "|":
            return _node("abs", self.group("|", "|", "绝对值"))
        if token in ("(", "["):
            right = ")" if token == "(" else "]"
            return _sequence([token, self.group(token, right, "定界符"), right])
        if not token or token in {"}", "]", ")", "_", "^", "&", "$", r"\\", r"\end", r"\right"}:
            self.fail(f"此处缺少表达式或出现多余的定界符 {token}")
        self.take()
        if not token.startswith("\\"):
            return "−" if token == "-" else token
        name = token[1:]
        if name in _SYMBOLS:
            return _SYMBOLS[name]
        if name in ("frac", "dfrac", "tfrac"):
            return _node("frac", self.group("{", "}", "分子"), self.group("{", "}", "分母"))
        if name == "sqrt":
            if self.token == "[":
                degree = self.group("[", "]", "根指数")
                body = self.group("{", "}", "被开方数")
                return _node("nroot", degree, body)
            return _node("sqrt", self.group("{", "}", "命令参数"))
        if name in ("vec", "overrightarrow"):
            return _node("vec", self.group("{", "}", "向量参数"))
        unary = {"abs": "abs", "bar": "bar", "overline": "bar", "hat": "hat", "widehat": "hat"}
        if name in unary:
            return _node(unary[name], self.group("{", "}", "命令参数"))
        if name in ("mathrm", "mathbf", "mathit", "boldsymbol", "bm", "mathcal", "mathbb", "mathsf",
                    "mathtt", "operatorname", "boxed", "widetilde", "tilde"):
            return self.group("{", "}", "数学字体命令参数")
        if name in ("text", "mbox", "hbox", "textbf", "textit"):
            value = self.literal()
            if not value.strip():
                self.fail("文本参数不能为空", pos)
            return value
        if name == "left":
            if self.token not in _DELIMS:
                self.fail("左定界符无效")
            left = _DELIMS[self.take()]
            body = self.expr({r"\right"})
            if not self.token:
                self.fail("左定界符未闭合，缺少 \\right", pos)
            self.take()
            if self.token not in _DELIMS:
                self.fail("右定界符无效")
            right = _DELIMS[self.take()]
            if not body:
                self.fail("定界符内容不能为空", pos)
            return _node("abs", body) if left == right == "|" else _sequence([left, body, right])
        if name == "begin":
            return self.matrix(pos)
        self.fail(f"未知命令 {token}", pos)

    def matrix(self, start):
        env = self.literal()
        aligned_envs = ("aligned", "align", "align*", "gather", "gather*")
        is_cases = env == "cases"
        is_aligned = env in aligned_envs
        if not is_cases and not is_aligned and env not in ("pmatrix", "bmatrix", "matrix", "vmatrix"):
            self.fail(f"不支持的矩阵环境 {env}", start)
        rows, row = [], []
        max_rows = 12 if (is_cases or is_aligned) else 8
        max_cols = 2 if is_cases else 8
        while True:
            cell = self.expr({"&", r"\\", r"\end"})
            if not self.token:
                self.fail(f"矩阵环境 {env} 未闭合", start)
            if not (is_cases or is_aligned) and (not cell or isinstance(cell, str) and not cell.strip()):
                self.fail("矩阵单元格不能为空")
            norm_cell = "" if (isinstance(cell, list) and not cell) or (isinstance(cell, str) and not cell.strip()) else cell
            row.append(norm_cell)
            pos = self.pos
            separator = self.take()
            if len(row) > max_cols:
                self.fail("分段函数每行最多两列" if is_cases else "矩阵最多八列", pos)
            if separator == "&":
                continue

            # 允许末尾可选的 \\ 后直接 \end{...}
            if separator == r"\end" and rows and len(row) == 1 and row[0] == "" and (is_cases or is_aligned):
                if self.literal() != env:
                    self.fail("矩阵结束环境与开始环境不一致", pos)
                return _node("cases" if is_cases else "aligned", rows)

            if is_cases:
                if row[0] == "":
                    self.fail("分段函数分支表达式不能为空", pos)
                if len(row) == 2 and row[1] == "":
                    row = [row[0]]
            elif is_aligned:
                if all(c == "" for c in row):
                    self.fail("推导行不能为空", pos)
            elif rows and len(rows[0]) != len(row):
                self.fail("矩阵各行列数必须相等", pos)

            rows.append(row)
            if len(rows) > max_rows:
                label = "分段函数或对齐环境" if (is_cases or is_aligned) else "矩阵"
                limit_cn = "十二" if max_rows == 12 else "八"
                self.fail(f"{label}最多{limit_cn}行", pos)
            if separator == r"\end":
                if self.literal() != env:
                    self.fail("矩阵结束环境与开始环境不一致", pos)
                if is_cases:
                    return _node("cases", rows)
                if is_aligned:
                    return _node("aligned", rows)
                matrix = _node("matrix", rows)
                return _node("abs", matrix) if env == "vmatrix" else matrix
            row = []


def _math(source, start, end):
    parser = _Parser(source, start, end)
    try:
        ast = parser.expr(set())
        if not ast or isinstance(ast, str) and not ast.strip():
            parser.fail("公式不能为空", start)
        normalize_math(ast)
        return ast
    except RecursionError:
        parser.fail("公式嵌套过深，请拆成较短的表达式")


def parse_latex_math(src: str, *, line_offset: int = 1, col_offset: int = 1) -> str | list | dict:
    """解析独立公式，校验后返回 JSON 兼容的数学树。"""
    return _math(_Source(src, line_offset, col_offset), 0, len(src))


def _escaped(text, pos):
    start = pos
    while pos and text[pos - 1] == "\\":
        pos -= 1
    return (start - pos) % 2 == 1


def parse_mixed_text(source: str) -> list[dict]:
    """保留原始切片和起始坐标，分别解析行内公式与独立公式。"""
    context = _Source(source)
    segments = []

    def append(kind, start, end, **values):
        line, column = context.position(start)
        segments.append(dict(kind=kind, raw=source[start:end], line=line, column=column, **values))

    start = i = 0
    while i < len(source):
        if source[i] not in "\r\n" and (source[i] != "$" or _escaped(source, i)):
            i += 1
            continue
        if start < i:
            append("text", start, i, text=source[start:i].replace(r"\$", "$"))
        if source[i] in "\r\n":
            end = i + (2 if source.startswith("\r\n", i) else 1)
            append("newline", i, end)
            i = end
        else:
            delimiter = "$$" if source.startswith("$$", i) else "$"
            inner = i + len(delimiter)
            end = source.find(delimiter, inner)
            while end >= 0 and _escaped(source, end):
                end = source.find(delimiter, end + 1)
            if end < 0:
                raise context.error(i, f"公式未闭合，缺少 {delimiter}")
            append("display_math" if delimiter == "$$" else "inline_math", i, end + len(delimiter),
                   math=_math(context, inner, end))
            i = end + len(delimiter)
        start = i
    if start < i:
        append("text", start, i, text=source[start:i].replace(r"\$", "$"))
    return segments


def compile_region_content(raw_text: str, region_kind: str = "text") -> dict:
    """将填写区编译为原生内容块，并为混排保留各段公式。"""
    if not isinstance(raw_text, str):
        raise ValueError("区域内容必须为文本")
    if region_kind == "math":
        if not raw_text.strip():
            return dict(kind="math", raw_text=raw_text, has_math=False, math=None, handwritten_lab_block={"math": ""})
        context = _Source(raw_text)
        start = len(raw_text) - len(raw_text.lstrip())
        end = len(raw_text.rstrip())
        if raw_text.startswith("$", start):
            delimiter = "$$" if raw_text.startswith("$$", start) else "$"
            if end - start < 2 * len(delimiter) or not raw_text[:end].endswith(delimiter) or _escaped(raw_text, end - len(delimiter)):
                raise context.error(start, f"公式未闭合，缺少 {delimiter}")
            start += len(delimiter)
            end -= len(delimiter)
        ast = _math(context, start, max(start, end))
        return dict(kind="math", raw_text=raw_text, math=ast, handwritten_lab_block={"math": ast})
    if region_kind != "text":
        raise ValueError("区域类型必须为 text 或 math")
    segments = parse_mixed_text(raw_text)
    has_math = any("math" in s for s in segments)
    plain = raw_text if has_math else "".join(s.get("text", s["raw"]) for s in segments)
    return dict(kind="text", raw_text=raw_text, has_math=has_math, segments=segments,
                handwritten_lab_block={"text": plain})


def validate_latex_snippet(raw_text: str, region_kind: str = "text") -> dict:
    """将实时编辑的所有错误转换为可直接显示的结构化诊断。"""
    result = dict(valid=False, has_math=region_kind == "math", ast=None, segments=[], errors=[])
    try:
        block = compile_region_content(raw_text, region_kind)
        result.update(valid=True, has_math=block.get("has_math", True),
                      ast=block.get("math"), segments=block.get("segments", []))
    except LatexParseError as exc:
        result.update(has_math=True, errors=[exc.to_dict()])
    except Exception as exc:
        result["errors"] = [LatexParseError(str(exc), 1, 1, 0, "").to_dict()]
    return result
