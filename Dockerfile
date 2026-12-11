# ============================================================================
# news_ai_job（JobPulse）—— 容器化部署镜像
#
# [刻意不写 # syntax=docker/dockerfile:1]
#   那行会让 BuildKit 先去 Docker Hub 拉 docker/dockerfile 前置镜像，
#   在内网/无梯子环境直接构建失败（本机实测报 registry-1.docker.io 超时）。
#   本文件不使用任何 BuildKit 专属语法，去掉后兼容性更好。
#
# [与 TechRadar 的关键差异：这个项目"必须"有显示器]
#   config.yaml 里 job_source.headless = false，注释写得很明确：
#   Boss 直聘对无头浏览器检测很凶，可见窗口存活率更高。
#   容器里没有 X，所以镜像内装 Xvfb 并起一块虚拟屏（DISPLAY=:99），
#   让 Camoufox 以为自己在有窗口的桌面上跑——配置一行都不用改。
#
# [为什么必须容器化] 服务器 CentOS 7（OpenSSH_7.4 已确认），glibc 2.17；
#   Camoufox 基于 Firefox 156，要求 glibc >= 2.28。镜像自带 bullseye 的
#   glibc 2.31，只共用宿主内核，不动服务器系统库。
#
# [为什么是 3.10-slim-bullseye] `3.10-slim` 现指 bookworm（glibc 2.36），
#   在老内核上容易踩 clone3 被 seccomp 拦的坑；bullseye 的 glibc 2.31 更稳。
#   实测：Python 3.10.18 + glibc 2.31-13+deb11u13。
#
# [构建]
#   docker build -t news_ai_job:1.0 .
#   拉不到 Docker Hub 时：
#   docker build --build-arg BASE_IMAGE=docker.m.daocloud.io/library/python:3.10-slim-bullseye \
#                -t news_ai_job:1.0 .
#
# [⚠ bullseye 已 EOL，必须换归档源]
#   Debian 11 于 2026-08 停止支持，官方 bullseye-security 索引指向已删除的 .deb，
#   apt-get 会 404 失败（实测复现）。改用归档源（阿里云镜像）即可，见下方 RUN。
# ============================================================================

ARG BASE_IMAGE=python:3.10-slim-bullseye

# ---------- 阶段 1：只负责把浏览器内核装好 ----------
FROM ${BASE_IMAGE} AS kernel

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
    PIP_TRUSTED_HOST=pypi.tuna.tsinghua.edu.cn

ARG APT_ARCHIVE=https://mirrors.aliyun.com/debian-archive
RUN set -eux; \
    printf 'deb %s/debian bullseye main\ndeb %s/debian-security bullseye-security main\n' \
        "$APT_ARCHIVE" "$APT_ARCHIVE" > /etc/apt/sources.list; \
    apt-get -o Acquire::Check-Valid-Until=false update; \
    apt-get install -y --no-install-recommends -o Acquire::Check-Valid-Until=false \
        ca-certificates curl unzip xz-utils; \
    rm -rf /var/lib/apt/lists/*

ARG CAMOUFOX_VERSION=0.5.8
# 官方 Linux 内核包地址。国内直连 GitHub 往往只有几十 KB/s（实测 65 KB/s，
# 1.3 GB 要 5 小时，且连接会中途停滞），可用加速前缀覆盖，例如：
#   --build-arg CAMOUFOX_KERNEL_URL=https://ghfast.top/https://github.com/daijro/...
ARG CAMOUFOX_KERNEL_URL=https://github.com/daijro/camoufox/releases/download/v156.0.1-beta.36/camoufox-156.0.1-beta.36-lin.x86_64.zip
RUN pip install "camoufox==${CAMOUFOX_VERSION}"

COPY .docker-assets/ /opt/assets/

# [为什么不用 python -m camoufox fetch]
#   实测：fetch 在下载停滞/失败时会以 0 退出，构建"成功"但镜像里没有浏览器，
#   上线后才报 browser not found。这里改成 curl -fL（HTTP 失败即非零）+ 安装后
#   强制校验可执行文件存在，把问题挡在构建期。
RUN set -eux; \
    zipf="$(ls /opt/assets/camoufox-*-lin*.zip 2>/dev/null | head -1 || true)"; \
    if [ -z "$zipf" ]; then \
        echo "==> 未提供离线内核包，构建期下载：$CAMOUFOX_KERNEL_URL"; \
        curl -fL --retry 3 --retry-delay 3 -o /tmp/kernel.zip "$CAMOUFOX_KERNEL_URL"; \
        zipf=/tmp/kernel.zip; \
    else \
        echo "==> 使用离线内核包：$zipf"; \
    fi; \
    python /opt/assets/install_offline_kernel.py "$zipf"; \
    chmod +x /root/.cache/camoufox/browsers/official/*/camoufox \
             /root/.cache/camoufox/browsers/official/*/camoufox-bin; \
    du -sh /root/.cache/camoufox; \
    test -x /root/.cache/camoufox/browsers/official/*/camoufox-bin

