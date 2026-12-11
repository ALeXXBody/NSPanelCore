def test_the_manifest_is_complete():
    """P561: the version bumps must NEVER wipe the manifest's required
    fields again (the domain/name/dependencies are the integration's
    identity — HACS refused every update from a bare version object)."""
    import json
    from pathlib import Path
    m = json.loads((Path(__file__).resolve().parent.parent /
                    "custom_components" / "nspanel_core" / "manifest.json").read_text())
    assert m.get("domain") == "nspanel_core", m
    assert m.get("name"), m
    assert m.get("version"), m
    assert isinstance(m.get("dependencies"), list), m
    assert m.get("config_flow") is True, m
    assert m.get("iot_class"), m
