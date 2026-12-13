import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from check_version import greater, main  # noqa: E402


@pytest.mark.parametrize(
    ("head", "base"),
    [
        ("0.1.1", "0.1.0"),
        ("0.2.0", "0.1.9"),
        ("1.0.0", "0.99.99"),
        ("0.10.0", "0.9.0"),
        ("1.0.0", "1.0.0-rc.1"),
        ("1.0.0-rc.2", "1.0.0-rc.1"),
        ("1.0.0-rc.10", "1.0.0-rc.9"),
        ("1.0.0-beta", "1.0.0-alpha"),
    ],
)
def test_higher_versions(head, base):
    assert greater(head, base)


@pytest.mark.parametrize(
    ("head", "base"),
    [("0.1.0", "0.1.0"), ("0.1.0", "0.2.0"), ("1.0.0-rc.1", "1.0.0"), ("1.0.0+build", "1.0.0")],
)
def test_not_higher_versions(head, base):
    assert not greater(head, base)


def write(tmp_path, name, version):
    p = tmp_path / name
    p.write_text(f'[project]\nname = "x"\nversion = "{version}"\n')
    return p


def test_main_passes_when_bumped(tmp_path, monkeypatch):
    base, head = write(tmp_path, "base.toml", "0.1.0"), write(tmp_path, "head.toml", "0.2.0")
    monkeypatch.setattr(sys, "argv", ["x", str(base), str(head)])
    main()


def test_main_fails_when_not_bumped(tmp_path, monkeypatch):
    base, head = write(tmp_path, "base.toml", "0.1.0"), write(tmp_path, "head.toml", "0.1.0")
    monkeypatch.setattr(sys, "argv", ["x", str(base), str(head)])
    with pytest.raises(SystemExit):
        main()


def test_main_rejects_invalid_version(tmp_path, monkeypatch):
    head = write(tmp_path, "head.toml", "1.0")
    monkeypatch.setattr(sys, "argv", ["x", str(tmp_path / "missing.toml"), str(head)])
    with pytest.raises(SystemExit):
        main()


def test_main_passes_when_main_has_no_version(tmp_path, monkeypatch):
    head = write(tmp_path, "head.toml", "0.1.0")
    monkeypatch.setattr(sys, "argv", ["x", str(tmp_path / "missing.toml"), str(head)])
    main()
