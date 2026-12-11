# -*- coding: utf-8 -*-
"""
=====================================================================
[文件] tools/login_qr_capture.py
[职责] 在服务器容器内（xvfb 虚拟屏 + 有头 Camoufox）打开 Boss 直聘登录页，
      把二维码截图落到挂载目录供人工扫码；扫码成功后导出**完整**登录态：
        1) 每条 Cookie 的属性（Domain/Path/Expires/HttpOnly/Secure/SameSite）
        2) 登录过程中响应头里的 Set-Cookie 原始条目（有几个、叫什么）
        3) 可直接写入 .env 的 Cookie 请求头字符串
        4) 本次浏览器的出口 IP（用于确认「签发环境 == 抓取环境」）

[为什么要这样拿]
      zhipin 的登录令牌（wt2 等）是 HttpOnly 的：document.cookie 读不到，
      只有浏览器自己的 Cookie 存储里有。Playwright/Camoufox 的
      context.cookies() 读的正是这个存储，因此能拿到 HttpOnly 值，
      且不受页面反调试影响。

[为什么必须在服务器上扫码]
      Cookie 与签发时的出口 IP、User-Agent 指纹绑定。在本地扫码、拿去
      服务器用，等于「A 地开票、B 地使用」，风控会直接判为异常。

[用法]
      docker exec news_ai_job xvfb-run -a -s '-screen 0 1280x1024x24' \
          python /tmp/login_qr_capture.py

      产物（宿主机可见，/app/logs 为挂载点）：
        logs/login_qr.png            二维码截图（定时刷新）
        logs/login_status.json       运行状态机（waiting_qr / ok / timeout）
        logs/boss_cookie_line.txt    单行 Cookie 串（600 权限）
        logs/boss_cookie_attrs.json  属性清单（值脱敏，仅供核对）
        logs/login_setcookie.txt     登录响应头里的 Set-Cookie 原文
=====================================================================
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

LOGIN_URL = "https://www.zhipin.com/web/user/?ka=header-login"
IP_PROBE_URL = "https://myip.ipip.net"

LOG_DIR = Path(os.environ.get("LOG_DIR", "/app/logs"))
QR_PATH = LOG_DIR / "login_qr.png"
STATUS_PATH = LOG_DIR / "login_status.json"
COOKIE_LINE_PATH = LOG_DIR / "boss_cookie_line.txt"
COOKIE_ATTRS_PATH = LOG_DIR / "boss_cookie_attrs.json"
SETCOOKIE_PATH = LOG_DIR / "login_setcookie.txt"

# 令牌出现即认为登录成功；wbg 是配套字段
AUTH_FIELDS = ("wt2", "wbg")
NOISE_PREFIXES = ("Hm_lvt_", "Hm_lpvt_", "HMACCOUNT", "_clck", "_clsk", "_ga", "_gid")

TOTAL_WAIT_S = 600      # 最长等 10 分钟
REFRESH_EVERY_S = 85    # 二维码约 2 分钟过期，提前刷新


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def write_status(state: str, **extra) -> None:
    payload = {
        "state": state,
        "ts": datetime.now(timezone.utc).isoformat(),
        **extra,
    }
    STATUS_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def is_noise(name: str) -> bool:
    return any(name.startswith(p) for p in NOISE_PREFIXES)


def qr_present(page) -> bool:
    """
    # [表面] 判断二维码是否真的渲染出来了
    # [本质] 光有 .qr-code-box 容器不算数（切过去但图没出来时容器也在），
    #        必须确认 .qr-img-box 里有真实位图（naturalWidth>0），
    #        否则截出来的是一块空白面板。
    """
    try:
        return bool(
            page.evaluate(
                """() => {
                    const box = document.querySelector('.qr-img-box');
                    if (!box) return false;
                    const r = box.getBoundingClientRect();
                    if (r.width < 80 || r.height < 80) return false;
                    const img = box.querySelector('img, canvas');
                    if (!img) return false;
                    if (img.tagName === 'IMG') {
                        return img.complete && (img.naturalWidth || 0) > 80;
                    }
                    return (img.width || 0) > 80;
                }"""
            )
        )
    except Exception:
        return False


def _click_switch(page) -> None:
    """
    # [表面] 用真实鼠标点在「APP扫码登录」图标上
    # [本质] 该切换是 div 上的事件（不是 a/button），Playwright 的
    #        element.click() 在这块面板上点不生效；按坐标发鼠标事件才行。
    """
    try:
        box = page.locator("div.btn-sign-switch.ewm-switch").first.bounding_box()
        if box:
            page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    except Exception:
        pass


def open_qr_tab(page) -> bool:
    """
    # [表面] 切到扫码视图，并确认二维码位图已就绪
    # [本质] 点一次可能落在动画中间态，重试两次；成功后把面板单独截一张，
    #        人扫的时候不用在整屏里找。
    """
    for attempt in (1, 2):
        _click_switch(page)
        page.wait_for_timeout(4500)
        if qr_present(page):
            log(f"已切到扫码视图（第 {attempt} 次点击成功）")
            return True
    log("[!] 未确认二维码位图已渲染，可能改版；截图仍会生成，请人工核对")
    return False


def shot_qr(page) -> None:
    """整屏 + 二维码面板各存一张：整屏看上下文，面板图便于扫描。"""
    page.screenshot(path=str(QR_PATH), full_page=False)
    try:
        page.locator(".qr-code-box").screenshot(path=str(QR_PATH.with_name("login_qr_crop.png")))
    except Exception:
        pass


def probe_egress_ip(page) -> str:
    """用同一个浏览器实例探出口 IP：与后续请求同源，最能说明问题。"""
    try:
        page.goto(IP_PROBE_URL, wait_until="domcontentloaded", timeout=30000)
        text = (page.inner_text("body") or "").strip()
        return text.splitlines()[0][:120] if text else ""
    except Exception as exc:  # noqa: BLE001
        return f"(探测失败: {exc})"


def dump_cookie_table(cookies: list[dict]) -> list[dict]:
    """打印/返回属性清单，值只留前 6 位，避免日志泄露。"""
    rows = []
    for c in sorted(cookies, key=lambda x: (x.get("domain", ""), x.get("name", ""))):
        exp = c.get("expires", -1)
        rows.append(
            {
                "name": c.get("name"),
                "domain": c.get("domain"),
                "path": c.get("path"),
                "httpOnly": bool(c.get("httpOnly")),
                "secure": bool(c.get("secure")),
                "sameSite": c.get("sameSite"),
                "expires": (
                    datetime.fromtimestamp(exp, tz=timezone.utc).isoformat()
                    if exp and exp > 0 else "session"
                ),
                "value_head": (str(c.get("value") or "")[:6] + "…") if c.get("value") else "",
                "value_len": len(str(c.get("value") or "")),
            }
        )
    return rows


def main() -> int:
    from camoufox import DefaultAddons
    from camoufox.sync_api import Camoufox

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    write_status("starting")

    setcookie_hits: list[str] = []

    with Camoufox(
        headless=False,                      # 必须可见：二维码要截图给人扫
        humanize=True,
        exclude_addons=[DefaultAddons.UBO],
        block_images=False,
    ) as browser:
        page = browser.new_page()

        def on_response(resp):
            try:
                if "zhipin.com" not in resp.url:
                    return
                raw = resp.headers.get("set-cookie")
                if raw:
                    setcookie_hits.append(f"{resp.url}\n    {raw}")
            except Exception:
                pass

        page.on("response", on_response)

        ip = probe_egress_ip(page)
        log(f"出口 IP：{ip}")
        ua = page.evaluate("() => navigator.userAgent")
        tz = page.evaluate("() => Intl.DateTimeFormat().resolvedOptions().timeZone")
        log(f"UA：{ua[:80]} | TZ：{tz}")

        log(f"打开登录页：{LOGIN_URL}")
        page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(6000)          # 等页面渲染完成
        open_qr_tab(page)
        shot_qr(page)
        log(f"二维码已截图：{QR_PATH}")
        write_status("waiting_qr", egress_ip=ip, ua=ua, tz=tz, qr=str(QR_PATH))

        started = time.time()
        last_refresh = time.time()
        authed = False
        cookies: list[dict] = []
        while time.time() - started < TOTAL_WAIT_S:
            cookies = page.context.cookies()
            if any(c.get("name") in AUTH_FIELDS and c.get("value") for c in cookies):
                authed = True
                break
            if time.time() - last_refresh > REFRESH_EVERY_S:
                log("二维码临近过期，刷新页面并重新截图")
                try:
                    page.reload(wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_timeout(5000)
                    open_qr_tab(page)
                    shot_qr(page)
                    write_status("waiting_qr", egress_ip=ip, qr=str(QR_PATH), refreshed_at=time.time())
                except Exception as exc:  # noqa: BLE001
                    log(f"刷新失败（忽略继续等）：{exc}")
                last_refresh = time.time()
            page.wait_for_timeout(1500)

        if not authed:
            write_status("timeout", egress_ip=ip, waited_s=int(time.time() - started))
            log("等待超时，未检测到登录令牌")
            return 2

        page.wait_for_timeout(4000)          # 登录后服务端还会补种几个字段
        cookies = page.context.cookies()
        log(f"登录成功，Cookie 总数 {len(cookies)}")

        attrs = dump_cookie_table(cookies)
        COOKIE_ATTRS_PATH.write_text(
            json.dumps(attrs, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        SETCOOKIE_PATH.write_text("\n\n".join(setcookie_hits) or "(未捕获到 Set-Cookie 头)",
                                  encoding="utf-8")

        zhipin = [c for c in cookies if "zhipin.com" in (c.get("domain") or "")]
        pairs, seen = [], set()
        for c in sorted(zhipin, key=lambda x: -len(x.get("domain") or "")):
            name, value = c.get("name") or "", c.get("value") or ""
            if not name or name in seen or is_noise(name):
                continue
            seen.add(name)
            pairs.append(f"{name}={value}")
        header = "; ".join(pairs)

        COOKIE_LINE_PATH.write_text(header, encoding="utf-8")
        try:
            os.chmod(COOKIE_LINE_PATH, 0o600)
        except OSError:
            pass

        http_only = [c["name"] for c in attrs if c["httpOnly"] and "zhipin" in (c["domain"] or "")]
        write_status(
            "ok",
            egress_ip=ip,
            ua=ua,
            tz=tz,
            cookie_total=len(cookies),
            cookie_zhipin=len(pairs),
            header_len=len(header),
            http_only_fields=http_only,
            setcookie_lines=len(setcookie_hits),
        )
        log(f"zhipin 域可用字段 {len(pairs)} 条 / {len(header)} 字符")
        log(f"其中 HttpOnly 字段：{'、'.join(http_only) or '(无)'}")
        log(f"Cookie 串已写入 {COOKIE_LINE_PATH}（600）")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
