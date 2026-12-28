#!/usr/bin/env bash
# 一键部署/升级 3x-ui 面板及其 Linux 前置服务。
# 用法：
#   sudo bash deploy/deploy.sh           # 首次部署或升级当前代码
#   sudo bash deploy/deploy.sh --pull    # 先 git pull --ff-only 再部署/升级
# 可重复执行；不会覆盖已有的 db/、cert/、ssl/ 数据。
set -euo pipefail
umask 022

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd -- "$ROOT"

PULL=0
for arg in "$@"; do
  case "$arg" in
    --pull) PULL=1 ;;
    -h|--help) sed -n '2,6p' "$0"; exit 0 ;;
    *) echo "未知参数: $arg" >&2; exit 2 ;;
  esac
done

log()  { printf '[deploy] %s\n' "$*"; }
warn() { printf '[deploy] 警告: %s\n' "$*" >&2; }
die()  { printf '[deploy] 错误: %s\n' "$*" >&2; exit 1; }

[[ "$EUID" == 0 ]] || die "请使用 root 运行：sudo bash deploy/deploy.sh"

for tool in git docker systemctl python3 openssl sed curl; do
  command -v "$tool" >/dev/null 2>&1 || die "缺少依赖命令: $tool"
done
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' || die "需要 Python 3.9 或更高版本"

if ! docker info >/dev/null 2>&1; then
  systemctl start docker >/dev/null 2>&1 || true
fi
docker info >/dev/null 2>&1 || die "Docker 服务未运行，请先启动 docker"

if docker compose version >/dev/null 2>&1; then
  COMPOSE=(docker compose)
elif command -v docker-compose >/dev/null 2>&1; then
  COMPOSE=(docker-compose)
else
  die "未找到 docker compose / docker-compose"
fi

# 优先使用各服务器私有的 compose 文件（若存在），否则用仓库内标准文件。
COMPOSE_FILE=docker-compose.yml
[[ -f docker-compose.private.yml ]] && COMPOSE_FILE=docker-compose.private.yml
COMPOSE=( "${COMPOSE[@]}" -f "$COMPOSE_FILE" )
log "使用 compose 文件: $COMPOSE_FILE"

if [[ "$PULL" == 1 ]]; then
  git rev-parse --is-inside-work-tree >/dev/null 2>&1 || die "--pull 需要在 git 仓库中运行"
  log "拉取最新代码 (git pull --ff-only) ..."
  git pull --ff-only || die "git pull 失败，请先处理本地改动或分支差异"
fi

SERVICE=$("${COMPOSE[@]}" config --services 2>/dev/null | head -n1 || true)
[[ -n "$SERVICE" ]] || die "无法从 $COMPOSE_FILE 解析服务名"

OLD_CID=$("${COMPOSE[@]}" ps -q "$SERVICE" 2>/dev/null | head -n1 || true)
OLD_IMAGE_ID=""
OLD_IMAGE_NAME=""
if [[ -n "$OLD_CID" ]]; then
  OLD_IMAGE_ID=$(docker inspect -f '{{.Image}}' "$OLD_CID" 2>/dev/null || true)
  OLD_IMAGE_NAME=$(docker inspect -f '{{.Config.Image}}' "$OLD_CID" 2>/dev/null || true)
fi

# 1. 宿主前置服务（幂等）
log "安装/刷新宿主机前置服务 (threeui-domain.socket) ..."
bash "$ROOT/deploy/install-domain-worker.sh" >/dev/null
systemctl is-active --quiet threeui-domain.socket || die "threeui-domain.socket 未运行"
[[ -S /run/threeui-domain/control.sock ]] || die "未找到 /run/threeui-domain/control.sock"

# 2. 数据备份（只读现有数据，绝不覆盖 db/cert/ssl）
TS=$(date +%Y%m%d-%H%M%S)
BACKUP_DIR="$ROOT/backup/deploy-$TS"
if [[ -f "$ROOT/db/x-ui.db" ]]; then
  mkdir -p "$BACKUP_DIR"
  log "备份数据库到 $BACKUP_DIR/x-ui.db ..."
  python3 - "$ROOT/db/x-ui.db" "$BACKUP_DIR/x-ui.db" <<'PY'
import sqlite3, sys
src = sqlite3.connect(sys.argv[1])
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)
dst.close(); src.close()
PY
else
  log "未发现已有数据库 (db/x-ui.db)，按首次部署处理"
fi

# 3. 构建镜像（失败不影响正在运行的旧容器）
log "构建镜像 ..."
"${COMPOSE[@]}" build || die "镜像构建失败，旧容器保持原样未改动"

# 4. 启动/重建容器
log "启动/重建容器 ..."
if ! "${COMPOSE[@]}" up -d; then
  if [[ -n "$OLD_IMAGE_ID" && -n "$OLD_IMAGE_NAME" ]]; then
    warn "容器启动失败，回滚旧镜像 $OLD_IMAGE_NAME ..."
    docker tag "$OLD_IMAGE_ID" "$OLD_IMAGE_NAME"
    "${COMPOSE[@]}" up -d || true
  fi
  die "容器启动失败"
fi

# 5. 健康检查
CID=$("${COMPOSE[@]}" ps -q "$SERVICE" | head -n1 || true)
[[ -n "$CID" ]] || die "未找到启动后的容器"

ok=0
for _ in $(seq 1 30); do
  if docker inspect -f '{{.State.Running}}' "$CID" 2>/dev/null | grep -q true; then
    if docker exec "$CID" sh -c 'curl -fsS -o /dev/null http://127.0.0.1:2053/ || curl -fksS -o /dev/null https://127.0.0.1:2053/' >/dev/null 2>&1; then
      ok=1
      break
    fi
  fi
  sleep 1
done

if [[ "$ok" != 1 ]]; then
  warn "健康检查失败：面板未响应，最近日志："
  docker logs --tail 30 "$CID" >&2 || true
  if [[ -n "$OLD_IMAGE_ID" && -n "$OLD_IMAGE_NAME" ]]; then
    warn "回滚旧镜像 $OLD_IMAGE_NAME ..."
    docker tag "$OLD_IMAGE_ID" "$OLD_IMAGE_NAME"
    "${COMPOSE[@]}" up -d || true
  fi
  die "部署失败，已尝试回滚"
fi

if ! docker exec "$CID" test -S /run/threeui-domain/control.sock 2>/dev/null; then
  warn "容器内看不到 /run/threeui-domain/control.sock，前置任务可能报错，请检查 $COMPOSE_FILE 的挂载配置"
else
  log "容器挂载与前置信道正常"
fi

# 通过宿主机 socket 探测前置服务
if python3 - <<'PY' >/dev/null 2>&1
import socket
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.settimeout(10)
s.connect("/run/threeui-domain/control.sock")
s.sendall(b'{"operation":"history"}\n')
assert b'"tasks"' in s.recv(65536)
PY
then
  log "前置服务响应正常"
else
  warn "前置服务 socket 探测失败"
fi

if [[ -d "$BACKUP_DIR" ]]; then
  log "部署完成 ✅ 容器: $CID，数据库备份: $BACKUP_DIR"
else
  log "部署完成 ✅ 容器: $CID"
fi
