#!/usr/bin/env bash
set -euo pipefail

# Build and export Docker images for air-gapped university server deployment.
# Run 'export' on an online build machine, then 'import' on the offline server.

CMD="${1:-help}"
BUNDLE_DIR="${2:-./offline_bundle}"

case "$CMD" in
  export)
    mkdir -p "$BUNDLE_DIR"
    echo "[1/3] Building backend and frontend images..."
    docker compose build
    echo "[2/3] Pulling Ollama base image..."
    docker pull ollama/ollama:0.5.7
    echo "[3/3] Saving images to $BUNDLE_DIR/mu-rag-images.tar..."
    docker save -o "$BUNDLE_DIR/mu-rag-images.tar" \
      mu-rag-backend:0.1.0 \
      mu-rag-frontend:0.1.0 \
      ollama/ollama:0.5.7
    sha256sum "$BUNDLE_DIR/mu-rag-images.tar" > "$BUNDLE_DIR/mu-rag-images.tar.sha256"
    echo "Done. Copy $BUNDLE_DIR/, ./models/, and .env to the offline server."
    ;;
  import)
    echo "[1/2] Verifying image archive checksum..."
    (cd "$BUNDLE_DIR" && sha256sum -c mu-rag-images.tar.sha256)
    echo "[2/2] Loading Docker images..."
    docker load -i "$BUNDLE_DIR/mu-rag-images.tar"
    echo "Images loaded. Start the stack with: docker compose up -d"
    ;;
  *)
    echo "Usage: $0 {export|import} [bundle_dir]"
    exit 1
    ;;
esac
