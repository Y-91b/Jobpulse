# -*- coding: utf-8 -*-
"""
=====================================================================
[文件] import_edge_cookies.py
[职责] 直接读取 Edge 浏览器的本地 Cookie 数据库（SQLite），在内存中
      解密出明文 Cookie，把 zhipin.com 那部分拼成请求头字符串写进
      .env 的 BOSS_COOKIE=。

[和 extract_cookie.py 的分工]
      extract_cookie.py：临时起一个 Camoufox 窗口，让你扫码登录一个
                        全新的浏览器会话 —— 拿到的是「另一个会话」的
                        凭据，和你日常在用的 Edge 无关。
      import_edge_cookies.py（本文件）：把你 Edge 里**已经登录好的**
                        那份登录态直接搬过来 —— 不用扫码、不用重登，
                        风控看到的就是你日常那个会话。

[原理（为什么不是简单复制文件）]
      Edge 的 Cookies 数据库里，值字段 encrypted_value 是密文：
        1) 主密钥存在 User Data\\Local State 的 os_crypt.encrypted_key，
           它是「DPAPI 加密过的一段 base64」，只有当前 Windows 用户
           能解开（CryptUnprotectData）；
        2) 每条 Cookie 的值用主密钥做 AES-256-GCM 加密，前缀标识版本：
           v10 / v11 = 普通 GCM；v20 = App-Bound 加密（需要提权服务）。
      所以必须：DPAPI 解主密钥 → GCM 解每条值。直接 sqlite3 打开只能
      看到一堆二进制密文。

[用法]
      cd D:\\!pythonproject\\feishu_bot\\JobPulse
      .venv\\Scripts\\python.exe import_edge_cookies.py            # 导入并写 .env
      .venv\\Scripts\\python.exe import_edge_cookies.py --dry-run  # 只看不写
      .venv\\Scripts\\python.exe import_edge_cookies.py --list     # 各域名 Cookie 数量
      .venv\\Scripts\\python.exe import_edge_cookies.py --dump-all out.json
                                                              # 全量导出（所有域名）

[安全]
      · 全程不打印 Cookie 值，只打印条数/字段名/过期时间；
      · 数据库先复制到临时目录再读，不碰 Edge 正在用的文件；
      · 写 .env 前自动备份 .env.bak.YYYYmmdd_HHMMSS。
=====================================================================
"""
from __future__ import annotations

import argparse
import base64
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_ENV = PROJECT_ROOT / ".env"

# 复用 extract_cookie.py 里的 .env 写入与字段体检逻辑，避免两套规则走偏
sys.path.insert(0, str(PROJECT_ROOT))
from extract_cookie import (  # noqa: E402
    ENV_KEY,
    health_report,
    is_noise,
    update_env_file,
)

TARGET_DOMAIN = "zhipin.com"

# 等待解锁时轮询的数据库路径（main 里填充）
_PENDING_DBS: list[Path] = []

# [表面] Chromium 的时间基准
# [本质] 存的是「1601-01-01 UTC 起的微秒数」，不是 Unix 时间戳
CHROME_EPOCH_OFFSET = 11_644_473_600  # 秒


def log(msg: str = "") -> None:
    print(msg, flush=True)


# =====================================================================
# Windows DPAPI
# =====================================================================

class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def dpapi_unprotect(data: bytes) -> bytes:
    """
    # [表面] 调 CryptUnprotectData 解一段密文
    # [本质] DPAPI 的主密钥绑在「当前 Windows 用户的登录凭据」上，
    #        所以同机同用户才能解；换个用户/换台机器直接失败。
    #        ctypes 里必须自己管内存：返回值用 LocalFree 释放，否则泄漏。
    # [后果] 只有在本机、本用户下运行才拿得到 Edge 的主密钥
    """
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32

    buf_in = ctypes.create_string_buffer(data, len(data))
    blob_in = _DATA_BLOB(len(data), ctypes.cast(buf_in, ctypes.POINTER(ctypes.c_char)))
    blob_out = _DATA_BLOB()

    ok = crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    )
    if not ok:
        raise OSError(f"CryptUnprotectData 失败，GetLastError={kernel32.GetLastError()}")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


# =====================================================================
# Edge 数据库定位与快照
# =====================================================================

def edge_user_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Microsoft" / "Edge" / "User Data"


