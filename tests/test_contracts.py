"""coursekit-contracts 契约锁定、正反 Fixtures 往返与 PromptEnvelope 黄金对齐测试。"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from inkdraft_core.contracts import (
    CONTRACTS_DIR,
    ContractValidationError,
    collect_contract_files,
    validate_schema,
    verify_contracts_lock,
)
from inkdraft_core.prompt_renderer import render_prompt_envelope_md

SCHEMA_BY_PREFIX = {
    "manifest_": "course-inbox-manifest.schema.json",
    "assignment_": "assignment-packet.schema.json",
    "prompt_": "prompt-envelope.schema.json",
    "cli_": "cli-envelope.schema.json",
}

VALID_FIXTURES = sorted((CONTRACTS_DIR / "fixtures" / "valid").glob("*.json"))
INVALID_FIXTURES = sorted((CONTRACTS_DIR / "fixtures" / "invalid").glob("*.json"))


def _resolve_schema_name(filename: str) -> str:
    for prefix, schema_name in SCHEMA_BY_PREFIX.items():
        if filename.startswith(prefix):
            return schema_name
    raise AssertionError(f"无法识别样例所属 Schema：{filename}")


def test_contracts_pinned(tmp_path: Path) -> None:
    """contracts/ 下全部契约文件必须与 contracts.lock.json 逐字节 SHA-256 一致，且能检测篡改。"""
    assert verify_contracts_lock() == []
    lock_data = json.loads((CONTRACTS_DIR / "contracts.lock.json").read_text(encoding="utf-8"))
    locked_files = lock_data["files"]
    actual_files = collect_contract_files()
    assert set(actual_files) == set(locked_files)
    assert len(locked_files) >= 19
    for rel, expected_sha in locked_files.items():
        assert hashlib.sha256(actual_files[rel].read_bytes()).hexdigest() == expected_sha

    # 篡改检出验证
    copy_dir = tmp_path / "contracts"
    shutil.copytree(CONTRACTS_DIR, copy_dir)
    assert verify_contracts_lock(copy_dir) == []
    target = copy_dir / "schemas" / "cli-envelope.schema.json"
    target.write_bytes(target.read_bytes() + b" ")
    errs = verify_contracts_lock(copy_dir)
    assert any("SHA-256" in err for err in errs)


@pytest.mark.parametrize("fixture_path", VALID_FIXTURES, ids=lambda p: p.name)
def test_fixtures_roundtrip_valid(fixture_path: Path) -> None:
    """所有合法契约样例必须通过对应 Schema 校验。"""
    schema_name = _resolve_schema_name(fixture_path.name)
    instance = json.loads(fixture_path.read_text(encoding="utf-8"))
    validate_schema(instance, schema_name)


@pytest.mark.parametrize("fixture_path", INVALID_FIXTURES, ids=lambda p: p.name)
def test_fixtures_roundtrip_invalid(fixture_path: Path) -> None:
    """所有非法契约负例必须被对应 Schema 明确拦截。"""
    schema_name = _resolve_schema_name(fixture_path.name)
    instance = json.loads(fixture_path.read_text(encoding="utf-8"))
    with pytest.raises(ContractValidationError):
        validate_schema(instance, schema_name)


def test_fixtures_roundtrip_datetime_format_checker() -> None:
    """确认 FormatChecker 对非法 date-time 字符串严格拦截。"""
    instance = json.loads((CONTRACTS_DIR / "fixtures" / "valid" / "assignment_solved.json").read_text(encoding="utf-8"))
    instance["review"]["confirmed_at"] = "not-a-datetime"
    with pytest.raises(ContractValidationError):
        validate_schema(instance, "assignment-packet.schema.json")


def test_prompt_envelope_golden_byte_exact() -> None:
    """PromptEnvelope v1.0 渲染结果必须与黄金样例 prompt_explain.expected.md 逐字节一致。"""
    envelope = json.loads((CONTRACTS_DIR / "fixtures" / "valid" / "prompt_explain.json").read_text(encoding="utf-8"))
    actual = render_prompt_envelope_md(envelope).encode("utf-8")
    expected = (CONTRACTS_DIR / "fixtures" / "prompt-envelope" / "prompt_explain.expected.md").read_bytes()
    assert actual == expected
