#!/bin/bash
set -eu

manifest_generation="not run"
pkgcheck_setup="not run"
pkgcheck_scan="not run"
report_checks() {
  echo "- Portage Manifest generation: $manifest_generation"
  echo "- pkgcheck setup: $pkgcheck_setup"
  echo "- pkgcheck scan: $pkgcheck_scan"
}
trap 'report_checks >> /gentoo-checks' EXIT
manifest_generation=failed
DISTDIR=/distfiles ebuild "/overlay/gui-apps/noctalia/noctalia-${RELEASE_TAG#v}.ebuild" manifest
manifest_generation=passed
pkgcheck_setup=failed
emerge --oneshot dev-util/pkgcheck
pkgcheck_setup=passed
pkgcheck_scan=failed
pkgcheck scan --exit
pkgcheck_scan=passed
chown -R "$OVERLAY_UID:$OVERLAY_GID" /overlay
