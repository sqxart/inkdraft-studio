"""校验 `skills/inkdraft/SKILL.md` 符合 agentskills.io 规范与门禁说明。"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL_PATH = ROOT / "skills" / "inkdraft" / "SKILL.md"


def test_inkdraft_skill_frontmatter_and_required_sections() -> None:
    assert SKILL_PATH.is_file(), "缺少 skills/inkdraft/SKILL.md"
    text = SKILL_PATH.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    parts = text.split("---\n", 2)
    assert len(parts) == 3
    frontmatter, body = parts[1], parts[2]
    assert "name: inkdraft" in frontmatter
    assert "description:" in frontmatter

    # 覆盖全部 4 个子命令与 --json
    for cmd in ("inkdraft styles", "inkdraft render", "inkdraft prompt-render", "inkdraft font-audit", "--json"):
        assert cmd in body

    # 覆盖 0~9 退出码与 AssignmentPacket 门禁
    for code in range(10):
        assert f"`{code}`" in body
    assert "human_confirmed" in body
    assert "PACKET_NOT_READY" in body
    assert "CONTRACT_INVALID" in body

    # 覆盖字风建议与避坑指南
    assert "maoken" in body and "chenyuluoyan" in body
    assert "MISSING_GLYPHS" in body

    # 严禁包含本机绝对路径
    assert not re.search(r"(?<![\w])[a-z]:[\\/]|/(?:home|Users)/[^/\s]+", text, re.I)
