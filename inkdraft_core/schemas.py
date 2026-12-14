"""定义工作室 API 的请求结构和排版参数范围。"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field, SerializerFunctionWrapHandler, StringConstraints, model_serializer

from .ai_normalizer import MAX_CONTENT_CHARS

MAX_REGIONS = 200
MAX_REGION_CHARS = 50_000


def check_template_workload(template: dict) -> dict:
    for key, label in (("regions", "填写区"), ("protected_regions", "保护区")):
        rows = template.get(key)
        if isinstance(rows, list) and len(rows) > MAX_REGIONS:
            raise ValueError(f"模板最多可有 {MAX_REGIONS} 个{label}")
    return template


def check_content_total(contents: dict[str, str]) -> dict[str, str]:
    if sum(map(len, contents.values())) > MAX_CONTENT_CHARS:
        raise ValueError(f"填写内容总长度不得超过 {MAX_CONTENT_CHARS} 个字符")
    return contents


Template = Annotated[dict, AfterValidator(check_template_workload)]
RegionText = Annotated[str, Field(max_length=MAX_REGION_CHARS)]
Contents = Annotated[dict[str, RegionText], Field(max_length=MAX_REGIONS), AfterValidator(check_content_total)]


class RhythmOptions(BaseModel):
    enabled: bool = Field(default=True, strict=True)
    lean_deg: float = Field(default=0.9, ge=0, le=4.0, strict=True)
    lean_corr: float = Field(default=0.72, ge=0, le=0.98, strict=True)
    arc_amp_pt: float = Field(default=2.2, ge=0, le=10.0, strict=True)
    word_cluster: float = Field(default=0.65, ge=0, le=1.8, strict=True)
    optical_gap: float = Field(default=0.85, ge=0, le=1.5, strict=True)
    tempo_gain: float = Field(default=0.05, ge=0, le=0.25, strict=True)
    left_margin_drift_pt: float = Field(default=2.4, ge=0, le=14, strict=True)
    letter_spacing_em: float = Field(default=0.0, ge=-0.16, le=0.45, strict=True)


class StrikethroughOptions(BaseModel):
    enabled: bool = Field(default=False, strict=True)
    rate: float = Field(default=0.03, ge=0, le=0.25, strict=True)
    max_per_region: int = Field(default=1, ge=0, le=8, strict=True)
    style: Literal["mixed", "single_slash", "double_slash", "double_line", "cross_out", "scribble", "diagonal"] = "mixed"


class GlyphStyleOptions(BaseModel):
    """分别设置正文字形和公式笔迹。"""

    body_reference_height_em: float | None = Field(default=None, ge=0.55, le=1.35, strict=True)
    body_outline_em: float = Field(default=0.0, ge=0.0, le=0.045, strict=True)
    body_weight_ratio: float = Field(default=1.0, ge=0.5, le=1.0, strict=True)
    body_internal_em: float | None = Field(default=None, ge=0.0, le=0.035, strict=True)
    body_tilt_deg: float | None = Field(default=None, ge=0.0, le=5.0, strict=True)
    math_reference_height_em: float | None = Field(default=None, ge=0.55, le=1.35, strict=True)
    math_outline_em: float = Field(default=0.0, ge=0.0, le=0.045, strict=True)
    math_weight_ratio: float = Field(default=1.0, ge=0.5, le=1.0, strict=True)
    math_internal_em: float | None = Field(default=None, ge=0.0, le=0.035, strict=True)
    math_tilt_deg: float | None = Field(default=None, ge=0.0, le=5.0, strict=True)
    math_size_ratio: float = Field(default=1.0, ge=0.7, le=1.4, strict=True)
    math_width_scale: float = Field(default=1.0, ge=0.75, le=1.35, strict=True)
    math_rule_scale: float = Field(default=1.0, ge=0.55, le=2.0, strict=True)
    large_op_scale: float = Field(default=1.0, ge=0.65, le=1.50, strict=True)


class RenderOptions(BaseModel):
    glyph_style: GlyphStyleOptions = Field(default_factory=GlyphStyleOptions)
    preset: Literal["screen", "print"] = "screen"
    ink_color: Literal["ink-black", "ink-blue-black", "ink-navy"] = "ink-black"
    seed: int = Field(default=20261202, strict=True)
    naturalness: float = Field(default=1.0, ge=0, le=2.0, strict=True)
    rhythm: RhythmOptions = Field(default_factory=RhythmOptions)
    strikethrough: StrikethroughOptions = Field(default_factory=StrikethroughOptions)
    glyph_patch_id: str | None = Field(default=None, max_length=64)

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        """未启用个人笔迹补丁时省略空字段，保持旧版 JSON 与缓存键兼容。"""
        data = handler(self)
        if isinstance(data, dict) and data.get("glyph_patch_id") is None:
            data.pop("glyph_patch_id", None)
        return data


PresetId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,128}$")]


class StylePreset(BaseModel):
    """浏览器与本地风格库共用的预设记录。"""

    id: PresetId
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    created_at: datetime | None = None
    updated_at: datetime | None = None
    body_font_id: str | None = Field(default=None, max_length=255)
    math_font_id: str | None = Field(default=None, max_length=255)
    options: RenderOptions
    mode: Literal["template", "freeform"] | None = None
    layout: "FreeformLayoutOptions | None" = None
    realism: "PaperRealismOptions | None" = None


class StylePresetBatch(BaseModel):
    """按 ID 保存一批预设，迁移时保留已有版本。"""

    presets: list[StylePreset]
    migrate: bool = False


class TemplateValidateRequest(BaseModel):
    doc_id: str | None = None
    template: Template


class TemplateExportRequest(TemplateValidateRequest):
    contents: Contents = Field(default_factory=dict)


class LatexValidateRequest(BaseModel):
    raw_text: RegionText
    region_kind: Literal["text", "math"] = "text"


class PaperRealismOptions(BaseModel):
    """校验纸型基底、自定义纸张编号与拍照/扫描成像预设。"""
    paper: Literal["none", "white-paper", "lined-paper", "grid-paper", "custom"] = "lined-paper"
    custom_paper_id: str | None = Field(default=None, max_length=64)
    imaging: Literal["none", "clean-scan", "desk-photo"] = "clean-scan"

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        """未启用自定义纸张时省略空编号字段，保持旧版 JSON 与接口响应结构一致。"""
        data = handler(self)
        if isinstance(data, dict) and data.get("custom_paper_id") is None:
            data.pop("custom_paper_id", None)
        return data


class RenderRequest(BaseModel):
    doc_id: str
    template: Template
    contents: Contents
    body_font_id: str
    math_font_id: str | None = None
    options: RenderOptions = Field(default_factory=RenderOptions)
    realism: PaperRealismOptions = Field(default_factory=lambda: PaperRealismOptions(paper="none", imaging="none"))
    allow_draft: bool = Field(default=True, strict=True)
    dpi: int = Field(default=200, ge=72, le=300, strict=True)


class ExportRenderRequest(RenderRequest):
    allow_draft: bool = Field(default=False, strict=True)


class DetectRegionsRequest(BaseModel):
    page: int = Field(default=1, ge=1, le=200, strict=True)
    min_height_ratio: float = Field(default=0.068, ge=0.015, le=0.5, strict=True)
    margin_ratio: float = Field(default=0.055, ge=0.0, le=0.25, strict=True)
    white_threshold: int = Field(default=232, ge=120, le=252, strict=True)


class FontAuditRequest(BaseModel):
    font_id: str | None = None
    pack_id: str | None = None
    label: str | None = None


class DoctorRequest(BaseModel):
    font_id: str | None = None
    probe_text: str | None = Field(default=None, max_length=5_000)


class Base64UploadRequest(BaseModel):
    filename: str
    content_base64: str


class FreeformLayoutOptions(BaseModel):
    """校验自由整页排版的纸幅、四边距、行距与横线吸附选项。"""
    enable_marks: bool = Field(default=False, strict=True)
    text_size_pt: float = Field(default=15.0, ge=10.0, le=26.0, strict=True)
    leading_pt: float = Field(default=24.5, ge=14.0, le=50.0, strict=True)
    margin_x_pt: float = Field(default=28.0, ge=12.0, le=120.0, strict=True)
    margin_top_pt: float = Field(default=22.0, ge=12.0, le=240.0, strict=True)
    margin_bottom_pt: float = Field(default=24.0, ge=12.0, le=180.0, strict=True)
    margin_right_pt: float | None = Field(default=None, ge=12.0, le=120.0, strict=True)
    first_page_margin_top_pt: float | None = Field(default=None, ge=12.0, le=320.0, strict=True)
    page_width_pt: float | None = Field(default=None, ge=180.0, le=1200.0, strict=True)
    page_height_pt: float | None = Field(default=None, ge=180.0, le=1600.0, strict=True)
    header_height_pt: float = Field(default=26.0, ge=18.0, le=48.0, strict=True)
    paragraph_gap_pt: float = Field(default=5.5, ge=0.0, le=20.0, strict=True)
    problem_gap_pt: float = Field(default=11.0, ge=4.0, le=32.0, strict=True)
    formula_gap_top_pt: float = Field(default=8.5, ge=-10.0, le=36.0, strict=True)
    formula_gap_bottom_pt: float = Field(default=8.5, ge=-10.0, le=36.0, strict=True)
    snap_to_lines: bool = Field(default=False, strict=True)
    baseline_offset_pt: float = Field(default=0.0, ge=-12.0, le=12.0, strict=True)
    header_placement: Literal["above", "first_line", "hide"] = "above"
    glyph_patch_id: str | None = Field(default=None, max_length=64)

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        """未启用个人笔迹补丁时省略空字段，保持旧版版式 JSON 一致。"""
        data = handler(self)
        if isinstance(data, dict) and data.get("glyph_patch_id") is None:
            data.pop("glyph_patch_id", None)
        return data


class FreeformItemTweak(BaseModel):
    """自由作业画布中单个行、公式或身份栏的局部位置、缩放与间距微调。"""

    dx_pt: float = Field(default=0.0, ge=-480.0, le=480.0, strict=True)
    dy_pt: float = Field(default=0.0, ge=-720.0, le=720.0, strict=True)
    gap_before_pt: float = Field(default=0.0, ge=-60.0, le=160.0, strict=True)
    scale: float = Field(default=1.0, ge=0.5, le=2.0, strict=True)
    letter_spacing_em: float = Field(default=0.0, ge=-0.16, le=0.45, strict=True)
    rotate_deg: float = Field(default=0.0, ge=-15.0, le=15.0, strict=True)


MAX_TWEAK_ITEMS = 500


def check_tweaks_limit(tweaks: dict[str, FreeformItemTweak]) -> dict[str, FreeformItemTweak]:
    if len(tweaks) > MAX_TWEAK_ITEMS:
        raise ValueError(f"局部微调条目最多支持 {MAX_TWEAK_ITEMS} 项")
    return tweaks


FreeformTweaks = Annotated[dict[str, FreeformItemTweak], AfterValidator(check_tweaks_limit)]


class FreeformNormalizeRequest(BaseModel):
    """网页答案原文与纯文本公式转换开关。"""

    raw_text: str = Field(max_length=MAX_CONTENT_CHARS)
    auto_convert_plain_math: bool = Field(default=False, strict=True)


class FreeformRenderRequest(BaseModel):
    markdown: str = Field(max_length=MAX_CONTENT_CHARS)
    body_font_id: str
    math_font_id: str | None = None
    options: RenderOptions = Field(default_factory=RenderOptions)
    layout: FreeformLayoutOptions = Field(default_factory=FreeformLayoutOptions)
    realism: PaperRealismOptions = Field(default_factory=PaperRealismOptions)
    tweaks: FreeformTweaks = Field(default_factory=dict)
    allow_draft: bool = Field(default=True, strict=True)


class FreeformExportRequest(FreeformRenderRequest):
    allow_draft: bool = Field(default=False, strict=True)
    layer: Literal["realism", "vector"] = "realism"


class PromptEnvelopeBuildRequest(BaseModel):
    task_kind: Literal["formula_normalize", "condense_overflow"]
    source_text: str = Field(max_length=MAX_CONTENT_CHARS)
    overflow_summary: str | None = Field(default=None, max_length=10_000)
    max_chars: int | None = Field(default=None, ge=1, strict=True)


class AiParseReplyRequest(BaseModel):
    raw_reply: str = Field(max_length=MAX_CONTENT_CHARS)
    auto_convert_plain_math: bool = Field(default=True, strict=True)


class ByokConfigUpdateRequest(BaseModel):
    enabled: bool = Field(default=False, strict=True)
    provider: Literal["openai_compatible", "gemini"] = "openai_compatible"
    base_url: str = Field(min_length=8, max_length=512)
    model: str = Field(min_length=1, max_length=120)
    timeout_s: float = Field(default=60.0, ge=5.0, le=300.0)
    api_key: str | None = Field(default=None, max_length=512)


class ByokRunRequest(PromptEnvelopeBuildRequest):
    auto_convert_plain_math: bool = Field(default=True, strict=True)


class HandChartPreviewRequest(BaseModel):
    """手绘坐标曲线图或实验数据记录表预览与生成请求。"""

    kind: Literal["chart", "table"] = "chart"
    spec: dict | None = None
    source: str | None = Field(default=None, max_length=MAX_CONTENT_CHARS)
    ink_color: Literal["ink-black", "ink-blue-black", "ink-navy"] | None = None
    body_font_id: str | None = Field(default=None, max_length=255)
    math_font_id: str | None = Field(default=None, max_length=255)
    dpi: int = Field(default=300, ge=72, le=300, strict=True)
    seed: int | None = Field(default=None, strict=True)
    response_format: Literal["png", "json"] = "png"