# ---------- 阶段 2：运行镜像 ----------
FROM ${BASE_IMAGE}

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
    PIP_TRUSTED_HOST=pypi.tuna.tsinghua.edu.cn \
    TZ=Asia/Shanghai \
    DEBIAN_FRONTEND=noninteractive

# Camoufox 运行期依赖 + Xvfb（虚拟 X 服务器，供 headless=false 使用）
ARG APT_ARCHIVE=https://mirrors.aliyun.com/debian-archive
RUN set -eux; \
    printf 'deb %s/debian bullseye main\ndeb %s/debian-security bullseye-security main\n' \
        "$APT_ARCHIVE" "$APT_ARCHIVE" > /etc/apt/sources.list; \
    apt-get -o Acquire::Check-Valid-Until=false update; \
    apt-get install -y --no-install-recommends -o Acquire::Check-Valid-Until=false \
      libgtk-3-0 libdbus-glib-1-2 libxt6 libasound2 libx11-xcb1 \
      libxcomposite1 libxdamage1 libxrandr2 libgbm1 libpango-1.0-0 \
      libcairo2 libatk1.0-0 libatk-bridge2.0-0 libcups2 libnss3 libnspr4 \
      libxfixes3 libxkbcommon0 libxrender1 libxi6 libgl1 libxext6 libxcb1 \
      fonts-noto-cjk fonts-liberation tzdata ca-certificates procps \
      xvfb xauth; \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install -r requirements.txt

# [fpgen 指纹模型也必须离线预置]
#   实测：容器里第一次 Camoufox(...) 会去 GitHub 下载 1.5 MB 的 model-2/2026，
#   服务器出不了 GitHub 时直接抛 FpgenModelError，浏览器起不来。
#   fpgen-model-release.zip 已不随仓库分发（2026-10-28 移除）；若本地
#   .docker-assets/ 下有这个包就离线安装，否则构建期联网获取（仅构建机需外网）。
COPY .docker-assets/install_fpgen_model.py /opt/assets/
RUN set -eux; \
    if [ -f /opt/assets/fpgen-model-release.zip ]; then \
        python /opt/assets/install_fpgen_model.py /opt/assets/fpgen-model-release.zip; \
    else \
        echo "==> 无离线模型包，构建期联网获取"; \
        python -c "from camoufox.fpgen_model import ensure_fpgen_model as e; e()"; \
    fi

COPY main.py ./
COPY config ./config
COPY src ./src

COPY --from=kernel /root/.cache/camoufox /root/.cache/camoufox

RUN mkdir -p /app/data /app/logs

# [启动逻辑]
#   容器只提供运行环境 + 一块按需启动的虚拟屏，不负责定时。
#   调度由宿主机 cron 完成，每轮自己拉起 Xvfb 并在结束后回收：
#     crontab: 0 8 * * *
#       docker exec news_ai_job xvfb-run -a -s '-screen 0 1920x1080x24' \
#         python main.py --once
#
#   [为什么把 Xvfb 从 CMD 里挪走] 旧 CMD 在容器启动时起一块常驻 :99 虚拟屏，
#   再 while+sleep 轮询。两个后果：
#     ① 容器一重启就立刻抓一轮，与"每天 8 点"无关（假定时任务）；
#     ② 常驻 Xvfb 被 SIGKILL（docker restart 的必经路径）时无法清理
#        /tmp/.X99-lock，下次启动报 "Server is already active for display 99"，
#        浏览器连不上 display，抓取必然失败。改用 xvfb-run -a 后，
#        X server 的生命周期与单轮执行严格绑定，锁残留问题从根上消失。
#
#   [为什么是 sleep infinity] docker exec 要求容器 running；跑完即退的容器
#     既无法被 exec 进入，又会被 restart: unless-stopped 反复拉起。
CMD ["sleep", "infinity"]

