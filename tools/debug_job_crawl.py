# -*- coding: utf-8 -*-
"""
=====================================================================
[文件] tools/debug_job_crawl.py
[职责] 一次性取证脚本（不参与生产链路）：真实打开 Boss 详情页，把
      「跳转后的 URL / 页面标题 / 各候选选择器命中数 / DOM 实测文本 /
       短等 vs 长等 的差异」全部落到 debug_job.txt。
[用途] 只回答一个问题：职责/要求抽不出来，到底是
       (A) 被反爬拦截抓到空壳，还是 (B) 抓到了内容但没传给模型。
[注意] 只读，不写库、不推送、不调模型。
=====================================================================
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from news_ai_job.core.config import load_config  # noqa: E402
from news_ai_job.stages.crawl.boss import (  # noqa: E402
    BENEFITS_JS,
    BOSS_BASE,
    CARD_SELECTORS,
    CARD_WAIT_MS,
    DETAIL_JS,
    DETAIL_TIMEOUT_MS,
)

OUT = ROOT / "debug_job.txt"
LINES: list[str] = []


def log(msg: str = "") -> None:
    print(msg)
    LINES.append(msg)


def selector_report(page) -> dict:
    """逐个候选选择器报命中数与文本长度——命中了但没文本才算「空壳」。"""
    report = {}
    for sel in [
        ".job-sec-text",
        ".job-detail-section",
        "[class*='job-sec']",
        "[class*='job-detail']",
        ".detail-content",
        ".job-sec",
        ".job-detail",
        ".job-banner",
    ]:
        try:
            loc = page.locator(sel)
            n = loc.count()
            lengths = []
            for i in range(min(n, 4)):
                try:
                    lengths.append(len((loc.nth(i).inner_text(timeout=800) or "").strip()))
                except Exception:
                    lengths.append(-1)
            report[sel] = {"count": n, "text_lens": lengths}
        except Exception as exc:
            report[sel] = {"error": str(exc)[:80]}
    return report


def probe_detail(browser, url: str, index: int) -> None:
    page = browser.new_page()
    try:
        log(f"\n{'=' * 70}")
        log(f"[#{index}] 目标 URL: {url}")
        t0 = time.time()
        page.goto(url, timeout=DETAIL_TIMEOUT_MS, wait_until="domcontentloaded")
        log(f"  goto 完成，耗时 {time.time() - t0:.1f}s")
        log(f"  跳转后 URL : {page.url}")
        if page.url != url:
            log("  [!!] 发生了跳转（登录页/安全验证页会改 URL）")
        try:
            log(f"  页面标题   : {page.title()}")
        except Exception:
            pass

        # --- 阶段 A：当前生产代码的等待策略（等 1.2 秒就取）---
        page.wait_for_timeout(1200)
        text_a = str(page.evaluate(DETAIL_JS) or "")
        log(f"\n  [A 现状] 等 1.2s 后 DETAIL_JS 取到 {len(text_a)} 字")
        log(f"  [A 现状] 各选择器命中: {json.dumps(selector_report(page), ensure_ascii=False)}")

        # --- 阶段 B：显式等 .job-sec-text 出现（最多 10s）---
        ok_b = True
        try:
            page.wait_for_selector(".job-sec-text", timeout=10000)
        except Exception as exc:
            ok_b = False
            log(f"  [B 长等] wait_for_selector('.job-sec-text') 超时: {type(exc).__name__}")
        if ok_b:
            page.wait_for_timeout(600)
        text_b = str(page.evaluate(DETAIL_JS) or "")
        log(f"  [B 长等] {'命中 .job-sec-text' if ok_b else '未出现 .job-sec-text'}，DETAIL_JS 取到 {len(text_b)} 字")

        # --- 阶段 C：再等 3 秒，看懒加载是否还会补内容 ---
        page.wait_for_timeout(3000)
        text_c = str(page.evaluate(DETAIL_JS) or "")
        log(f"  [C 再等 3s] DETAIL_JS 取到 {len(text_c)} 字")

        benefits = page.evaluate(BENEFITS_JS) or []
        log(f"  福利标签数 : {len(benefits)} -> {benefits[:8]}")

        # --- 正文采样 ---
        best = max((text_a, text_b, text_c), key=len)
        log(f"\n  [正文采样 {len(best)} 字，取 A/B/C 最长]")
        log("  " + (best[:900].replace("\n", " / ") if best else "（空）"))

        # --- body 全文采样，用于识别验证码/风控页 ---
        try:
            body = page.inner_text("body")[:700].replace("\n", " / ")
            log(f"\n  [body 前 700 字] {body}")
        except Exception:
            pass

        # --- 结论 ---
        log("\n  [判定] ", )
        if len(best) >= 60:
            log("  => 抓到了内容（不是空壳）。抽取失败属 LLM/Prompt 侧问题" if len(text_a) >= 60
                 else f"  => 现有 1.2s 等待拿不到内容（A={len(text_a)} 字），延长等待后才拿到 {len(best)} 字 => 等待时间不足")
        else:
            log("  => 三类选择器全部取不到正文，需看 body 文本判断是风控页还是改版")
    except Exception as exc:
        log(f"  [异常] {type(exc).__name__}: {exc}")
    finally:
        try:
            page.close()
        except Exception:
            pass


def main() -> int:
    cfg = load_config()
    src = cfg.get("job_source") or {}
    keyword = str(src.get("keyword") or "AI")
    city = str(src.get("city_code") or "101010100")
    url = f"{BOSS_BASE}?query={keyword}&city={city}"

    from camoufox import DefaultAddons
    from camoufox.sync_api import Camoufox

    log(f"[取证开始] {time.strftime('%Y-%m-%d %H:%M:%S')}")
    log(f"列表页: {url}")

    with Camoufox(humanize=True, headless=False, exclude_addons=[DefaultAddons.UBO]) as browser:
        page = browser.new_page()
        page.goto(url, timeout=60000, wait_until="domcontentloaded")
        page.wait_for_selector(",".join(CARD_SELECTORS), state="attached", timeout=CARD_WAIT_MS)
        log(f"列表页命中 {page.locator(','.join(CARD_SELECTORS)).count()} 张岗位卡")

        links: list[str] = []
        titles: list[str] = []
        nodes = page.locator(",".join(CARD_SELECTORS)).all()
        for node in nodes:
            if len(links) >= 3:
                break
            try:
                href = node.locator("a").first.get_attribute("href", timeout=800) or ""
                if href and not href.startswith("http"):
                    href = "https://www.zhipin.com" + href
                title = ""
                for sel in (".job-name", "span.job-name", ".job-title"):
                    try:
                        if node.locator(sel).count():
                            title = node.locator(sel).first.inner_text(timeout=800).strip()
                            break
                    except Exception:
                        continue
                if href:
                    links.append(href)
                    titles.append(title)
            except Exception:
                continue
        page.close()

        for i, (link, title) in enumerate(zip(links, titles), 1):
            log(f"\n[卡片 {i}] {title}")
            probe_detail(browser, link, i)

    OUT.write_text("\n".join(LINES), encoding="utf-8")
    print(f"\n已写入 {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
