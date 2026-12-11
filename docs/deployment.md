# 部署说明 · Docker（CentOS 7 / 校园服务器 10.191.44.66）

> 与 `TechRadar_Digest` 同一套镜像思路，差异集中在**一个点**：本项目
> `config.yaml` 里 `job_source.headless = false`（Boss 直聘反爬，必须有可见窗口），
> 所以镜像内额外装了 Xvfb 虚拟屏。其余细节见姊妹项目
> `TechRadar_Digest/docs/deployment.md`。

---

## 一、目标环境（已核实）

| 事实 | 证据 | 信心 |
|---|---|---|
| 服务器 CentOS 7 级老系统 | SSH banner `SSH-2.0-OpenSSH_7.4` | 高 |
| 系统 glibc 2.17，装不了 Camoufox（要求 ≥2.28） | 由此推出必须容器化 | 高 |

镜像内是 Debian bullseye：Python **3.10.18** + glibc **2.31**（实测）。
容器只共用宿主内核，不动服务器系统库。

---

## 二、与其他项目的两个关键差异

### 1. 必须有虚拟屏（Xvfb）

`config.yaml`：

```yaml
job_source:
  headless: false    # Boss 对无头浏览器检测很凶，必须 False（会弹窗口，属预期）
```

容器里没有 X，所以镜像：

- 装了 `xvfb`、`xauth`
- 启动时先 `Xvfb :99 -screen 0 1920x1080x24 &`，再 `export DISPLAY=:99`
- **不设** `MOZ_HEADLESS`（设了就等于强制无头，正好踩反爬）

`config.yaml` 一行都不用改。

### 2. 本项目的运行节奏

`push.cooldown_hours = 6`，所以容器默认每 **6 小时**跑一轮
（`RUN_INTERVAL_SECONDS=21600`，可在 `docker-compose.yml` 里改）。

---

## 三、部署相关文件

| 路径 | 作用 | 进仓库 |
|---|---|---|
| `Dockerfile` | 两阶段：kernel 装内核，runtime 装依赖 + Xvfb | 是 |
| `docker-compose.yml` | `restart: unless-stopped`、`env_file: .env`、挂载 `./data` `./logs` | 是 |
| `requirements.txt` | 镜像内依赖清单（由 pyproject 派生） | 是 |
| `.dockerignore` | 裁剪上下文，排除 `.venv/` `.git/` `data/` `logs/` `.env` | 是 |
| `.docker-assets/install_offline_kernel.py` | 离线装内核脚本 | 是 |
| `.docker-assets/install_fpgen_model.py` | 离线装 fpgen 指纹模型 | 是 |
| `.docker-assets/fpgen-model-release.zip` | 指纹模型包（1.5 MB，**已入库**，clone 即有） | 是 |
| `.docker-assets/camoufox-<ver>-lin.x86_64.zip` | 官方 Linux 内核包（约 1.3 GB，**需自己传**） | 否 |
| `.env` | 真实密钥，只在宿主机 | 否 |

> 为什么用 `requirements.txt` 而不是 `pip install .`：`pyproject.toml` 写的是
> `requires-python = ">=3.11"`，而部署镜像按要求用 3.10，元数据会拒装。
> 代码全量通过 3.10 语法校验，依赖包也都支持 3.10。

---

## 四、服务器端步骤（MobaXterm 逐行粘贴）

### 1. 确认位置并拉代码

```bash
cd /var/www && ls -1          # 只应有你自己的目录，别动其他小组的项目
sudo git clone https://gitee.com/ma-lichen/job_pulse.git
```

> 注意：仓库名是 `job_pulse`，clone 下来的**目录名就是 `job_pulse`**（不是 `JobPulse`）。
> 这与本地目录名不同属正常，镜像名仍是 `news_ai_job:1.0`。

### 2. 上传两个文件：`.env` 与浏览器内核包（都必须）

#### (a) `.env`

```bash
# 本机执行
scp -P 22 "D:/!pythonproject/feishu_bot/JobPulse/.env" 用户名@10.191.44.66:/var/www/job_pulse/.env
```