def find_profiles(user_data: Path) -> list[tuple[str, Path]]:
    """
    # [表面] 找出所有含 Cookies 数据库的配置目录
    # [本质] Chromium 的布局变过：新版在 <profile>\\Network\\Cookies，
    #        老版在 <profile>\\Cookies；两种都要认，否则新版机器读不到。
    """
    found: list[tuple[str, Path]] = []
    if not user_data.exists():
        return found
    for entry in sorted(user_data.iterdir()):
        if not entry.is_dir():
            continue
        if entry.name != "Default" and not entry.name.startswith("Profile "):
            continue
        for cand in (entry / "Network" / "Cookies", entry / "Cookies"):
            if cand.is_file():
                found.append((entry.name, cand))
                break
    return found


def db_readable(db_path: Path) -> bool:
    """
    # [表面] 探测该文件当前能否被本进程打开读取
    # [本质] Edge 运行时用「不共享」的方式持有 Cookies 文件句柄（防 Cookie
    #        窃取），此时连 open(rb) 都会 PermissionError —— ACL 是好的，
    #        卡在共享模式上，只有关掉浏览器或走 VSS 快照才能读。
    """
    try:
        with open(db_path, "rb") as f:
            f.read(16)
        return True
    except (PermissionError, OSError):
        return False


def msedge_running() -> bool:
    """
    # [表面] 判断现在还有没有 msedge.exe 进程
    # [本质] Edge 的「启动加速 / 后台继续运行」会常驻若干无窗口进程，
    #        它们同样持有 Cookie 库句柄；只看有没有窗口是判断不出来的。
    """
    out = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq msedge.exe", "/FO", "CSV", "/NH"],
        capture_output=True, text=True, errors="ignore",
    )
    return "msedge.exe" in (out.stdout or "").lower()


def close_edge(wait_seconds: int = 30) -> bool:
    """
    # [表面] 关掉 Edge 并等数据库解锁
    # [本质] 两段式：
    #        ① taskkill 不带 /F = WM_CLOSE，让 Edge 正常退出、把 Cookie
    #           和登录态刷到磁盘（这一步不能省，否则可能丢最新 Cookie）；
    #        ② 仍有残留后台进程时再 /F 强清 —— 此时窗口早已正常关闭，
    #           强杀只是清掉无窗口的常驻进程，不影响数据。
    #        只做①不做②会踩坑：后台进程会立刻重新锁住文件。
    # [后果] 返回是否在超时前解锁成功
    """
    subprocess.run(["taskkill", "/IM", "msedge.exe"], capture_output=True, check=False)
    deadline = time.time() + 8
    while time.time() < deadline and msedge_running():
        time.sleep(0.5)

    if msedge_running():
        log("[..] 仍有 Edge 后台进程驻留，强制清理 …")
        subprocess.run(
            ["taskkill", "/F", "/T", "/IM", "msedge.exe"], capture_output=True, check=False
        )

    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        if not msedge_running() and all(db_readable(p) for p in _PENDING_DBS):
            return True
        time.sleep(0.4)
    return False


def snapshot_db(db_path: Path) -> Path:
    """
    # [表面] 把 Cookies 数据库（含 -journal）复制到临时目录再打开
    # [本质] Edge 运行时持有该文件的句柄并可能随时写入；直接开可能读到
    #        半页数据或撞上锁。复制一份快照是最省事的隔离手段，
    #        SQLite 回滚日志一起带上才能看到未 checkpoint 的最新提交。
    """
    tmp_dir = Path(tempfile.mkdtemp(prefix="edge_cookies_"))
    dst = tmp_dir / "Cookies"
    try:
        shutil.copy2(db_path, dst)
    except PermissionError:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise SystemExit(
            f"[x] 读不到 {db_path.name}：文件正被 Edge 独占。\n"
            "    处理：完全退出 Edge（含托盘/后台），或加参数 --close-edge 让脚本代劳。"
        )
    for suffix in ("-journal", "-wal", "-shm"):
        side = db_path.with_name(db_path.name + suffix)
        if side.is_file():
            try:
                shutil.copy2(side, tmp_dir / f"Cookies{suffix}")
            except OSError:
                pass
    return dst


