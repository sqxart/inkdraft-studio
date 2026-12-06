"""coursekit-contracts 契约加载、Schema 校验、SHA-256 锁定验证与 CLI 信封构造。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import jsonschema
from jsonschema import Draft202012Validator, FormatChecker

ROOT_DIR = Path(__file__).resolve().parents[1]
CONTRACTS_DIR = ROOT_DIR / "contracts"
MANAGED_DIRS = ("schemas", "fixtures")

EXIT_CODE_SPEC: dict[int, tuple[str, str | None]] = {
    0: ("ok", None),
    1: ("error", "INTERNAL"),
    2: ("error", "USAGE"),
    3: ("error", "AUTH_CHALLENGE"),
    4: ("error", "ANTI_SPIDER"),
    5: ("error", "BUSY"),
    6: ("error", "CONTRACT_INVALID"),
    7: ("error", "PACKET_NOT_READY"),
    8: ("error", "DEPENDENCY_MISSING"),
    9: ("partial", "PARTIAL"),
}


class ContractValidationError(ValueError):
    """输入或输出未通过 coursekit-contracts Schema 校验时抛出。"""

    def __init__(self, schema_name: str, message: str, remediation: str | None = None):
        self.schema_name = schema_name
        self.message = message
        self.remediation = remediation or f"请检查数据是否符合 {schema_name} 契约规范"
        super().__init__(message)


def load_schema(schema_name: str, contracts_dir: Path | None = None) -> dict[str, Any]:
    """从受管契约目录读取指定 Schema JSON。"""
    base = contracts_dir or CONTRACTS_DIR
    path = base / "schemas" / schema_name
    if not path.is_file():
        raise FileNotFoundError(f"缺少契约 Schema 文件：{path}")
    return json.loads(path.read_text(encoding="utf-8"))


def validate_schema(instance: Any, schema_name: str, contracts_dir: Path | None = None) -> None:
    """使用 JSON Schema Draft 2020-12 与 FormatChecker 严格校验数据实例。"""
    schema = load_schema(schema_name, contracts_dir)
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = sorted(validator.iter_errors(instance), key=lambda err: list(err.absolute_path))
    if errors:
        first = errors[0]
        loc = ".".join(str(part) for part in first.absolute_path) or "<root>"
        raise ContractValidationError(
            schema_name,
            f"契约 {schema_name} 校验失败（{loc}）：{first.message}",
            f"请修正 {loc} 字段以符合 contracts/schemas/{schema_name}",
        )


def collect_contract_files(contracts_dir: Path | None = None) -> dict[str, Path]:
    """收集 contracts/schemas 与 contracts/fixtures 下全部受管文件映射。"""
    base = contracts_dir or CONTRACTS_DIR
    mapping: dict[str, Path] = {}
    for subdir in MANAGED_DIRS:
        sub = base / subdir
        if not sub.exists():
            continue
        for path in sorted(sub.rglob("*")):
            if path.is_file():
                mapping[path.relative_to(base).as_posix()] = path
    return mapping


def verify_contracts_lock(contracts_dir: Path | None = None) -> list[str]:
    """逐文件核对 contracts.lock.json 中记录的 SHA-256 摘要。"""
    base = contracts_dir or CONTRACTS_DIR
    lock_path = base / "contracts.lock.json"
    if not lock_path.is_file():
        return [f"缺少契约锁文件：{lock_path}"]
    lock_data = json.loads(lock_path.read_text(encoding="utf-8"))
    locked_files: dict[str, str] = lock_data.get("files", {})
    actual_files = collect_contract_files(base)
    errors: list[str] = []

    for rel, expected_sha in locked_files.items():
        if rel not in actual_files:
            errors.append(f"缺失受管契约文件：{rel}")
            continue
        actual_sha = hashlib.sha256(actual_files[rel].read_bytes()).hexdigest()
        if actual_sha != expected_sha:
            errors.append(f"契约文件 SHA-256 不一致：{rel}")

    for rel in actual_files:
        if rel not in locked_files:
            errors.append(f"存在未登记的多余契约文件：{rel}")

    return errors


def build_cli_envelope(
    exit_code: int,
    *,
    data: dict[str, Any] | None = None,
    message: str | None = None,
    remediation: str | None = None,
) -> dict[str, Any]:
    """构造并校验符合 coursekit/cli-envelope v1.0 的输出信封。"""
    if exit_code not in EXIT_CODE_SPEC:
        raise ValueError(f"非法退出码：{exit_code}")
    status, err_type = EXIT_CODE_SPEC[exit_code]
    if exit_code == 0:
        payload = {
            "schema": "coursekit/cli-envelope",
            "schema_version": "1.0",
            "status": "ok",
            "exit_code": 0,
            "data": {} if data is None else data,
            "error": None,
        }
    else:
        payload = {
            "schema": "coursekit/cli-envelope",
            "schema_version": "1.0",
            "status": status,
            "exit_code": exit_code,
            "data": data,
            "error": {
                "type": err_type,
                "message": (message or "命令执行失败").strip() or "命令执行失败",
                "remediation": (remediation or "请检查输入参数后重试").strip() or "请检查输入参数后重试",
            },
        }
    validate_schema(payload, "cli-envelope.schema.json")
    return payload
