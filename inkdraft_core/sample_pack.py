"""原创单摆实验示例，所有姓名栏和实测数据均留空。"""

from copy import deepcopy
from functools import lru_cache
from hashlib import sha256

import pymupdf


_TITLE = "通用物理实验预习与讨论记录表（示例）"
_SUBTITLE = "单摆周期与重力加速度测定"
_TEAL = (.12, .34, .35)
_TEXT = (.14, .19, .20)
_LINE = (.68, .75, .74)


def _label(page, x, y, text, size=11, color=_TEXT):
    page.insert_text((x, y), text, fontsize=size, fontname="china-s", color=color)


def _frame(page, rect):
    page.draw_rect(rect, color=_LINE, width=.65)


def _section(page, y, text, rect):
    page.draw_line((43, y - 11), (43, y + 1), color=_TEAL, width=2.8)
    _label(page, 53, y, text, 14, _TEAL)
    _frame(page, rect)


@lru_cache(maxsize=1)
def _original():
    regions = [
        dict(id="r_purpose", page=1, kind="text", rect=[54, 274, 541, 525], size_pt=14, leading_pt=24),
        dict(id="r_formula", page=1, kind="math", rect=[54, 597, 541, 750], size_pt=17, leading_pt=27),
        dict(id="r_procedure", page=2, kind="text", rect=[54, 182, 541, 509], size_pt=14, leading_pt=24),
    ]
    protected = [dict(id="protected_header", page=1, rect=[43, 147, 552, 200]),
                 dict(id="protected_data_table", page=2, rect=[43, 574, 552, 758])]
    with pymupdf.open() as doc:
        for number in (1, 2):
            page = doc.new_page(width=595.2756, height=841.8898)
            _label(page, 43, 48, "物理实验  /  预习记录", 10, _TEAL)
            _label(page, 43, 84, _TITLE, 21)
            _label(page, 44, 113, _SUBTITLE, 14, _TEAL)
            page.draw_line((43, 130), (552, 130), color=_TEAL, width=1.1)
            page.draw_line((43, 791), (552, 791), color=_LINE, width=.6)
            _label(page, 43, 810, "单摆实验", 9, _TEAL)
            _label(page, 519, 810, f"{number} / 2", 9, _TEAL)
            if number == 1:
                _frame(page, protected[0]["rect"])
                for x, label in zip((55, 178, 311, 435), ("姓名", "学号", "日期", "实验台号")):
                    _label(page, x, 169, label, 10, _TEAL)
                    page.draw_line((x, 188), (x + 92, 188), color=_LINE, width=.5)
                _section(page, 246, "一、实验目的与核心原理", [43, 260, 552, 541])
                _section(page, 569, "二、关键推导公式", [43, 583, 552, 764])
            else:
                _section(page, 156, "三、操作要点与误差分析讨论", [43, 169, 552, 525])
                _label(page, 43, 558, "四、实测数据记录表", 14, _TEAL)
                _label(page, 43, 589, "实测数据区请手填，系统自动保护不覆盖", 10)
                xs = [43, 107, 211, 298, 429, 552]
                ys = [601, 628, 660, 692, 724, 757]
                page.draw_rect([43, 601, 552, 628], color=None, fill=(.93, .96, .95))
                for x in xs:
                    page.draw_line((x, ys[0]), (x, ys[-1]), color=_LINE, width=.65)
                for y in ys:
                    page.draw_line((43, y), (552, y), color=_LINE, width=.65)
                for x, label in zip(xs, ("组次", "摆长（米）", "周期数", "总时长（秒）", "周期（秒）")):
                    _label(page, x + 9, 619, label, 10)
        pdf = doc.tobytes(no_new_id=True, deflate=True)
    template = dict(source_sha256=sha256(pdf).hexdigest(), page_count=2,
                    regions=regions, protected_regions=protected)
    contents = {
        "r_purpose": (
            r"用细线悬挂摆球，测量摆长和周期，估算当地的重力加速度。"
            r"从悬点量到球心，记这段距离为摆长。小角度时，周期满足 $T = 2\pi\sqrt{\frac{l}{g}}$。"
            "\n" r"控制初始摆角 $\theta < 5^\circ$，在同一摆长下重复计时，先求平均周期，再换算重力加速度。"
            "\n" r"$$g = \frac{4\pi^2 l}{\bar{T}^2}, \quad \bar{T} = \frac{1}{n}\sum_{i=1}^{n} T_i$$"
        ),
        "r_formula": (
            r"\frac{\Delta g}{g} = \sqrt{\left(\frac{\Delta l}{l}\right)^2 + "
            r"\left(2\frac{\Delta \bar{T}}{\bar{T}}\right)^2}, \quad d_i=|T_i-\bar{T}|"
        ),
        "r_procedure": (
            "轻放摆球，让它在同一平面内往复运动。选最低点作标记，摆球沿同一方向经过标记时开始计时，"
            "数满二十个周期再停表。把总时长除以二十，得到本次周期。\n"
            r"重复测量，用 $|T_i - \bar{T}|$ 比较各次结果。若某次偏差较大，先检查是否漏数了一次经过。"
            r"计算估算量 $\hat{g}$ 时，摆长和周期的相对不确定度分别带有系数一和二，可列为矩阵："
            "\n" r"$$\begin{pmatrix} 1 & 0 \\ 0 & 2 \end{pmatrix}$$"
        ),
    }
    return dict(pdf_bytes=pdf, template=template, contents=contents)


