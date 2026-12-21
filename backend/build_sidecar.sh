#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
DIST_DIR="${ROOT_DIR}/manager-app/src-tauri/binaries"

mkdir -p "${DIST_DIR}"

echo "==> Building Python FastAPI Sidecar Binary..."
cd "${ROOT_DIR}"

BUILD_PYTHON="${BACKEND_BUILD_PYTHON:-${ROOT_DIR}/automation/venv/bin/python}"
if [ ! -x "$BUILD_PYTHON" ]; then BUILD_PYTHON="python3"; fi
"$BUILD_PYTHON" -m PyInstaller \
  --name backend_server \
  --onefile \
  --clean \
  --noconfirm \
  --distpath "${DIST_DIR}" \
  --workpath "${ROOT_DIR}/build/pyinstaller_work" \
  --specpath "${ROOT_DIR}/build" \
  --paths "${ROOT_DIR}" \
  --exclude-module torch \
  --exclude-module torchvision \
  --exclude-module paddle \
  --exclude-module paddleocr \
  --exclude-module paddlex \
  --exclude-module easyocr \
  --exclude-module scipy \
  --exclude-module pytest \
  --add-data "${ROOT_DIR}/backend/db/schema:backend/db/schema" \
  --add-data "${ROOT_DIR}/automation/brains:automation/brains" \
  --add-data "${ROOT_DIR}/automation/templates:automation/templates" \
  --add-data "${ROOT_DIR}/backend/services/reel_creator/fonts:backend/services/reel_creator/fonts" \
  --add-data "${ROOT_DIR}/backend/services/reel_creator/audio:backend/services/reel_creator/audio" \
  --add-data "${ROOT_DIR}/backend/vendor/scrcpy:backend/vendor/scrcpy" \
  --add-data "${ROOT_DIR}/backend/vendor/android-agent:backend/vendor/android-agent" \
  --collect-submodules fontTools.ttLib.tables \
  --collect-submodules glcontext \
  --collect-data trafilatura \
  --collect-data cv2 \
  --collect-data certifi \
  --collect-data courlan \
  --collect-data justext \
  --collect-data tld \
  --collect-submodules dateparser.data.date_translation_data \
  backend/main.py

echo "==> Sidecar binary built at: ${DIST_DIR}/backend_server"

# Existing desktop builds prefer the sidecar beside their executable. Keep
# those copies current so restarting cannot reload the previous backend.
for desktop_target in debug release; do
  desktop_dir="${ROOT_DIR}/manager-app/src-tauri/target/${desktop_target}"
  if [ -f "${desktop_dir}/isolated-browser-manager" ]; then
    mkdir -p "${desktop_dir}/binaries"
    install -m 755 "${DIST_DIR}/backend_server" "${desktop_dir}/binaries/backend_server.new"
    mv -f "${desktop_dir}/binaries/backend_server.new" "${desktop_dir}/binaries/backend_server"
    echo "==> Updated ${desktop_target} desktop sidecar"
  fi
done
