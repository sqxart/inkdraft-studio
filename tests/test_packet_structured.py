"""结构化作业包的 PDF 渲染、工程保存与配图路径检查。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pymupdf
import pytest
import reportlab
from PIL import Image

from inkdraft_core import packet_consumer, project_store
from inkdraft_core.contracts import CONTRACTS_DIR, ContractValidationError, validate_schema


@pytest.fixture
def structured_packet() -> dict:
    fixture = CONTRACTS_DIR / "fixtures" / "valid" / "assignment_solved_structured.json"
    packet = json.loads(fixture.read_text(encoding="utf-8"))
    packet["review"] = {"human_confirmed": True, "confirmed_at": "2026-12-03T12:00:00+08:00"}
    packet["solution_markdown"] = "PACKET EXPLANATION"
    question = packet["questions"][0]
    question.update(standard_solution="  First solution.\n", answer_markdown="REPLACED LEGACY ANSWER",
                    detailed_explanation="FIRST EXPLANATION", final_answer="FIRST FINAL ANSWER")
    packet["questions"].extend([
        dict(question, qid="2", standard_solution=" Second solution. ", answer_markdown="LEGACY EXPLANATION", figures=[]),
        dict(question, qid="3", standard_solution=" Third solution. ", answer_markdown=None, figures=[]),
    ])
    return packet


@pytest.fixture
def fonts_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "fonts"
    directory.mkdir()
    shutil.copy2(Path(reportlab.__file__).parent / "fonts" / "Vera.ttf", directory)
    return directory


def _write_packet(directory: Path, packet: dict, *, encoding: str = "utf-8") -> None:
    (directory / "packet.json").write_text(json.dumps(packet, ensure_ascii=False), encoding=encoding)


def _write_overlay_template(directory: Path, packet: dict, suffix: str) -> None:
    asset = directory / f"sheet.{suffix}"
    if suffix == "pdf":
        with pymupdf.open() as pdf:
            pdf.new_page(width=300, height=350)
            pdf.save(asset)
    else:
        Image.new("RGB", (600, 700), "white").save(asset)
    packet["render_hint"].update(mode="template_overlay", template_asset=asset.name)
    template = {
        "page_count": 1,
        "regions": [
            {"id": str(i), "page": 1, "rect": [20, 80 * i, 260, 80 * i + 60]}
            for i in range(1, 4)
        ],
    }
    (directory / "template.json").write_text(json.dumps(template), encoding="utf-8")


@pytest.mark.parametrize("template_suffix", [None, "pdf", "png"], ids=["freeform", "pdf-overlay", "image-overlay"])
@pytest.mark.parametrize("selected_qids", [[], ["3", "2"]], ids=["all", "subset"])
def test_structured_packet_renders_and_saves_only_answers(
    tmp_path: Path, fonts_dir: Path, structured_packet: dict, template_suffix: str | None, selected_qids: list[str],
) -> None:
    packet = structured_packet
    if selected_qids:
        packet["range_filter"] = {"mode": "items", "selected_qids": selected_qids}
        del packet["questions"][0]["standard_solution"]
    else:
        packet.pop("range_filter")
    expected = {"1": "First solution.", "2": "Second solution.", "3": "Third solution."}
    if selected_qids:
        del expected["1"]
    if template_suffix:
        _write_overlay_template(tmp_path, packet, template_suffix)
    _write_packet(tmp_path, packet)

    out = tmp_path / "out.pdf"
    summary = packet_consumer.render_assignment_packet(
        tmp_path, out, fonts_dir=fonts_dir, allow_draft=False, project_id="structured", data_dir=tmp_path,
    )

    assert summary["overflow_check"]["ok"]
    with pymupdf.open(out) as pdf:
        assert len(pdf) == summary["page_count"] == 1
        assert pdf[0].get_drawings()
        if template_suffix and selected_qids:
            excluded_box = pdf[0].get_pixmap(clip=pymupdf.Rect(20, 80, 260, 140), colorspace=pymupdf.csGRAY)
            assert set(excluded_box.samples) == {255}
    project = project_store.load_project("structured", tmp_path)
    if template_suffix:
        assert project["template"]["contents"] == ({"1": ""} | expected)
    else:
        assert project["freeform"]["markdown"] == "\n\n".join(
            f"## {qid}\n{answer}" for qid, answer in expected.items()
        ) + "\n"


def test_packet_markdown_uses_legacy_top_level_only_without_question_answers() -> None:
    packet = {
        "questions": [{"qid": "1", "answer_markdown": "  Legacy question answer.  "}],
        "solution_markdown": "  Legacy packet answer.  ",
    }
    assert packet_consumer._packet_markdown(packet, packet_consumer._packet_answers(packet)) == "## 1\nLegacy question answer.\n"
    packet["questions"][0]["answer_markdown"] = None
    assert packet_consumer._packet_markdown(packet, packet_consumer._packet_answers(packet)) == "Legacy packet answer.\n"


@pytest.mark.parametrize("standard_solution", [None, " \n ", "missing"])
@pytest.mark.parametrize("selected_qids", [None, ["1", "2"]], ids=["whole-packet", "selected"])
def test_structured_packet_requires_each_selected_standard_solution(
    tmp_path: Path, structured_packet: dict, standard_solution: str | None, selected_qids: list[str] | None,
) -> None:
    question = structured_packet["questions"][1]
    if standard_solution == "missing":
        del question["standard_solution"]
    else:
        question["standard_solution"] = standard_solution
    if selected_qids is None:
        structured_packet.pop("range_filter")
    else:
        structured_packet["range_filter"] = {"mode": "items", "selected_qids": selected_qids}
    _write_packet(tmp_path, structured_packet)
    out = tmp_path / "out.pdf"

    with pytest.raises(ContractValidationError, match="standard_solution.*2"):
        packet_consumer.render_assignment_packet(tmp_path, out)
    assert not out.exists()


@pytest.mark.parametrize("template_suffix", [None, "pdf"], ids=["freeform", "overlay"])
@pytest.mark.parametrize("selected_qids", [[], ["2"]], ids=["empty-selection", "no-selected-answers"])
def test_filtered_legacy_packet_cannot_render_aggregate(
    tmp_path: Path, structured_packet: dict, template_suffix: str | None, selected_qids: list[str],
) -> None:
    structured_packet["questions"] = [
        {field: question[field] for field in ("qid", "type", "stem_markdown", "assets", "answer_markdown")}
        for question in structured_packet["questions"]
    ]
    for question in structured_packet["questions"]:
        question["answer_markdown"] = None
    structured_packet["range_filter"] = {"mode": "items", "selected_qids": selected_qids}
    if template_suffix:
        _write_overlay_template(tmp_path, structured_packet, template_suffix)
    _write_packet(tmp_path, structured_packet)
    out = tmp_path / "out.pdf"

    with pytest.raises(ContractValidationError, match=r"range_filter\.selected_qids|answer_markdown.*2"):
        packet_consumer.render_assignment_packet(tmp_path, out)
    assert not out.exists()


def test_renders_bom_packet_and_template(tmp_path: Path, fonts_dir: Path, structured_packet: dict) -> None:
    structured_packet["range_filter"] = {"mode": "all", "selected_qids": []}
    _write_overlay_template(tmp_path, structured_packet, "pdf")
    template = tmp_path / "template.json"
    template.write_text(template.read_text(encoding="utf-8"), encoding="utf-8-sig")
    _write_packet(tmp_path, structured_packet, encoding="utf-8-sig")

    out = tmp_path / "out.pdf"
    result = packet_consumer.render_assignment_packet(tmp_path, out, fonts_dir=fonts_dir, allow_draft=False)
    assert result["overflow_check"]["ok"] and out.is_file()


@pytest.mark.parametrize("template_suffix", [None, "pdf"], ids=["freeform", "overlay"])
def test_packet_with_no_matching_answers_does_not_fall_back_to_aggregate(
    tmp_path: Path, fonts_dir: Path, structured_packet: dict, template_suffix: str | None,
) -> None:
    structured_packet["range_filter"]["selected_qids"] = ["1", "unknown"]
    if template_suffix:
        _write_overlay_template(tmp_path, structured_packet, template_suffix)
    _write_packet(tmp_path, structured_packet)
    out = tmp_path / "out.pdf"

    with pytest.raises(ContractValidationError, match=r"range_filter\.selected_qids"):
        packet_consumer.render_assignment_packet(tmp_path, out, fonts_dir=fonts_dir)
    assert not out.exists()


@pytest.mark.parametrize("path", ["../outside.png", "assets/./figure.png"])
def test_rejects_unsafe_packet_figure(tmp_path: Path, structured_packet: dict, path: str) -> None:
    structured_packet["questions"][0]["figures"][0]["path"] = path
    if path == "assets/./figure.png":
        validate_schema(structured_packet, "assignment-packet.schema.json")
    _write_packet(tmp_path, structured_packet)

    with pytest.raises(ContractValidationError):
        packet_consumer.render_assignment_packet(tmp_path, tmp_path / "out.pdf")


def test_packet_figure_cannot_be_overwritten(tmp_path: Path, fonts_dir: Path, structured_packet: dict) -> None:
    figure = tmp_path / structured_packet["questions"][0]["figures"][0]["path"]
    figure.parent.mkdir()
    Image.new("RGB", (10, 10), "white").save(figure)
    original = figure.read_bytes()
    _write_packet(tmp_path, structured_packet)

    with pytest.raises(packet_consumer.UsageError, match="输出路径不能与输入文件相同"):
        packet_consumer.render_assignment_packet(tmp_path, figure, fonts_dir=fonts_dir)
    assert figure.read_bytes() == original
