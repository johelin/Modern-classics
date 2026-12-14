#!/usr/bin/env bash
# Shelf's dev Kubernetes cluster: a local k3d (k3s in Docker) cluster.
#
#   scripts/k8s-dev.sh up          create the cluster if needed, build and deploy
#   scripts/k8s-dev.sh status      what is running
#   scripts/k8s-dev.sh kubeconfig  (re)write ~/.kube/shelf-dev.yaml for kubectl and Lens
#   scripts/k8s-dev.sh stop|start  pause the cluster, or start it again (data kept)
#   scripts/k8s-dev.sh delete      remove the cluster (the data-k8s folder is kept)
#
# Shelf opens on http://localhost:8083. The cluster's API is on 127.0.0.1:6551,
# reachable from this computer only. Data lives in data-k8s/ next to this
# repository's docker-compose.yml: data-k8s/postgres (the database) and
# data-k8s/app (the copied shelf, the moved-to-postgres marker, backups).
# On the first "up" a copy of data/shelf.db is put in data-k8s/app and moved
# into the cluster's empty Postgres; your real shelf is only read.
# SHELF_K8S_DATA and SHELF_K8S_SOURCE_DB change those two paths.
# Needs Docker, k3d and kubectl (brew install k3d kubectl).
set -euo pipefail

CLUSTER=shelf-dev
NAMESPACE=shelf-dev
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DATA="${SHELF_K8S_DATA:-$ROOT/data-k8s}"
SOURCE_DB="${SHELF_K8S_SOURCE_DB:-$ROOT/data/shelf.db}"
KUBECONFIG_FILE="$HOME/.kube/shelf-dev.yaml"
API_PORT=6551
HTTP_PORT=8083
K="kubectl --kubeconfig $KUBECONFIG_FILE"

exists() { k3d cluster list -o json | grep -q "\"name\":\"$CLUSTER\""; }

write_kubeconfig() {
  mkdir -p "$(dirname "$KUBECONFIG_FILE")"
  (umask 077 && k3d kubeconfig get "$CLUSTER" > "$KUBECONFIG_FILE")
  echo "kubeconfig: $KUBECONFIG_FILE (context k3d-$CLUSTER)"
}

create() {
  mkdir -p "$DATA/app" "$DATA/postgres"
  if [ ! -e "$DATA/app/shelf.db" ] && [ -e "$SOURCE_DB" ]; then
    cp "$SOURCE_DB" "$DATA/app/shelf.db"  # a copy: the real shelf is only read
    echo "copied $SOURCE_DB into $DATA/app (moved into Postgres on first start)"
  fi
  k3d cluster create "$CLUSTER" \
    --servers 1 --agents 0 \
    --api-port "127.0.0.1:$API_PORT" \
    --port "127.0.0.1:$HTTP_PORT:80@loadbalancer" \
    --volume "$DATA:/var/lib/shelf@server:0" \
    --kubeconfig-update-default=false --kubeconfig-switch-context=false \
    --wait
}

up() {
  exists || create
  write_kubeconfig
  local version sha tag
  version=$(sed -n 's/^version = "\(.*\)"/\1/p' "$ROOT/pyproject.toml")
  sha=$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || echo local)
  tag="$version-dev.$sha"
  echo "building shelf:$tag"
  docker build -q -t "shelf:$tag" "$ROOT" > /dev/null
  k3d image import "shelf:$tag" -c "$CLUSTER" > /dev/null
  $K kustomize "$ROOT/k8s/overlays/dev" | sed "s#image: shelf:dev#image: shelf:$tag#" | $K apply -f -
  $K -n "$NAMESPACE" rollout status statefulset/postgres --timeout=180s
  $K -n "$NAMESPACE" rollout status deployment/shelf --timeout=180s
  echo "Shelf is running on http://localhost:$HTTP_PORT"
}

case "${1:-}" in
  up) up ;;
  status)
    exists || { echo "no $CLUSTER cluster (run: $0 up)"; exit 0; }
    $K -n "$NAMESPACE" get pods,services,ingress -o wide
    ;;
  kubeconfig) write_kubeconfig ;;
  stop) k3d cluster stop "$CLUSTER" ;;
  start) k3d cluster start "$CLUSTER" --wait && write_kubeconfig ;;
  delete)
    k3d cluster delete "$CLUSTER"
    echo "cluster deleted; your dev data is still in $DATA"
    ;;
  *) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
