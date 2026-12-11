"""离线安装 camoufox 运行时（Docker 构建期专用，全程不联网）。

用法：
    python install_camoufox_offline.py <浏览器内核.zip> [指纹模型.zip]

安装位置与 camoufox 0.5.8 官方 `camoufox fetch` 完全一致：
  1. 浏览器内核  -> ~/.cache/camoufox/browsers/official/<版本>-<sha8>/ + version.json + config.json
  2. fpgen 指纹模型 -> site-packages/fpgen/data/（按 PIN 校验哈希，免运行时下载）

GeoIP 数据库为可选：项目默认不启用 geoip（Camoufox() 未传 geoip 参数），
如需启用，把 geoip-aio-all.mmdb.zip 作为第 3 个参数传入即可。
"""

import importlib.util
import json
import os
import sys
import zipfile
from pathlib import Path

# camoufox 0.5.8 固定的内核版本（browser-pin.json）及其 Linux 包的官方 sha256
VERSION = "156.0.1"
BUILD = "beta.36"
SHA256 = "72637885ee67c93466ad377831c647192f8f08fb5c6fd9279de1320b49dd2b53"
ASSET_ID = 614468056
ASSET_UPDATED_AT = "2026-10-06T04:27:10Z"
CREATED_AT = "2026-10-06T04:26:33Z"

from camoufox.fpgen_model import PIN, PINNED_MTIME, STAMP  # noqa: E402

CACHE_DIR = Path(os.path.expanduser("~/.cache/camoufox"))


def install_browser(browser_zip: Path) -> Path:
    """解压内核并补上 multiversion 需要的元数据文件。"""
    sha8 = SHA256[:8]
    folder = f"{VERSION}-{BUILD}-{sha8}"
    install_path = CACHE_DIR / "browsers" / "official" / folder

    print(f"[1/3] 解压浏览器内核 -> {install_path}")
    install_path.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(browser_zip) as zf:
        zf.extractall(install_path)

    # version.json：list_installed / Version.from_path 靠它识别已安装版本
    metadata = {
        "version": VERSION,
        "build": BUILD,
        "prerelease": True,
        "asset_id": ASSET_ID,
        "asset_size": browser_zip.stat().st_size,
        "asset_updated_at": ASSET_UPDATED_AT,
        "sha256": SHA256,
        "created_at": CREATED_AT,
        "interface": 1,
    }
    (install_path / "version.json").write_text(json.dumps(metadata), encoding="utf-8")

    # config.json：指定激活版本
    (CACHE_DIR / "config.json").write_text(
        json.dumps({"active_version": f"browsers/official/{folder}"}), encoding="utf-8"
    )
    # .0.5_FLAG：标记缓存目录为新版结构，防止启动时被误清理
    (CACHE_DIR / ".0.5_FLAG").touch()

    # Linux 可执行文件需要执行权限
    for path in install_path.rglob("*"):
        try:
            path.chmod(0o755)
        except OSError:
            pass
    install_path.chmod(0o755)
    print(f"      内核 sha8={sha8}, version.json/config.json 已写入")
    return install_path


def install_geoip(geoip_zip: Path) -> None:
    """解压 GeoIP AIO 数据库到 camoufox 默认源对应的路径。"""
    mmdb_dir = CACHE_DIR / "geoip" / "mmdb"
    mmdb_dir.mkdir(parents=True, exist_ok=True)
    # 默认源名为 "GeoIP AIO by daijro"，get_mmdb_path 用小写名 + "-combined.mmdb"
    target = mmdb_dir / "geoip aio by daijro-combined.mmdb"
    print(f"[2/3] 安装 GeoIP 数据库 -> {target}")
    with zipfile.ZipFile(geoip_zip) as zf:
        mmdb_names = [n for n in zf.namelist() if n.endswith(".mmdb")]
        if not mmdb_names:
            raise RuntimeError(f"{geoip_zip} 里没有 .mmdb 文件")
        target.write_bytes(zf.read(mmdb_names[0]))
    print(f"      {target.stat().st_size / 1e6:.1f} MB")


def install_fpgen_model(model_zip: Path) -> None:
    """把固定的指纹模型解压进 fpgen 包的 data 目录，并写防刷新标记。"""
    spec = importlib.util.find_spec("fpgen")
    if spec is None or spec.origin is None:
        raise RuntimeError("fpgen 包未安装（它是 camoufox 的必装依赖）")
    data_dir = Path(spec.origin).parent / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    print(f"[3/3] 安装 fpgen 指纹模型 -> {data_dir}")
    with zipfile.ZipFile(model_zip) as zf:
        for name in PIN["file_sha256"]:
            (data_dir / name).write_bytes(zf.read(name))
    # 把文件时间改到未来 + 写标记，fpgen 的 5 周自动刷新就不会触发联网
    for name in PIN["file_sha256"]:
        os.utime(data_dir / name, (PINNED_MTIME, PINNED_MTIME))
    stamp = data_dir / STAMP
    stamp.write_text(PIN["sha256"])
    os.utime(stamp, (PINNED_MTIME, PINNED_MTIME))
    print(f"      已写入 {STAMP} 标记")


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    browser_zip = Path(sys.argv[1])
    model_zip = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    geoip_zip = Path(sys.argv[3]) if len(sys.argv) > 3 else None
    if not browser_zip.is_file():
        raise FileNotFoundError(browser_zip)
    install_browser(browser_zip)
    if model_zip and model_zip.is_file():
        install_fpgen_model(model_zip)
    else:
        print("[3/3] 未提供指纹模型 zip，跳过（fpgen 首次导入时会联网下载）")
    if geoip_zip and geoip_zip.is_file():
        install_geoip(geoip_zip)
    else:
        print("未提供 GeoIP 数据库 zip，跳过（项目默认不启用 geoip，不影响运行）")
    print("\n全部安装完成，容器运行时无需联网下载 camoufox 资源。")


if __name__ == "__main__":
    main()
