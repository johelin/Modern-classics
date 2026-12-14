"""The dev Kubernetes manifests: separate app and database, data kept on the host."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DEV = ROOT / "k8s" / "overlays" / "dev"


@pytest.fixture(scope="module")
def rendered() -> str:
    if not shutil.which("kubectl"):
        pytest.skip("needs kubectl")
    return subprocess.run(
        ["kubectl", "kustomize", str(DEV)], check=True, capture_output=True, text=True
    ).stdout


def test_app_and_database_are_separate_workloads_with_their_own_tags(rendered):
    assert "kind: Deployment" in rendered and "kind: StatefulSet" in rendered
    assert "image: shelf:dev" in rendered  # scripts/k8s-dev.sh sets the built tag
    assert "image: postgres:17-alpine" in rendered


def test_everything_is_in_the_dev_namespace_and_nothing_is_exposed(rendered):
    assert "namespace: shelf-dev" in rendered
    assert "NodePort" not in rendered and "LoadBalancer" not in rendered
    assert "clusterIP: None" in rendered  # Postgres only inside the cluster


def test_data_lives_in_the_host_folder_not_in_the_cluster(rendered):
    assert "emptyDir" not in rendered
    assert "path: /var/lib/shelf/postgres" in rendered
    assert "path: /var/lib/shelf/app" in rendered


def test_script_keeps_the_cluster_local_and_data_in_data_k8s():
    script = (ROOT / "scripts" / "k8s-dev.sh").read_text()
    assert '--api-port "127.0.0.1:$API_PORT"' in script
    assert '--port "127.0.0.1:$HTTP_PORT:80@loadbalancer"' in script
    assert '--volume "$DATA:/var/lib/shelf@server:0"' in script
    assert "--kubeconfig-update-default=false" in script  # never touches ~/.kube/config
    assert "rm " not in script  # never deletes data
    assert "data-k8s/" in (ROOT / ".gitignore").read_text().splitlines()


def test_shelf_localhost_is_served_over_https_and_the_port_still_works(rendered):
    assert "host: shelf.localhost" in rendered
    assert "secretName: shelf-localhost-tls" in rendered
    assert "redirectScheme" in rendered and "scheme: https" in rendered
    assert "shelf-dev-redirect-https@kubernetescrd" in rendered  # namespace-name@provider
    assert "name: shelf-localhost-port" in rendered  # http://localhost:8083


def test_https_ports_are_on_this_computer_only():
    script = (ROOT / "scripts" / "k8s-dev.sh").read_text()
    assert '--port "127.0.0.1:80:80@loadbalancer"' in script
    assert '--port "127.0.0.1:443:443@loadbalancer"' in script
    assert '--port-add "127.0.0.1:$port:$port@loadbalancer"' in script
    # The certificate's private key stays in the git-ignored data-k8s folder.
    assert '-key-file "$DATA/tls/' in script
