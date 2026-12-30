"""Manifest, admission validation, packaging declaration, and asset checks for maple-provider."""

from __future__ import annotations

import struct
import tomllib
from pathlib import Path

import hermes_yaml as yaml


def _jpeg_dimensions(path: Path) -> tuple[int, int]:
    """Read `(width, height)` from a JPEG SOF frame header without external imaging deps."""
    data = path.read_bytes()
    assert data[:2] == b"\xff\xd8", "expected JPEG SOI marker"
    assert data[-2:] == b"\xff\xd9", "expected JPEG EOI marker"
    idx = 2
    while idx < len(data):
        while idx < len(data) and data[idx] == 0xFF:
            idx += 1
        if idx >= len(data):
            break
        marker = data[idx]
        idx += 1
        if marker in (0xD8, 0xD9):
            continue
        length = struct.unpack(">H", data[idx : idx + 2])[0]
        if marker in (0xC0, 0xC1, 0xC2):
            _precision, height, width = struct.unpack(">BHH", data[idx + 2 : idx + 7])
            return width, height
        idx += length
    raise AssertionError(f"No JPEG SOF marker found in {path}")


def test_validate_plugin_dir_passes_admission(repo_root: Path):
    from hermes_cli.plugin_validate import validate_plugin_dir

    report = validate_plugin_dir(repo_root)
    checks = {name: (ok, detail) for name, ok, detail in report.checks}

    assert report.ok is True, f"validation failed: {report.failures}"
    assert report.exit_code == 0

    cap_ok, cap_detail = checks["capability probe"]
    assert cap_ok is True
    assert "maple" in cap_detail

    scan_ok, scan_detail = checks["security scan"]
    assert scan_ok is True
    assert scan_detail == "safe"

    assert not any("private" in w.lower() for w in report.warnings), report.warnings
    assert report.warnings == [], f"unexpected validation warnings: {report.warnings}"

    assert report.isolation is not None
    assert report.isolation["verdict"] == "in_process"
    assert report.isolation["host_ready"] is False


def test_isolation_audit_reports_in_process_only(repo_root: Path):
    from hermes_cli.plugin_isolation_audit import audit_plugin_dir

    audit = audit_plugin_dir(repo_root)
    assert audit.verdict == "in_process"
    assert audit.host_ready is False
    assert any("create_client" in reason for reason in audit.reasons)


def test_install_security_scan_is_safe(repo_root: Path):
    from hermes_cli.plugins_install_scan import scan_plugin

    result = scan_plugin(repo_root)
    assert result.verdict == "safe", f"scan findings: {result.findings}"
    assert not [f for f in result.findings if f.severity in ("critical", "high")]


def test_python_declaration_and_pyproject_are_frozen(repo_root: Path):
    from pm.plugin_declarations import read_python_declaration

    decl = read_python_declaration(repo_root)
    assert decl.external is False
    assert decl.install_requirements == ("maple-sdk>=0.1,<0.2",)
    assert decl.pyproject_installs is False
    assert decl.installs_packages is True
    assert decl.requires_python == ">=3.11"

    raw = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    assert raw["project"]["version"] == "0.3.1"
    assert "build-system" not in raw
    assert "dependency-groups" not in raw
    assert "optional-dependencies" not in raw.get("project", {})
    assert not raw.get("tool", {}).get("uv", {}).get("dev-dependencies")


def test_plugin_yaml_frozen_fields(repo_root: Path):
    manifest = yaml.safe_load((repo_root / "plugin.yaml").read_text(encoding="utf-8"))

    assert manifest["manifest_version"] == 2
    assert manifest["kind"] == "model-provider"
    assert manifest["name"] == "maple-provider"
    assert manifest["version"] == "0.3.1"
    assert manifest["author"] == "MaplePrivacyLabs"
    assert manifest["license"] == "MIT"
    assert manifest["requires_hermes"] == ">=1.0.6"
    assert (
        manifest["homepage"]
        == "https://github.com/MaplePrivacyLabs/hermes-maple-provider"
    )

    requires_env = manifest["requires_env"]
    assert len(requires_env) == 1
    assert requires_env[0]["name"] == "MAPLE_HERMES_API_KEY"
    assert requires_env[0]["secret"] is True
    assert requires_env[0]["url"] == "https://app.maple.ai/settings/api/keys/new"

    schema = manifest["config_schema"]
    assert list(schema.keys()) == ["api_key"]
    assert schema["api_key"]["type"] == "secret"
    assert schema["api_key"]["env"] == "MAPLE_HERMES_API_KEY"
    assert schema["api_key"]["required"] is True


def test_plugin_settings_fields_exposes_only_secret_api_key(
    repo_root: Path, monkeypatch
):
    from hermes_cli.plugins_settings.fields import plugin_settings_fields

    monkeypatch.delenv("MAPLE_HERMES_API_KEY", raising=False)
    fields_unset = plugin_settings_fields("maple-provider", repo_root)
    assert len(fields_unset) == 1
    field = fields_unset[0]
    assert field["key"] == "api_key"
    assert field["type"] == "secret"
    assert field["env"] == "MAPLE_HERMES_API_KEY"
    assert field["required"] is True
    assert field["has_value"] is False
    assert "value" not in field

    monkeypatch.setenv("MAPLE_HERMES_API_KEY", "maple-test-key-settings")
    fields_set = plugin_settings_fields("maple-provider", repo_root)
    assert len(fields_set) == 1
    assert fields_set[0]["has_value"] is True
    assert "maple-test-key-settings" not in str(fields_set[0])


def test_banner_asset_is_1200x600_jpeg(repo_root: Path):
    banner = repo_root / "assets" / "maple.jpg"
    assert banner.is_file()
    assert _jpeg_dimensions(banner) == (1200, 600)


def test_frozen_profile_contract_fields(profile):
    assert profile.name == "maple"
    assert profile.base_url == "https://maple.invalid/v1"
    assert profile.models_url == "https://maple.invalid/maple/models"
    assert profile.hostname == "maple.invalid"
    assert profile.hostnames == ("maple.invalid",)
    assert profile.auth_type == "api_key"
    assert profile.env_vars == ("MAPLE_HERMES_API_KEY",)
    assert profile.secret_env_vars == ("MAPLE_HERMES_API_KEY",)
    assert profile.supports_health_check is False
    assert profile.strict_client is True
    assert profile.supports_vision is True
    assert profile.fallback_models == ("deepseek-v4-1-flash-1214",)
    assert profile.default_aux_model == "deepseek-v4-1-flash-1214"
    assert profile.default_vision_model() == "deepseek-v4-1-flash-1214"
    assert profile.model_capabilities == {
        "deepseek-v4-1-flash-1214": {
            "context_window": 1048576,
            "supports_vision": True,
            "supports_tools": True,
            "supports_reasoning": True,
        }
    }
