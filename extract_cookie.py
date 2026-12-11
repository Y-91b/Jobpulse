# -*- coding: utf-8 -*-
"""
=====================================================================
[文件] extract_cookie.py
[职责] 用项目已有的 Camoufox 起一个「可见」的浏览器，让你手动扫码登录
      Boss 直聘，然后把登录态 Cookie 拼成标准请求头字符串，写回 .env 的
      BOSS_COOKIE= 字段。

[为什么不在 DevTools 里抄]
      zhipin.com 有反调试（一按 F12 就循环 debugger），而且 httpOnly 的
      Cookie 在 document.cookie 里根本读不到。让浏览器自己把 context 里的
      Cookie 交出来，是唯一既完整又不受反调试影响的路子。

[用法]
      cd D:\\!pythonproject\\feishu_bot\\JobPulse
      .venv\\Scripts\\python.exe extract_cookie.py

      可选参数：
        --env PATH        指定 .env 路径（默认项目根 .env）
        --url URL         登录后打开的目标页（默认 AI 岗位搜索页）
        --check           不启浏览器，只检查现有 .env 里的 Cookie 是否像样
        --from-file PATH  从文本文件读取 Cookie 并写入 .env（离线补录用）
        --dry-run         只打印将要写入的内容摘要，不改文件

[安全]
      全程不打印 Cookie 值，只打印条数与关键字段名；写文件前自动备份
      .env 为 .env.bak.YYYYmmdd_HHMMSS。
=====================================================================
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_ENV = PROJECT_ROOT / ".env"
DEFAULT_URL = "https://www.zhipin.com/web/geek/job?query=AI&city=101010100"

ENV_KEY = "BOSS_COOKIE"

# [表面] Boss 真正参与鉴权/风控的字段
# [本质] wt2 / wbg 是登录成功后服务端下发的令牌，缺这两个基本等于没登录；
#        __zp_stoken__ 是前端算出来的反爬签名（有时要页面脚本跑完才有），
#        zp_at / __cst 是账号会话附属，缺了通常也能用。
#        字段名会随改版变化，所以脚本仍然全量保存，这里只用来做健康检查。
REQUIRED_FIELDS = ("wt2", "wbg")
RECOMMENDED_FIELDS = ("__zp_stoken__", "zp_at", "__cst")

# [表面] 明显与鉴权无关的埋点/统计 Cookie
# [本质] 保留它们对服务端无害，但会把 .env 撑长几千字符；剔除可减小体积。
#        注意：剔除只针对访问统计类，不动任何可能被签名的字段。
NOISE_PREFIXES = ("Hm_lvt_", "Hm_lpvt_", "HMACCOUNT", "_clck", "_clsk", "_ga", "_gid")


def log(msg: str) -> None:
    print(msg, flush=True)


# =====================================================================
# Cookie 处理
# =====================================================================

def is_noise(name: str) -> bool:
    return any(name.startswith(p) for p in NOISE_PREFIXES)


def cookies_to_header(cookies: list[dict], keep_noise: bool = False) -> str:
    """
    # [表面] Playwright 的 cookie 列表 -> "k1=v1; k2=v2" 字符串
    # [本质] 只取 name/value；按 domain 过滤掉非 zhipin 的（Camoufox 自带
    #        的内核域名 Cookie 混进来会让请求头多出无关字段）
    # [后果] 产出的字符串可以直接整段塞进 HTTP 请求头 Cookie 字段
    """
    pairs: list[str] = []
    seen: set[str] = set()
    for c in cookies:
        name = str(c.get("name") or "").strip()
        value = str(c.get("value") or "").strip()
        if not name or name in seen:
            continue
        domain = str(c.get("domain") or "")
        if "zhipin.com" not in domain:
            continue
        if not keep_noise and is_noise(name):
            continue
        seen.add(name)
        pairs.append(f"{name}={value}")
    return "; ".join(pairs)


def health_report(cookie_str: str) -> tuple[list[str], list[str]]:
    """
    # [表面] 检查关键字段，返回 (缺失的必需字段, 缺失的建议字段)
    # [本质] 只把 wt2/wbg 当硬门槛：__zp_stoken__ 是 JS 现算的签名，
    #        有时要页面多跑一会儿才有，把它当必需会误报「登录失败」
    # [后果] 缺令牌才报错，缺签名只提醒，不会因为一个可选字段白折腾一轮
    """
    names = {p.split("=", 1)[0].strip() for p in cookie_str.split(";") if "=" in p}
    missing_required = [k for k in REQUIRED_FIELDS if k not in names]
    missing_recommended = [k for k in RECOMMENDED_FIELDS if k not in names]
    return missing_required, missing_recommended


# =====================================================================
# .env 读写
# =====================================================================

def update_env_file(env_path: Path, cookie_str: str, dry_run: bool = False) -> str:
    """
    # [表面] 把 cookie_str 写到 .env 的 BOSS_COOKIE= 行
    # [本质] 必须整行替换而不是追加：否则会出现两行 BOSS_COOKIE，
    #        python-dotenv 取最后一个，旧值若在后面就会把新值盖掉
    # [后果] 幂等——跑多少次都只有一行，且其余键原样保留
    """
    if not env_path.exists():
        raise SystemExit(f"[x] 找不到 .env：{env_path}")

    original = env_path.read_text(encoding="utf-8")
    line = f"{ENV_KEY}={cookie_str}"

    # [表面] 多行粘贴会把换行带进值里，直接坏掉整个 .env
    if "\n" in cookie_str or "\r" in cookie_str:
        raise SystemExit("[x] Cookie 里含换行，请确认复制的是单行字符串（值中间不应有回车）")

    pattern = re.compile(rf"(?m)^{ENV_KEY}=.*$")
    if pattern.search(original):
        updated = pattern.sub(lambda _m: line, original, count=1)
        action = "已替换原有行"
    else:
        updated = original.rstrip("\n") + "\n\n" + line + "\n"
        action = "已追加新行"

    if dry_run:
        log(f"[dry-run] {action}（长度 {len(cookie_str)} 字符），未写入文件")
        return action

    backup = env_path.with_name(f".env.bak.{datetime.now():%Y%m%d_%H%M%S_%f}")
    shutil.copy2(env_path, backup)
    env_path.write_text(updated, encoding="utf-8", newline="\n")
    log(f"[OK] {action}；原文件已备份为 {backup.name}")
    return action


# =====================================================================
# 浏览器取 Cookie
# =====================================================================

def grab_from_browser(url: str) -> list[dict]:
    """
    # [表面] 起可见浏览器，等你在窗口里扫码登录，回车后交出 context 的 Cookie
    # [本质] 只有浏览器自己知道 httpOnly Cookie；用 context.cookies() 拿到的
    #        是完整集合，比 DevTools 里抄 Request Header 更全，也不受反调试影响
    # [后果] 返回 Playwright cookie dict 列表（含 domain/expires 等元信息）
    """
    from camoufox import DefaultAddons
    from camoufox.sync_api import Camoufox

    log("[..] 正在启动 Camoufox（会弹出一个 Firefox 窗口，属正常）…")
    with Camoufox(humanize=True, headless=False, exclude_addons=[DefaultAddons.UBO]) as browser:
        page = browser.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        log("")
        log("=" * 62)
        log("请在打开的浏览器窗口里完成登录：")
        log("  · 右上角「登录/注册」→ 扫码 / 手机号验证码")
        log("  · 登录后确认页面右上角出现你的头像或「我的简历」")
        log("  · 若出现滑块/安全验证，请手动拖过去")
        log("=" * 62)
        try:
            input("\n登录完成后，回到本终端按【回车】继续…")
        except EOFError:
            log("[!] 没有检测到终端输入，直接按已登录处理")
        # [表面] 给页面 3 秒沉淀 Cookie（登录成功后台还会再种几个）
        page.wait_for_timeout(3000)
        return page.context.cookies()


# =====================================================================
# 入口
# =====================================================================

def main() -> int:
    ap = argparse.ArgumentParser(description="抓取 Boss 直聘登录 Cookie 并写入 .env")
    ap.add_argument("--env", default=str(DEFAULT_ENV), help="目标 .env 路径")
    ap.add_argument("--url", default=DEFAULT_URL, help="登录后打开的目标页")
    ap.add_argument("--check", action="store_true", help="只检查现有 .env，不启浏览器")
    ap.add_argument("--from-file", default="", help="从文本文件读取 Cookie 字符串")
    ap.add_argument("--dry-run", action="store_true", help="只打印摘要，不写文件")
    ap.add_argument("--keep-noise", action="store_true", help="保留统计类 Cookie")
    args = ap.parse_args()

    env_path = Path(args.env)

    # ---- 模式一：只体检 ----
    if args.check:
        if not env_path.exists():
            log(f"[x] 找不到 {env_path}")
            return 1
        text = env_path.read_text(encoding="utf-8")
        m = re.search(rf"(?m)^{ENV_KEY}=(.*)$", text)
        current = (m.group(1).strip() if m else "")
        if not current:
            log("[!] .env 里 BOSS_COOKIE 为空 —— 尚未配置")
            return 2
        miss_req, miss_rec = health_report(current)
        count = current.count(";") + 1
        log(f"[i] 已配置：{count} 条，{len(current)} 字符")
        if miss_req:
            log(f"[x] 缺少登录令牌：{'、'.join(miss_req)} —— 基本等于未登录")
            return 3
        log("[OK] 登录令牌齐全")
        if miss_rec:
            log(f"[!] 建议字段缺失（不致命）：{'、'.join(miss_rec)}")
        return 0

    # ---- 模式二：从文件读取 ----
    if args.from_file:
        raw = Path(args.from_file).read_text(encoding="utf-8").strip()
        raw = re.sub(r"^\s*Cookie:\s*", "", raw, flags=re.I)     # 去掉误抄的头部名
        raw = " ".join(raw.split())                               # 折叠换行/多空格
        miss_req, miss_rec = health_report(raw)
        log(f"[i] 读到 {raw.count(';') + 1} 条 / {len(raw)} 字符；"
            f"登录令牌{'齐全' if not miss_req else '缺失：' + '、'.join(miss_req)}")
        update_env_file(env_path, raw, dry_run=args.dry_run)
        return 0 if not miss_req else 3

    # ---- 模式三：起浏览器抓取（默认）----
    try:
        cookies = grab_from_browser(args.url)
    except Exception as exc:
        log(f"[x] 浏览器启动失败：{exc}")
        log("    提示：确认本机已装 Camoufox 内核；用项目 venv 的 python 运行本脚本")
        return 1

    cookie_str = cookies_to_header(cookies, keep_noise=args.keep_noise)
    if not cookie_str:
        log("[x] 没拿到任何 zhipin.com 的 Cookie —— 大概率没有登录成功")
        return 1

    miss_req, miss_rec = health_report(cookie_str)
    count = cookie_str.count(";") + 1
    log("")
    log(f"[i] 抓到 {len(cookies)} 条 Cookie，其中 zhipin 域 {count} 条 / {len(cookie_str)} 字符")
    if not miss_req:
        log("[OK] 登录令牌齐全（wt2 / wbg）")
        if miss_rec:
            log(f"[!] 建议字段暂缺（不影响使用）：{'、'.join(miss_rec)}")
    else:
        log(f"[x] 缺少登录令牌：{'、'.join(miss_req)}")
        log("    这通常说明登录并没有真正完成——请确认右上角已显示头像后再按回车。")
        log("    强制写入可加 --from-file，但不建议：没有令牌照样是游客身份。")

    update_env_file(env_path, cookie_str, dry_run=args.dry_run)

    if not args.dry_run:
        log("")
        log("下一步：")
        log("  1) 本机自测： .venv\\Scripts\\python.exe main.py --once --dry-run")
        log("  2) 生效到服务器：docker compose build → scripts\\deploy_push.ps1 -Force → bash /tmp/deploy_run.sh")
    return 0


if __name__ == "__main__":
    sys.exit(main())