def load_master_key(user_data: Path) -> bytes:
    """
    # [表面] 从 Local State 取 os_crypt.encrypted_key，解出 32 字节 AES 主密钥
    # [本质] 该值 = base64( "DPAPI" + DPAPI密文 )。前缀 5 字节只是标识，
    #        必须先剥掉再交给 CryptUnprotectData，否则解密直接失败。
    """
    state_path = user_data / "Local State"
    if not state_path.is_file():
        raise SystemExit(f"[x] 找不到 Local State：{state_path}")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    enc_b64 = (state.get("os_crypt") or {}).get("encrypted_key", "")
    if not enc_b64:
        raise SystemExit("[x] Local State 里没有 os_crypt.encrypted_key —— 该 Edge 未启用本地加密存储")
    raw = base64.b64decode(enc_b64)
    if raw[:5] == b"DPAPI":
        raw = raw[5:]
    key = dpapi_unprotect(raw)
    if len(key) != 32:
        raise SystemExit(f"[x] 主密钥长度异常：{len(key)} 字节（应为 32）")
    return key


def app_bound_key_available(user_data: Path) -> bool:
    state_path = user_data / "Local State"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return bool((state.get("os_crypt") or {}).get("app_bound_encrypted_key"))


# =====================================================================
# 解密单条 Cookie
# =====================================================================

def decrypt_value(enc: bytes, key: bytes) -> tuple[str, str]:
    """
    # [表面] 密文 -> 明文值
    # [本质] 新版格式：b"v10" / b"v11" + 12 字节 nonce + 密文 + 16 字节 GCM tag。
    #        v20 是 App-Bound 加密，用的是另一把被提权服务保护的主密钥，
    #        本进程拿不到，只能明确报「不支持」而不是静默返回空串。
    # [后果] 返回 (明文, 版本标签)；不支持的版本抛 LookupError 由上层统计
    """
    if not enc:
        return "", "empty"
    prefix = enc[:3]
    if prefix in (b"v10", b"v11"):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        nonce, payload = enc[3:15], enc[15:]
        if len(payload) <= 16:
            return "", "bad"
        plain = AESGCM(key).decrypt(nonce, payload, None)
        return plain.decode("utf-8", "replace"), prefix.decode()
    if prefix == b"v20":
        raise LookupError("v20")
    # 极老的明文存储（Chromium 早期版本），原样返回
    try:
        return enc.decode("utf-8"), "plain"
    except UnicodeDecodeError:
        return "", "unknown"


def chrome_time_to_dt(value: int | None) -> datetime | None:
    if not value:
        return None
    seconds = value / 1_000_000 - CHROME_EPOCH_OFFSET
    try:
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    except (OSError, OverflowError, ValueError):
        return None


# =====================================================================
# 主流程
# =====================================================================

def read_cookies(db_path: Path, key: bytes) -> tuple[list[dict], dict]:
    """
    # [表面] 读出全部 Cookie 并解密
    # [本质] 只挑需要的列，避免把 600KB 的库整体搬进内存；
    #        encrypted_value 为空说明该条本来就是明文（value 列有值）。
    # [后果] 返回 (cookie 列表, 版本统计)；v20 的条目被跳过并计数
    """
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT host_key, name, value, encrypted_value, path, "
            "       expires_utc, is_secure, is_httponly, samesite "
            "FROM cookies"
        ).fetchall()
    finally:
        conn.close()

    cookies: list[dict] = []
    stats: dict[str, int] = {}
    for host, name, plain, enc, path, expires, secure, http_only, samesite in rows:
        value = plain or ""
        version = "plain-col"
        if not value and enc:
            try:
                value, version = decrypt_value(bytes(enc), key)
            except LookupError:
                stats["v20_skipped"] = stats.get("v20_skipped", 0) + 1
                continue
            except Exception:  # 单条解密失败不该拖垮整批
                stats["decrypt_failed"] = stats.get("decrypt_failed", 0) + 1
                continue
        stats[version] = stats.get(version, 0) + 1
        cookies.append(
            {
                "host": host,
                "name": name,
                "value": value,
                "path": path or "/",
                "expires": chrome_time_to_dt(expires),
                "secure": bool(secure),
                "httpOnly": bool(http_only),
                "sameSite": samesite,
            }
        )
    return cookies, stats


def edge_executable() -> Path:
    """
    # [表面] 找到 msedge.exe
    # [本质] 64 位系统上 Edge 默认装在 Program Files (x86)；从注册表拿
    #        安装路径更稳，但这里多找几个常见位置就够了，省掉 winreg 依赖。
    """
    candidates = [
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
        / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    ]
    for c in candidates:
        if c.is_file():
            return c
    raise SystemExit("[x] 找不到 msedge.exe，请确认 Edge 已安装")


