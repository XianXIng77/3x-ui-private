#!/usr/bin/env bash
# Run once as root on the Linux host that owns the panel's cert mount.
set -euo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
[[ "$ROOT" =~ ^/[A-Za-z0-9_./-]+$ ]] || { echo '安装路径不能包含空格或特殊字符' >&2; exit 1; }
cd -- "$ROOT/deploy"
[[ "$EUID" == 0 ]] || { echo '请使用 root 安装前置服务' >&2; exit 1; }
for tool in docker systemctl python3 openssl sed; do command -v "$tool" >/dev/null; done
python3 -IB -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else "需要 Python 3.9 或更高版本")'
for file in setup-domain.sh domain_tls.py domain_panel.py domain-compose.yml threeui-domain.socket threeui-domain@.service; do
    test -f "$file"
done
install -m 0644 threeui-domain.socket /etc/systemd/system/threeui-domain.socket
sed "s#/opt/3x-ui#$ROOT#g" threeui-domain@.service > /etc/systemd/system/threeui-domain@.service
chmod 0644 /etc/systemd/system/threeui-domain@.service
systemctl daemon-reload
systemctl enable --now threeui-domain.socket
systemctl is-active --quiet threeui-domain.socket
echo '前置服务已启用。容器中的面板需将宿主机 /run/threeui-domain 只读挂载到容器同一路径：'
echo "  docker compose -f $ROOT/docker-compose.yml -f $ROOT/deploy/domain-panel.compose.yml up -d"
