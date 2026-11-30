#!/usr/bin/env bash
# sublevels-client: install the documents, the components and the launcher. Nothing to compile.
set -euo pipefail

: "${CVC_SOURCE_DIR:?CVC_SOURCE_DIR must be set}"   # the sublevels repo root (vendored)
: "${CVC_INSTALL_DIR:?CVC_INSTALL_DIR must be set}"

SRC="${CVC_SOURCE_DIR}/client"
SHARE="${CVC_INSTALL_DIR}/share/sublevels-client"
DOC="${CVC_INSTALL_DIR}/share/doc/sublevels-client"
install -d "${CVC_INSTALL_DIR}/bin" "${SHARE}/components/sublevels" "${DOC}"

rm -rf "${SHARE}/components/sublevels"
install -d "${SHARE}/components/sublevels"
install -m 0644 "${SRC}"/components/sublevels/*.ari "${SHARE}/components/sublevels/"
install -m 0644 "${SRC}"/share/sublevels-client/*.ari "${SHARE}/"
install -d "${SHARE}/web"
install -m 0755 "${SRC}"/web/stage.sh "${SRC}"/web/build.sh "${SHARE}/web/"
install -m 0755 "${SRC}/bin/sublevels-client" "${CVC_INSTALL_DIR}/bin/sublevels-client"
install -m 0644 "${CVC_SOURCE_DIR}/LICENSE" "${DOC}/"
install -m 0644 "${SRC}/README.md" "${DOC}/README.md"
echo "cvcpkg: installed sublevels-client -> ${SHARE}, ${CVC_INSTALL_DIR}/bin/sublevels-client"