def copy_profile_subset(user_data: Path, profiles: list[tuple[str, Path]], dest: Path) -> None:
    """
    # [表面] 把「Local State + 各配置的 Cookies」复制成一个临时用户数据目录
    # [本质] Local State 里存着解 v20 Cookie 所需的主密钥材料，必须一起带；
    #        Cookies 要放回 <profile>\\Network\\Cookies 的原位结构，否则
    #        浏览器到那个路径找不到库，会当新用户新建空库。
    """
    shutil.copy2(user_data / "Local State", dest / "Local State")
    for name, db in profiles:
        net = dest / name / "Network"
        net.mkdir(parents=True, exist_ok=True)
        shutil.copy2(db, net / "Cookies")
        for extra in ("Preferences", "Secure Preferences"):
            src = user_data / name / extra
            if src.is_file():
                try:
                    shutil.copy2(src, dest / name / extra)
                except OSError:
                    pass


def export_via_cdp(user_data: Path, profiles: list[tuple[str, Path]],
                   timeout: float = 40.0) -> list[dict]:
    """
    # [表面] 让 Edge 自己加载这份 Cookie 库，再经调试协议（CDP）把明文交出来
    # [本质] v20 密文只有 Edge 主体能解（密钥被系统级服务保护，且校验调用方
    #        身份），外部进程无解。但换个角度：让 Edge 自己读——它解出来就是
    #        明文。CDP 的 Storage.getCookies 正好在浏览器层面返回全部 Cookie，
    #        不经过页面 JS，因此不受 zhipin 反调试影响。
    #        用临时目录承载复制出来的配置，是为了满足 Chromium 136+ 的限制：
    #        带 --remote-debugging-port 时不允许使用默认用户数据目录。
    # [后果] 全过程离线本地，数据不出机器；临时目录用完即删
    """
    import urllib.request

    import websocket  # websocket-client

    exe = edge_executable()
    tmp_dir = Path(tempfile.mkdtemp(prefix="edge_cdp_"))
    copy_profile_subset(user_data, profiles, tmp_dir)

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    log(f"[..] 启动临时 Edge 实例（端口 {port}，配置副本在临时目录）…")
    proc = subprocess.Popen(
        [
            str(exe),
            f"--user-data-dir={tmp_dir}",
            f"--remote-debugging-port={port}",
            "--headless=new",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-sync",
            "--disable-gpu",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )

    try:
        deadline = time.time() + timeout
        ws_url = ""
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2) as r:
                    info = json.loads(r.read().decode("utf-8"))
                ws_url = info.get("webSocketDebuggerUrl", "")
                if ws_url:
                    break
            except Exception:
                time.sleep(0.4)
        if not ws_url:
            raise SystemExit("[x] 临时 Edge 未能在超时内开启调试端口")

        ws = websocket.create_connection(ws_url, timeout=timeout)
        try:
            ws.send(json.dumps({"id": 1, "method": "Storage.getCookies", "params": {}}))
            payload = None
            while True:
                msg = json.loads(ws.recv())
                if msg.get("id") == 1:
                    payload = msg
                    break
        finally:
            ws.close()
    finally:
        # [表面] 收尾：先杀进程树，再删临时目录
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False
        )
        shutil.rmtree(tmp_dir, ignore_errors=True)

    if payload is None or "result" not in payload:
        raise SystemExit(f"[x] CDP 取 Cookie 失败：{str(payload)[:200]}")

    out: list[dict] = []
    for c in payload["result"].get("cookies", []):
        exp = c.get("expires", -1)
        out.append(
            {
                "host": c.get("domain", ""),
                "name": c.get("name", ""),
                "value": c.get("value", ""),
                "path": c.get("path", "/"),
                "expires": (
                    datetime.fromtimestamp(exp, tz=timezone.utc) if exp and exp > 0 else None
                ),
                "secure": bool(c.get("secure")),
                "httpOnly": bool(c.get("httpOnly")),
                "sameSite": c.get("sameSite"),
            }
        )
    log(f"[OK] Edge 自行解密后交出 {len(out)} 条 Cookie")
    return out


