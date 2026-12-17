"""The k3s dev server: local-only, persistent, and never pointed at the owner's data."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
K3S = ROOT / "k3s"
ALL = "\n".join(p.read_text() for p in sorted(K3S.glob("*.yaml")))
SHELF = (K3S / "shelf.yaml").read_text()
README = (ROOT / "README.md").read_text()


def test_app_only_listens_on_localhost():
    assert "hostIP: 127.0.0.1" in SHELF
    assert "hostPort: 30080" in SHELF
    assert "NodePort" not in ALL and "LoadBalancer" not in ALL


def test_data_is_persistent_and_never_the_owners_folder():
    assert "kind: PersistentVolumeClaim" in SHELF
    assert "claimName: shelf-data" in SHELF
    assert "volumeClaimTemplates" in ALL
    assert "whenDeleted: Retain" in ALL
    assert "hostPath" not in ALL
    assert "/legacy" not in ALL


def test_database_password_comes_from_a_secret():
    assert "secretKeyRef" in ALL
    assert "kind: Secret" in ALL


def test_readme_has_the_friend_section_with_the_lockdown():
    section = README.split("## Run a dev server for a friend")[1].split("\n## ")[0]
    for needle in [
        "get.k3s.io",
        "ForceCommand /usr/sbin/nologin",
        "PermitTTY no",
        "PermitOpen 127.0.0.1:30080",
        "ufw",
        "ssh -N -L 8080:127.0.0.1:30080 shelf-friend@",
    ]:
        assert needle in section