def build_sample_pack() -> dict:
    """复用内存中的模板字节，每次调用返回可独立编辑的配置与内容。"""
    return deepcopy(_original())


_FREEFORM_SAMPLE_MD = r"""# 姓名：示例姓名  学号：2026000000  班级：数理试验班

## 1. 正态总体抽样分布与估计量评选
解：设 $X_1, X_2, \cdots, X_n$ 是来自正态总体 $N(\mu, \sigma^2)$ 的简单随机样本，样本均值为 $\bar{X}$，样本方差为 $S^2$。由正态抽样分布定理可知，$\bar{X}$ 与 $S^2$ \boxed{相互独立}，且满足如下标准化关系：
$$T = \frac{\bar{X} - \mu}{S / \sqrt{n}} \sim t(n - 1), \quad \bar{X} = \frac{1}{n}\sum_{i=1}^{n} X_i$$
由此可构造置信水平为 $1 - \alpha$ 的双侧置信区间，且易证 $\bar{X}$ 为 \uunderline{无偏且有效估计量}，其方差达到信息下界。

## 2. 极大似然估计与绝对误差界
解：设 $X_1, X_2, \cdots, X_n$ 独立同分布，来自均值为 $\theta > 0$ 的指数总体。对数似然函数取最大值时，有：
$$L(\theta) = \prod_{i=1}^{n} f(x_i; \theta), \quad \hat{\theta} = \frac{1}{n}\sum_{i=1}^{n} X_i$$
由切比雪夫不等式，估计误差满足 $|\bar{X} - \theta| \leq \frac{2\theta}{\sqrt{n}}$ 的概率至少为四分之三。另以区间 $[0,1]$ 上的多项式密度为例，核验归一化条件：
$$I = \int_{0}^{1} \frac{3x^2 + 2x}{2} dx = 1$$

## 3. 线性变换与协方差矩阵
解：对三维随机向量作线性变换 $Y = AX$，其中系数矩阵与样本标准差表达如下：
$$A = \begin{pmatrix} 1 & 2 & 0 \\ 0 & 3 & 1 \\ 2 & 1 & 4 \end{pmatrix}, \quad s = \sqrt{\frac{\sum_{i=1}^{n}(X_i - \bar{X})^2}{n - 1}}$$
故变换后协方差矩阵为 $\Sigma_Y = A \Sigma_X A^T$，\underline{正定对称性保持不变}。
"""


def build_freeform_sample() -> dict:
    """返回脱敏原创的概率论与数理统计自由作业 Markdown + LaTeX 示例。"""
    return {
        "title": "概率论与数理统计_手写作业示例",
        "markdown": _FREEFORM_SAMPLE_MD.strip() + "\n",
    }