def select_target(cookies: list[dict], domain: str = TARGET_DOMAIN,
                  keep_noise: bool = False) -> list[dict]:
    """
    # [表面] 挑出属于 zhipin.com 且未过期的 Cookie，同名去重
    # [本质] 去重优先级：host 越具体越优先（www.zhipin.com 覆盖 .zhipin.com），
    #        因为同一个名字可能在不同 host 上各有一份，值不一定相同。
    #        已过期的条目留着会让服务端判定登录态失效，必须剔除。
    """
    now = datetime.now(timezone.utc)
    picked: list[dict] = []
    seen: set[str] = set()
    for c in sorted(cookies, key=lambda x: -len(x["host"])):
        if domain not in c["host"]:
            continue
        if c["expires"] and c["expires"] <= now:
            continue
        if not keep_noise and is_noise(c["name"]):
            continue
        if c["name"] in seen:
            continue
        seen.add(c["name"])
        picked.append(c)
    return picked


def to_header(cookies: list[dict]) -> str:
    return "; ".join(f"{c['name']}={c['value']}" for c in cookies)


def print_summary(all_cookies: list[dict], picked: list[dict], stats: dict) -> None:
    by_domain: dict[str, int] = {}
    for c in all_cookies:
        by_domain[c["host"]] = by_domain.get(c["host"], 0) + 1
    log(f"[i] 数据库共 {len(all_cookies)} 条可解密 Cookie，覆盖 {len(by_domain)} 个 host")
    if stats:
        detail = "、".join(f"{k}={v}" for k, v in sorted(stats.items()))
        log(f"[i] 解密版本统计：{detail}")
    if stats.get("v20_skipped"):
        log(f"[!] 有 {stats['v20_skipped']} 条是 v20（App-Bound 加密），本脚本解不开，已跳过")
    log(f"[i] 其中 zhipin.com 有效条目 {len(picked)} 条")

    names = {c["name"] for c in picked}
    important = [c for c in picked if c["name"] in ("wt2", "wbg", "zp_at", "__zp_stoken__")]
    for c in important:
        exp = c["expires"].astimezone().strftime("%Y-%m-%d %H:%M") if c["expires"] else "会话级"
        log(f"    · {c['name']:<16} host={c['host']:<18} 过期={exp}")
    if not names:
        return


