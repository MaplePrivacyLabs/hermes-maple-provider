from pathlib import Path

from hermes_cli.plugin_validate import validate_plugin_dir
from hermes_cli.plugins_install_scan import scan_plugin

ROOT = Path(__file__).resolve().parents[1]


def test_validate_plugin_dir():
    report = validate_plugin_dir(ROOT).to_dict()
    assert report["ok"] is True, [c for c in report["checks"] if not c["ok"]]
    assert report["warnings"] == []
    by_name = {c["name"]: c for c in report["checks"]}
    assert by_name["capability probe"]["ok"] is True
    assert by_name["security scan"]["detail"] == "safe"
    assert report["isolation"]["verdict"] == "in_process"
    assert report["isolation"]["host_ready"] is False


def test_manifest_and_pyproject():

    from ruamel.yaml import YAML

    manifest = YAML(typ="safe").load((ROOT / "plugin.yaml").read_text())
    assert manifest["name"] == "maple-provider"
    assert manifest["kind"] == "model-provider"
    assert manifest["requires_hermes"] == ">=1.0.6"
    assert set(manifest["config_schema"]) == {"api_key"}
    assert manifest["config_schema"]["api_key"]["type"] == "secret"
    from pm.plugin_declarations import read_python_declaration

    decl = read_python_declaration(ROOT)
    assert decl.install_requirements == ("maple-sdk>=0.1,<1",)
    assert decl.pyproject_installs is False


def test_scan_safe_and_banner():
    assert scan_plugin(ROOT).verdict == "safe"
    from PIL import Image

    with Image.open(ROOT / "assets" / "maple.jpg") as im:
        assert im.size == (1200, 600)
