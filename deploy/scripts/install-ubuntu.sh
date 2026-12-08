#!/usr/bin/env bash
# Run manually on the authorized Ubuntu server. Does not open firewall ports.
set -euo pipefail
[[ $(id -u) -eq 0 ]] || { echo 'Run with sudo.' >&2; exit 1; }
. /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 ]] || { echo 'This installer targets Ubuntu 24.04.' >&2; exit 1; }
[[ $(dpkg --print-architecture) == arm64 ]] || { echo 'This installer targets ARM64.' >&2; exit 1; }
apt-get update
apt-get install -y ca-certificates curl python3 certbot openssl
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $VERSION_CODENAME
Components: stable
Architectures: arm64
Signed-By: /etc/apt/keyrings/docker.asc
EOF
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker
install -m 0750 -d /opt/next-item /opt/next-item/shared /opt/next-item/shared/acme
install -m 0700 -d /opt/next-item/backups
docker compose version
echo 'Docker installed. No cloud networking or firewall rules were changed.'
