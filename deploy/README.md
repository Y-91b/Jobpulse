# JobPulse 云服务器部署手册

目标：把岗位抓取 + 飞书推送搬到云服务器，**每天 8:00 自动执行，与本机是否开机无关**。

---

## 0. 需要上传的两个文件（在 `D:\jobpulse-deploy\`）

| 文件 | 大小 | 作用 |
|---|---|---|
| `jobpulse-image.tar.gz` | 约 3GB | 打包好的运行镜像（内含 camoufox 内核，服务器无需联网下载） |
| `jobpulse-project.tar.gz` | 约 9KB | 配置 + 密钥 + 去重数据库 + compose 文件 |

---

## 1. 服务器要求

- **x86_64 架构**（ARM 服务器不适用，需要另找 ARM 版 camoufox 内核）
- 内存 ≥ 2GB（建议 4GB，Firefox 虚拟显示吃内存）
- 磁盘剩余 ≥ 20GB（镜像 10GB + 解压临时空间）
- 已装 Docker + compose 插件：
  ```bash
  curl -fsSL https://get.docker.com | sh          # 没装 docker 的话
  systemctl enable --now docker
  docker compose version                          # 确认有 compose
  ```

---

## 2. 上传文件

任选一种：

**A. 命令行 scp（本机 PowerShell）**
```powershell
scp D:\jobpulse-deploy\jobpulse-image.tar.gz root@你的服务器IP:/root/
scp D:\jobpulse-deploy\jobpulse-project.tar.gz root@你的服务器IP:/root/
```

**B. 宝塔 / FinalShell / WinSCP** 拖到 `/root/` 即可（传 3GB 大文件推荐用支持断点续传的工具）

---

## 3. 服务器上执行（复制粘贴即可）

```bash
# 1) 解压项目文件到 /opt/jobpulse（compose 在根目录，配置/密钥/数据库/src 一并到位）
mkdir -p /opt/jobpulse && cd /opt/jobpulse
tar -xzf /root/jobpulse-project.tar.gz

# 2) 一键导入镜像 + 校准时区 + 装 cron + 首次试跑
bash deploy/server-setup.sh
```

脚本会依次完成：架构/Docker 检查 → 导入镜像（`docker load`）→ 时区切到 Asia/Shanghai → 写入 cron（每天 8:00）→ 立即试跑一次。

---

## 4. 验证

```bash
crontab -l | grep jobpulse              # 应该看到 0 8 * * * ... 那一行
docker images | grep jobpulse           # 应该有 jobpulse-news-job:latest
tail -f /opt/jobpulse/logs/cron.log     # 每天的运行日志
```

试跑成功标志：日志出现 `[Feishu] 已投递到群` 且容器 `exit code 0`，飞书群收到卡片。

---

## 5. 常见问题

**① 日志出现验证码 / 页面不是岗位列表**
机房 IP 被 Boss 风控。在 `/opt/jobpulse/.env` 里加一行代理，然后重跑：
```
CRAWL_PROXY=http://代理IP:端口
CRAWL_PROXY_USERNAME=用户名      # 有就填
CRAWL_PROXY_PASSWORD=密码
```

**② 每天重复推同样的岗位**
去重库没挂上。确认 `cat /opt/jobpulse/data/news_ai_job.db` 文件存在且有增长（应用真实路径在容器内 `/usr/local/lib/python3.11/data`，compose 已挂对）。

**③ 内存不足被杀（日志出现 Killed / exit 137）**
服务器内存太小。加 swap：
```bash
fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
echo '/swapfile none swap sw 0 0' >> /etc/fstab
```

**④ 改了配置想立刻生效**
配置是挂载进容器的，改完直接重跑即可，不用重建镜像：
```bash
cd /opt/jobpulse && docker compose -f docker-compose.prod.yml up
```

**⑤ 想换执行时间**
```bash
crontab -e      # 改 0 8 前面的两个字段（分 时）
```
