#!/usr/bin/env bash
# ===================================================================
#  JobPulse 服务器端一键部署脚本（在 Linux 云服务器上以 root 执行）
#  用法： bash server-setup.sh
#  前提： 1) 已上传 jobpulse-image.tar.gz 到 /root/
#         2) 已把项目包解压到 /opt/jobpulse（含 docker-compose.prod.yml / config / data / .env）
# ===================================================================
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/jobpulse}"
IMAGE_TAR="${IMAGE_TAR:-/root/jobpulse-image.tar.gz}"
IMAGE_SRC="jobpulse-master-news-job:latest"
IMAGE_DST="jobpulse-news-job:latest"
CRON_HOUR="${CRON_HOUR:-8}"

echo "== 1/5 检查运行环境 =="
ARCH="$(uname -m)"
if [ "$ARCH" != "x86_64" ]; then
    echo "❌ 需要 x86_64 架构，当前是 $ARCH（ARM 服务器需要另找 ARM 版 camoufox 内核）"
    exit 1
fi
command -v docker >/dev/null 2>&1 || {
    echo "❌ 未安装 Docker。Debian/Ubuntu: curl -fsSL https://get.docker.com | sh"
    exit 1
}
docker info >/dev/null 2>&1 || { echo "❌ Docker 守护进程未运行：systemctl start docker"; exit 1; }
if docker compose version >/dev/null 2>&1; then
    DC="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
    DC="docker-compose"
else
    echo "❌ 缺少 compose 插件。CentOS 7 尝试：yum install -y docker-compose-plugin"
    exit 1
fi

# SELinux（CentOS 常见坑）：强制模式会挡住容器读写挂载目录，
# compose 里已全部加 :z 重打标签，这里只做提示性检测
if command -v getenforce >/dev/null 2>&1 && [ "$(getenforce 2>/dev/null)" = "Enforcing" ]; then
    echo "ℹ️  SELinux 为 Enforcing，已通过 compose 的 :z 标记兼容；若仍报 Permission denied 再考虑 setenforce 0"
fi

# crontab（CentOS 最小安装可能没有 cronie）
if ! command -v crontab >/dev/null 2>&1; then
    echo "未检测到 crontab，尝试安装 cronie ..."
    yum install -y cronie >/dev/null 2>&1 || apt-get install -y cron >/dev/null 2>&1 || true
    command -v crontab >/dev/null 2>&1 || { echo "❌ crontab 安装失败，请手动执行：yum install -y cronie"; exit 1; }
fi
systemctl is-active crond >/dev/null 2>&1 || systemctl enable --now crond 2>/dev/null || true
echo "✅ 架构 $ARCH / Docker $(docker version --format '{{.Server.Version}}') / $DC"

echo "== 2/5 导入镜像 =="
if docker image inspect "$IMAGE_DST" >/dev/null 2>&1; then
    echo "镜像 $IMAGE_DST 已存在，跳过导入"
elif [ -f "$IMAGE_TAR" ]; then
    echo "正在导入（约 6GB，需要几分钟）..."
    gunzip -c "$IMAGE_TAR" | docker load
    docker tag "$IMAGE_SRC" "$IMAGE_DST" 2>/dev/null || true
else
    echo "❌ 找不到镜像包：$IMAGE_TAR"
    exit 1
fi
docker image inspect "$IMAGE_DST" >/dev/null 2>&1 || { echo "❌ 镜像导入失败，检查 $IMAGE_TAR"; exit 1; }
echo "✅ 镜像就绪：$IMAGE_DST ($(docker image inspect -f '{{.Size}}' "$IMAGE_DST" | awk '{printf "%.1fGB", $1/1024/1024/1024}'))"

echo "== 3/5 校准时区（cron 的 $CRON_HOUR 点按服务器本地时间算）=="
CUR_TZ="$(timedatectl show -p Timezone --value 2>/dev/null || echo unknown)"
if [ "$CUR_TZ" != "Asia/Shanghai" ]; then
    echo "当前时区 $CUR_TZ -> 切换为 Asia/Shanghai"
    timedatectl set-timezone Asia/Shanghai 2>/dev/null \
        || echo "⚠️  切换失败，请手动执行： timedatectl set-timezone Asia/Shanghai"
fi
echo "✅ 服务器时间：$(date '+%Y-%m-%d %H:%M:%S %Z')"

echo "== 4/5 安装每日定时任务 =="
mkdir -p "$APP_DIR/logs" "$APP_DIR/data"
# crontab 字段顺序是「分 时」，分钟加 0-4 随机抖动避免每天同一秒访问 Boss
CRON_LINE="$((RANDOM % 5)) $CRON_HOUR * * * cd $APP_DIR && $(command -v docker) compose -f docker-compose.prod.yml up >> $APP_DIR/logs/cron.log 2>&1 # jobpulse-cron"
( crontab -l 2>/dev/null | grep -v 'jobpulse-cron' || true; echo "$CRON_LINE" ) | crontab -
echo "✅ 已安装：$(crontab -l | grep jobpulse-cron)"

echo "== 5/5 首次试跑（约 3-8 分钟，日志实时输出）=="
cd "$APP_DIR"
# [注意] $DC 含空格（"docker compose"），这里必须不加引号，
# 让 bash 按空格拆成两个词执行；加引号会去找名为 "docker compose" 的文件
$DC -f docker-compose.prod.yml up
RC=$?
echo
if [ $RC -eq 0 ]; then
    echo "🎉 试跑成功：exit code 0，去飞书群确认是否收到卡片"
else
    echo "⚠️  试跑失败：exit code $RC，排查命令："
    echo "    cd $APP_DIR && tail -80 logs/cron.log"
    echo "    或看完整日志： docker logs my-news-job"
fi
echo "以后每天 $CRON_HOUR 点自动执行，日志在 $APP_DIR/logs/cron.log"
