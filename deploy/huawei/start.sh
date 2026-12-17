#!/bin/sh
# Run inside the unpacked Linux AMD64 bundle. No source tree or registry login needed.
set -eu
cd "$(dirname "$0")"
umask 077

case "$(uname -m)" in
    x86_64|amd64) ;;
    *) echo '此离线包仅适用于 Linux x86_64。' >&2; exit 1 ;;
esac
if [ "$#" -gt 1 ]; then
    echo '用法: sh start.sh 公网IPv4' >&2
    exit 1
fi
ip=${1:-}
if [ -z "$ip" ] && [ -f .env ]; then
    ip=$(sed -n 's/^TSP_PUBLIC_IP=//p' .env)
fi
if [ -z "$ip" ] && [ -t 0 ]; then
    printf '请输入华为云服务器的公网 IPv4 地址: '
    read -r ip
fi
case "$ip" in
    ''|*[!0-9.]*) echo '请执行 sh start.sh 公网IPv4，只填写数字和点。' >&2; exit 1 ;;
esac
if ! printf '%s\n' "$ip" | awk -F '[.]' '
    NF != 4 { exit 1 }
    { for (i=1; i<=4; i++) if ($i == "" || $i ~ /^0[0-9]/ || $i > 255) exit 1 }
    $1 == 0 || $1 == 10 || $1 == 127 || $1 >= 224 ||
    ($1 == 192 && $2 == 168) || ($1 == 169 && $2 == 254) ||
    ($1 == 172 && $2 >= 16 && $2 <= 31) || ($1 == 100 && $2 >= 64 && $2 <= 127) { exit 1 }
'; then
    echo '请填写华为云控制台显示的公网 IPv4，不含协议、端口或路径。' >&2
    exit 1
fi
if [ -e compose.override.yaml ] || [ -e compose.override.yml ]; then
    echo '检测到已有的 Compose 覆盖文件。请在独立的 tsp-huawei-ip 目录运行 IP 版。' >&2
    exit 1
fi
docker compose version >/dev/null
docker info >/dev/null
if [ ! -f .env ]; then
    password=$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')
    [ "${#password}" -eq 48 ] || exit 1
    (set -C; sed "s/^AUTH_PASSWORD=$/AUTH_PASSWORD=$password/" .env.example > .env)
    unset password
    echo '已在 .env 生成随机初始密码。请保管好此文件。'
fi
chmod 600 .env
if grep -q '^TSP_PUBLIC_IP=' .env; then
    sed -i "s/^TSP_PUBLIC_IP=.*/TSP_PUBLIC_IP=$ip/" .env
else
    printf '\nTSP_PUBLIC_IP=%s\n' "$ip" >> .env
fi
port=$(sed -n 's/^TSP_PORT=//p' .env)
port=${port:-3018}
case "$port" in
    *[!0-9]*|0*) echo 'TSP_PORT 需为有效的数字端口' >&2; exit 1 ;;
esac
if [ "$port" = 80 ] || [ "${#port}" -gt 5 ] || [ "$port" -gt 65535 ]; then
    echo 'TSP_PORT 需为 1 到 65535 之间且非 80 的端口' >&2
    exit 1
fi
# Use only this instance's settings, even if an unrelated service exported the same variables.
unset AUTH_PASSWORD TSP_PUBLIC_IP TSP_PORT TSP_DOMAIN FUYAO_API_KEY TSP_RISK_NOTIFY TSP_RISK_WEBHOOK TSP_RISK_FEISHU_SECRET
unset COMPOSE_FILE COMPOSE_PROJECT_NAME
docker compose config --quiet
if [ -f images.tar ]; then
    docker image load --input images.tar
fi
docker compose up -d --wait --wait-timeout 90
docker compose ps
echo "证书签发后用手机访问 https://$ip:$port/ 。若浏览器提示证书异常，请暂停登录并查看 docker compose logs --tail=40 gateway。"
echo "首次登录请在自己的 SSH 终端执行 grep '^AUTH_PASSWORD=' .env 查看初始密码。"
