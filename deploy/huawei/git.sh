#!/bin/sh
# Run in a dedicated Git clone. The old compose directory stays intact.
set -eu
umask 077
cd "$(dirname "$0")/../.."
root=$(pwd)
d="$root/deploy/huawei"
envfile="$d/.env"
fail() { echo "$*" >&2; exit 1; }
[ -z "${COMPOSE_FILE:-}" ] || fail "请先取消当前 shell 的 COMPOSE_FILE"
case "${1:-}" in
  setup)
    [ "$#" = 3 ] || fail "用法: sh deploy/huawei/git.sh setup 旧部署绝对路径 公网IPv4"
    [ -f "$2/.env" ] && [ -f "$2/compose.yaml" ] || fail "未找到旧部署"
    [ ! -e "$envfile" ] || fail "已存在 .env，未覆盖"
    case "$3" in *[!0-9.]*|'') fail "请填写公网 IPv4" ;; esac
    cid=$(cd "$2" && docker compose ps -q risk)
    [ -n "$cid" ] || fail "需在旧服务运行期间读取卷名"
    vol=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/app/data"}}{{.Name}}{{end}}{{end}}' "$cid")
    [ -n "$vol" ] || fail "无法核对旧卷"
    # Keep operator secrets outside git and preserve notification settings.
    grep -E '^(AUTH_PASSWORD|TSP_RISK_NOTIFY|TSP_RISK_WEBHOOK|TSP_RISK_FEISHU_SECRET|TSP_PORT)=' "$2/.env" > "$envfile"
    printf '\nTSP_PUBLIC_IP=%s\nTSP_DATA_VOLUME=%s\n' "$3" "$vol" >> "$envfile"
    printf 'TSP_MYSQL_PASSWORD=%s\nMYSQL_ROOT_PASSWORD=%s\n' "$(openssl rand -hex 24)" "$(openssl rand -hex 32)" >> "$envfile"
    echo "已读取原卷名 $vol。请妥善备份 $envfile。"
    exit 0 ;;
  prepare|migrate|update|activate|status|backup) ;;
  *) fail "用法: sh deploy/huawei/git.sh setup|prepare|migrate|update|status|backup" ;;
esac
[ -f "$envfile" ] || fail "尚未配置云端 .env"
compose() { docker compose -p tsp-shared --env-file "$envfile" -f "$d/compose.git.yaml" "$@"; }
compose config -q
build() {
  if [ "${TSP_CN_MIRRORS:-0}" = 1 ]; then
    python3 deploy/huawei/build.py --cn
  else
    python3 deploy/huawei/build.py
  fi
}
database() { compose up -d --wait --wait-timeout 180 db; }
mobile_schema() {
  compose exec -T db sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql -uroot tsp' < "$d/mobile-schema.sql"
}
start() { compose up -d --wait --wait-timeout 180 risk gateway; compose ps; }
backup() {
  dir="$HOME/tsp-private-backups"
  mkdir -p "$dir"
  dump=$(mktemp "$dir/mysql-$(date +%Y%m%d-%H%M%S)-XXXXXX")
  compose exec -T db sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysqldump --single-transaction --no-tablespaces -uroot tsp' > "$dump"
  test -s "$dump"
  mv "$dump" "$dump.sql"
  echo "MySQL 已备份到 $dump.sql"
}
case "$1" in
  status) compose ps ;;
  prepare)
    build
    compose pull gateway
    database
    mobile_schema
    compose run --rm -T --no-deps risk python -m app.custom.portfolio_risk.migrate
    echo "演练完成，原服务仍运行。请核对批次数，再停旧服务。" ;;
  migrate)
    vol=$(sed -n 's/^TSP_DATA_VOLUME=//p' "$envfile")
    docker volume inspect "$vol" >/dev/null
    busy=$(docker ps -q --filter "volume=$vol")
    [ -z "$busy" ] || fail "原数据卷仍有服务运行。请先停旧 risk。"
    database
    mobile_schema
    dir="$HOME/tsp-private-backups"
    mkdir -p "$dir"
    file=$(mktemp "$dir/v13-$(date +%Y%m%d-%H%M%S)-XXXXXX")
    docker run --rm --pull=never --network none --read-only --cap-drop ALL \
      --mount "type=volume,source=$vol,target=/app/data,readonly" --entrypoint tar \
      tsp-portfolio:1.4.0 -C /app/data -czf - . > "$file"
    tar -tzf "$file" | grep -q 'user_data/auth.json' || fail "认证备份缺失"
    mv "$file" "$file.tar.gz"
    echo "原卷备份 $file.tar.gz"
    compose run --rm -T --no-deps risk python -m app.custom.portfolio_risk.migrate --apply
    start ;;
  backup) backup ;;
  update)
    test "$(git branch --show-current)" = codex/v1.4-cloud || fail "请使用 V1.4 分支"
    git diff --quiet && git diff --cached --quiet || fail "部署目录存在未提交代码"
    backup
    git pull --ff-only origin codex/v1.4-cloud
    exec sh deploy/huawei/git.sh activate ;;
  activate)
    build
    database
    mobile_schema
    start ;;
esac