def dump_all(all_cookies: list[dict], out_path: Path) -> None:
    grouped: dict[str, list[dict]] = {}
    for c in all_cookies:
        grouped.setdefault(c["host"], []).append(
            {
                "name": c["name"],
                "value": c["value"],
                "path": c["path"],
                "expires": c["expires"].isoformat() if c["expires"] else None,
                "secure": c["secure"],
                "httpOnly": c["httpOnly"],
            }
        )
    out_path.write_text(json.dumps(grouped, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"[OK] 全量导出 {len(all_cookies)} 条 -> {out_path}")


def main() -> int:
    ap = argparse.ArgumentParser(description="从 Edge 本地 Cookie 库导入 Boss 直聘登录态")
    ap.add_argument("--env", default=str(DEFAULT_ENV), help="目标 .env 路径")
    ap.add_argument("--profile", default="", help="指定配置目录名（Default / Profile 1）")
    ap.add_argument("--user-data", default="", help="自定义 Edge User Data 路径")
    ap.add_argument("--list", action="store_true", help="只列出各域名 Cookie 数量")
    ap.add_argument("--dump-all", default="", help="把全部域名的 Cookie 导出为 JSON")
    ap.add_argument("--dry-run", action="store_true", help="只打印摘要，不写 .env")
    ap.add_argument("--keep-noise", action="store_true", help="保留统计类 Cookie")
    ap.add_argument("--close-edge", action="store_true", help="强制先优雅关闭 Edge 再读（默认仅在文件被占用时才关）")
    ap.add_argument("--no-reopen", action="store_true", help="读完不自动重新打开 Edge")
    args = ap.parse_args()

    if not sys.platform.startswith("win"):
        log("[x] 本脚本依赖 Windows DPAPI，只能在 Windows 上运行")
        return 1

    user_data = Path(args.user_data) if args.user_data else edge_user_data_dir()
    if not user_data.is_dir():
        log(f"[x] 找不到 Edge 用户数据目录：{user_data}")
        return 1

    profiles = find_profiles(user_data)
    if not profiles:
        log(f"[x] 在 {user_data} 下没找到任何 Cookies 数据库")
        return 1
    if args.profile:
        profiles = [(n, p) for n, p in profiles if n == args.profile]
        if not profiles:
            log(f"[x] 没有名为 {args.profile} 的配置目录")
            return 1

    log(f"[..] Edge 用户数据：{user_data}")
    log(f"[..] 待扫描配置：{'、'.join(n for n, _ in profiles)}")

    # [表面] 数据库被占用就先关浏览器 —— 不关的话连一个字节都读不到
    global _PENDING_DBS
    _PENDING_DBS = [p for _, p in profiles]
    closed = False
    if args.close_edge or not all(db_readable(p) for p in _PENDING_DBS):
        log("[!] Edge 正独占 Cookie 数据库（防窃取机制），尝试优雅关闭 Edge …")
        if not close_edge(30):
            log("[x] 30 秒内没能解锁。请手动「完全退出 Edge」（托盘也要退）后重跑本脚本。")
            return 1
        closed = True
        log("[OK] Edge 已退出，数据库可读")

    try:
        return _run(args, user_data, profiles)
    finally:
        if closed and not args.no_reopen:
            log("[..] 重新打开 Edge …")
            subprocess.run(["cmd", "/c", "start", "", "msedge"], check=False)


def _run(args: argparse.Namespace, user_data: Path, profiles: list[tuple[str, Path]]) -> int:
    key = load_master_key(user_data)
    log("[OK] 已用 DPAPI 解出主密钥（32 字节）")

    all_cookies: list[dict] = []
    stats_total: dict[str, int] = {}
    for name, db_path in profiles:
        snap = snapshot_db(db_path)
        try:
            cookies, stats = read_cookies(snap, key)
        finally:
            shutil.rmtree(snap.parent, ignore_errors=True)
        log(f"[OK] {name}：读到 {len(cookies)} 条")
        for k, v in stats.items():
            stats_total[k] = stats_total.get(k, 0) + v
        all_cookies.extend(cookies)

    if not all_cookies and stats_total.get("v20_skipped"):
        log("[!] 库内 Cookie 全部是 v20（App-Bound 加密），离线解不开。")
        log("[..] 改用「Edge 自己解密 + 调试协议导出」方案 …")
        try:
            all_cookies = export_via_cdp(user_data, profiles)
            stats_total["via"] = 1
        except SystemExit as exc:
            log(str(exc))
            all_cookies = []

    if not all_cookies:
        log("[x] 没有读到任何 Cookie")
        log("    结论：本机 Edge 的 Cookie 全部由 App-Bound 密钥保护，且密钥与")
        log("          「默认配置目录路径」绑定 —— 复制/映射目录都会失效，外部进程无解。")
        log("    可行替代：extract_cookie.py 起浏览器扫码一次，之后登录态可长期复用。")
        return 1

    picked = select_target(all_cookies, keep_noise=args.keep_noise)
    print_summary(all_cookies, picked, stats_total)

    if args.dump_all:
        dump_all(all_cookies, Path(args.dump_all))

    if args.list:
        by_domain: dict[str, int] = {}
        for c in all_cookies:
            by_domain[c["host"]] = by_domain.get(c["host"], 0) + 1
        log("\n各 host Cookie 数量（前 30）：")
        for host, cnt in sorted(by_domain.items(), key=lambda x: -x[1])[:30]:
            log(f"    {cnt:>4}  {host}")
        return 0

    cookie_str = to_header(picked)
    if not cookie_str:
        log("[x] 没找到 zhipin.com 的有效 Cookie —— 请确认 Edge 里当前处于登录状态")
        return 1

    miss_req, miss_rec = health_report(cookie_str)
    log("")
    log(f"[i] 待写入 {len(picked)} 条 / {len(cookie_str)} 字符")
    if miss_req:
        log(f"[x] 缺少登录令牌：{'、'.join(miss_req)} —— 基本等于未登录")
    else:
        log("[OK] 登录令牌齐全（wt2 / wbg）")
    if miss_rec:
        log(f"[!] 建议字段缺失（不致命）：{'、'.join(miss_rec)}")

    update_env_file(Path(args.env), cookie_str, dry_run=args.dry_run)

    if not args.dry_run:
        log("")
        log("下一步：")
        log("  1) 本机自测： .venv\\Scripts\\python.exe main.py --once --dry-run")
        log("  2) 发版：docker compose build → scripts\\deploy_push.ps1 -Force → bash /tmp/deploy_run.sh")
    return 0 if not miss_req else 3


if __name__ == "__main__":
    sys.exit(main())