```bash
sudo chmod 600 /var/www/job_pulse/.env
```

#### (b) 浏览器内核包 1.23 GB

服务器大概率出不了 GitHub，不传会在构建期卡住或失败。

```bash
# 本机执行。文件名必须保持原样（构建脚本按 camoufox-*-lin*.zip 匹配）
scp -P 22 \
  "D:/!pythonproject/feishu_bot/JobPulse/.docker-assets/camoufox-156.0.1-beta.36-lin.x86_64.zip" \
  用户名@10.191.44.66:/var/www/job_pulse/.docker-assets/
```

服务器上核对字节数，**必须正好 `1294875941`**：

```bash
ls -l /var/www/job_pulse/.docker-assets/*.zip
```

不一致时续传（比 `scp` 重传整个包省时间）：

```bash
rsync -avP --partial \
  "D:/!pythonproject/feishu_bot/JobPulse/.docker-assets/camoufox-156.0.1-beta.36-lin.x86_64.zip" \
  用户名@10.191.44.66:/var/www/job_pulse/.docker-assets/
```

> 校园网上行 2~10 MB/s，预计 2~10 分钟。别用 SFTP 图形面板拖 1.23 GB，容易卡死。

### 3. 构建并启动

```bash
cd /var/www/job_pulse

# 拉不到 Docker Hub 时：
#   export BASE_IMAGE=docker.m.daocloud.io/library/python:3.10-slim-bullseye

sudo docker compose up -d --build
```

> 请等待手动输入密码或回车执行（`sudo` 会要密码）。

### 4. 验证

```bash
sudo docker compose ps
sudo docker compose logs -f
```

看虚拟屏是否起来了：

```bash
sudo docker compose exec news-ai-job sh -c 'ls -l /tmp/.X11-unix/ ; echo DISPLAY=$DISPLAY'
```

应能看到 `X99` 套接字（`DISPLAY` 在 CMD 里导出，`exec` 进去看不到变量属正常，
关键是 `/tmp/.X11-unix/X99` 存在、`Xvfb` 进程活着）：

```bash
sudo docker compose exec news-ai-job sh -c 'ps aux | grep -c "[X]vfb"'
```

只跑一轮看看（不常驻）：

```bash
sudo docker compose run --rm news-ai-job python main.py --once --dry-run
sudo docker compose run --rm news-ai-job python main.py --stats
```

### 5. 常用运维

```bash
sudo docker compose down            # 停（./data ./logs 保留）
sudo docker compose up -d           # 起
sudo docker compose up -d --build   # 更新代码后重建
```

---

## 五、排错表

| 现象 | 原因 | 处理 |
|---|---|---|
| `apt-get` 报 bullseye-security 404 | 用了已 EOL 的官方源 | 本 Dockerfile 已改归档源，别改回 `deb.debian.org` |
| 日志 `Missing X server or $DISPLAY` | Xvfb 没起来 | `docker compose logs` 看 `/tmp/xvfb.log`；确认镜像含 `xvfb` |
| 抓到 0 条岗位 | Boss 风控 / 服务器 IP 被限 / 无外网 | 先在容器内 `curl -I https://www.zhipin.com` 验证出网 |
| 容器反复重启 | 进程秒退 | `docker compose logs --tail=100`；常见是 `.env` 缺失或缺内核 |
| 内存被吃满 | Boss 页面重 | compose 已限 `mem_limit: 3g`，按服务器规格调整 |
| 每轮推重复岗位 | `./data` 没挂上，去重库丢失 | 检查 volumes |
| 页面中文乱码/方块 | 缺字体 | 镜像已装 `fonts-noto-cjk` |

---

## 六、硬性约束

1. **绝不 `COPY . .`** —— `.env` 会进镜像层。当前只拷贝 `main.py / config / src`。
2. **`.env` 不进 git** —— 靠 `env_file` 运行时注入。
3. **不放错目录** —— `/var/www` 下并排有其他小组项目；本项目目录是 `job_pulse`。
