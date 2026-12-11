# -*- coding: utf-8 -*-
"""
=====================================================================
[文件] news_ai_job/crawler.py
[职责] 用 Camoufox（反指纹 Firefox）抓 Boss 直聘 AI/软件工程岗位：
      先取搜索页岗位卡片，再进详情页取完整 JD。
      模拟人类滑动与随机停顿，单卡失败跳过不炸整轮。

[硬约束] 本文件不含 RSS、不含 feedparser、不含 requests 抓页面的降级分支。
      浏览器起不来就抛 CrawlError 退出，由人工介入，绝不偷偷切低质量抓取。
=====================================================================
"""
from __future__ import annotations

import random
import time
from datetime import datetime
from pathlib import Path

from news_ai_job.contracts.models import JobCard
from news_ai_job.core.errors import CrawlError
from news_ai_job.core.logger import get_logger
from news_ai_job.core.text import collapse_spaces

logger = get_logger(__name__)

BOSS_BASE = "https://www.zhipin.com/web/geek/job"

# [表面] 几组候选选择器
# [本质] Boss 前端改版频繁，多组候选按序尝试比押注单组存活率高
# [后果] 改版后大概率仍能抽到数据，全失败也只是本轮岗位为空
CARD_SELECTORS = [".job-card-wrapper", ".job-card-box", "li.job-card"]
TITLE_SELECTORS = [".job-name", "span.job-name", ".job-title"]
SALARY_SELECTORS = [".job-salary", "span.salary"]
COMPANY_SELECTORS = [".company-name", ".boss-info > span", ".company-text"]
DESC_SELECTORS = [".job-card-desc", ".job-desc", ".tags"]

LIST_TIMEOUT_MS = 60000
DETAIL_TIMEOUT_MS = 30000

# [表面] 等岗位卡挂到 DOM 的最长时间
# [本质] 实测首屏常要 12 秒以上才挂卡，原来 15 秒正好踩线，快慢一次就差一个结果
# [后果] 慢网络不再被误判成「页面没岗位」
CARD_WAIT_MS = 45000

# [表面] 风控/验证页/登录墙特征词
# [本质] 被拦时页面是滑块、安全验证页或强制登录墙，等多久都不会出卡片，
#        必须和「改版」区分开——两者的处置完全不同（等冷却 vs 改选择器）。
#        「扫码登录/验证码登录」只在登录墙出现，正常页面顶部只有「登录/注册」
# [后果] 日志能一眼看出是「被封/要登录」还是「选择器过期」
RISK_KEYWORDS = (
    "安全验证", "滑动", "拖动", "异常访问", "访问异常", "人机验证", "请稍后再试",
    "扫码登录", "验证码登录",
)

# [表面] 详情页等正文节点的最长时间
# [本质] 详情页会先跳到 security.html「请稍候」再回跳真实页面，正文节点
#        是异步挂上去的；只等固定 1.2 秒有概率在「请稍候」页上取文本，
#        取到的是验证页的几十个字，等于没抓到
# [后果] 正文节点出现才抽取，慢一点也不会拿验证页当 JD
DETAIL_WAIT_MS = 10000

# [表面] 详情页取 JD 的容器选择器（Python 侧用于显式等待，JS 侧同名）
# [本质] Boss 详情页把岗位职责/任职要求都塞在 .job-sec-text 里，可能有多个块；
#        依次尝试容器选择器，取不到就退回整页文本（宁可多点噪声也别空手）
# [后果] 拿到的是带职责与要求的完整 JD，够 LLM 抽出三段式摘要
DETAIL_SELECTORS = [
    ".job-sec-text",
    ".job-detail-section",
    '[class*="job-sec"]',
    '[class*="job-detail"]',
    ".detail-content",
]

DETAIL_JS = r"""
() => {
  const sels = ['.job-sec-text', '.job-detail-section', '[class*="job-sec"]',
                '[class*="job-detail"]', '.detail-content'];
  for (const sel of sels) {
    const nodes = Array.from(document.querySelectorAll(sel));
    const text = nodes.map(n => (n.innerText || '').trim()).filter(t => t).join('\n\n').trim();
    if (text.length >= 60) return text;
  }
  return '';
}
"""






# =====================================================================
# 行为拟人化
# =====================================================================

def _human_scroll(page, times: int = 6) -> None:
    """
    # [表面] 滚动页面若干次，每次之间睡一小觉
    # [本质] 匀速滚到底一秒被风控识破；步长随机 + 停顿随机更像真人，
    #        同时触发懒加载出更多岗位卡
    # [后果] 被弹验证码/封 IP 的概率显著降低
    """
    for _ in range(times):
        page.mouse.wheel(0, random.randint(300, 700))
        time.sleep(random.uniform(0.8, 2.0))


def _random_pause(low: float = 0.5, high: float = 1.5) -> None:
    time.sleep(random.uniform(low, high))


def _safe_text(node, selectors: list[str], timeout: int = 1500) -> str:
    """
    # [表面] 对 Playwright 节点按候选选择器逐个尝试，返回第一个非空文本
    # [本质] Boss 未登录时薪资节点是「存在但文本为空」的空壳，选择器命中不等于有值；
    #        逐个尝试比逗号组合更可控，任一选择器挂掉也不影响其他字段
    # [后果] 空字段稳定返回空串，不会因为 wait 超时把整张卡拖成失败
    """
    for selector in selectors:
        try:
            loc = node.locator(selector).first
            if loc.count() == 0:
                continue
            text = loc.inner_text(timeout=timeout).strip()
            if text:
                return text
        except Exception:
            continue
    return ""


def _page_text(page, limit: int = 800) -> str:
    """取页面开头一段文本，专用于识别风控/验证页。"""
    try:
        return page.inner_text("body")[:limit]
    except Exception:
        return ""


def _looks_blocked(text: str) -> bool:
    return any(kw in (text or "") for kw in RISK_KEYWORDS)


# =====================================================================
# 登录态 Cookie
# =====================================================================

# [表面] Cookie 整段字符串解析成 Playwright 的 cookie 列表
# [本质] Browser context 的 add_cookies 只认 {"name","value","url"} 结构；
#        浏览器 DevTools 里复制出来的是 "a=1; b=2; c=3" 这种请求头格式，
#        必须自己拆。不能简单 split("=") —— __zp_stoken__ 之类的值里常含 "="
#        和 ";"，所以要按第一个 "=" 切，且只按 "; " 切分
# [后果] 值里带等号也不会被截断，登录态才能真的生效

def _parse_cookie(raw: str, url: str = "https://www.zhipin.com") -> list[dict]:
    cookies: list[dict] = []
    for part in str(raw or "").split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, _, value = part.partition("=")
        # [表面] 名字和值都去掉首尾引号
        # [本质] 从 DevTools 复制的整段偶尔带 "wt2=\"abc\"" 这种包裹，
        #        也常在首尾带换行；值本身带引号会让签名校验失败、
        #        表现为「Cookie 明明填了却还是登录墙」
        # [后果] 粘贴方式粗糙也能用，不会因为多一对引号白跑一轮
        name = name.strip().strip('"').strip("'")
        value = value.strip().strip('"').strip("'")
        if not name:
            continue
        cookies.append({"name": name, "value": value, "url": url})
    return cookies


def _apply_cookie(context, raw: str) -> int:
    """
    # [表面] 把 Cookie 注入浏览器上下文，返回注入条数
    # [本质] Cookie 必须加在 context 上（不是 page 上），且要在 goto 之前加，
    #        首个请求才会带上登录态；加晚了首页已经以游客身份渲染完，
    #        薪资与详情页的登录墙判定都已经发生过了
    # [后果] 注入失败只降级为未登录抓取并打警告，不让整轮崩掉；
    #        日志只打条数，绝不打 Cookie 值
    """
    cookies = _parse_cookie(raw)
    if not cookies:
        return 0
    try:
        context.add_cookies(cookies)
    except Exception as exc:
        logger.warning("[Boss] Cookie 注入失败（本轮按未登录抓取）: %s", exc)
        return 0
    logger.info("[Boss] 已注入登录 Cookie %d 条（含 %s 等关键项）",
                len(cookies),
                "、".join(sorted({c["name"] for c in cookies} & {"wt2", "wbg", "__zp_stoken__", "zp_at"})) or "无")
    return len(cookies)


# =====================================================================
# 详情页
# =====================================================================

# [表面] 详情页的福利标签
# [本质] Boss 未登录时薪资数字被抹成「元」，但 .job-tags span 里的福利
#        （五险一金/年终奖/带薪年假…）是完整下发的，这是「待遇」段唯一
#        真实可用的素材来源
# [后果] 即使薪资不可见，卡片上也有一段真实的福利信息，而不是空白
BENEFITS_JS = r"""
() => {
  const out = [];
  document.querySelectorAll('.job-tags span, .job-tag').forEach(n => {
    const t = (n.innerText || '').trim();
    if (t) out.push(t);
  });
  return out;
}
"""


def _dedupe(items: list[str]) -> list[str]:
    """保序去重：福利标签在页面里会重复出现好几遍。"""
    seen = set()
    out = []
    for item in items:
        key = item.strip()
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _fetch_detail(detail_page, url: str) -> tuple[str, list[str]]:
    """
    # [表面] 打开岗位详情页，抽出 JD 全文 + 福利标签
    # [本质] 卡片上的描述只有一两句（有时就是几个技能标签），撑不起
    #        「职责/要求/待遇」三段式；详情页才有完整 JD 与福利。
    #        详情页会先跳 security.html 再回跳，正文节点异步挂载，
    #        所以必须显式等 .job-sec-text 出现，而不是睡固定时长。
    #        单条失败只记警告返回空值，由 JobCard.jd 自动退回卡片描述
    # [后果] 返回 (jd_text, benefits)；抓不到就是 ("", [])
    """
    if not url or "zhipin.com" not in url:
        return "", []
    try:
        detail_page.goto(url, timeout=DETAIL_TIMEOUT_MS, wait_until="domcontentloaded")

        # [表面] 先等职责/要求容器真正出现
        # [本质] 实测 goto 后 0.2~0.3 秒就跳去 security.html「请稍候」，
        #        正文是在回跳之后才挂上去的；固定 sleep 1.2 秒属于赌运气
        # [后果] 正常页 1~3 秒内拿到正文；改版时退回等任一容器
        try:
            detail_page.wait_for_selector(
                ".job-sec-text", state="attached", timeout=DETAIL_WAIT_MS
            )
        except Exception:
            try:
                detail_page.wait_for_selector(
                    ", ".join(DETAIL_SELECTORS[:2]), state="attached", timeout=3000
                )
            except Exception:
                pass
        detail_page.wait_for_timeout(600)

        text = collapse_spaces(str(detail_page.evaluate(DETAIL_JS) or ""))
        benefits: list[str] = []
        try:
            benefits = _dedupe([str(b) for b in (detail_page.evaluate(BENEFITS_JS) or [])])
        except Exception:
            benefits = []

        # [表面] 把「JD 拿到多少字」写进日志
        # [本质] 空 JD 与薄 JD 是抽取失败的头号原因，但此前日志只说
        #        「N 条有完整 JD」，查不到单条到底是空壳还是真短
        # [后果] 出事时一眼看出是详情页没抓到还是模型没抽出来
        if text:
            logger.info("[Boss] 详情 JD %d 字 | %s", len(text), url.rsplit("/", 1)[-1])
            return text[:4000], benefits
        if _looks_blocked(_page_text(detail_page)) or "security.html" in (detail_page.url or ""):
            logger.warning("[Boss] 详情页疑似风控，退回卡片描述: %s", url)
        else:
            logger.warning("[Boss] 详情页正文为空（改版或该岗位无 JD）: %s", url)
        return "", benefits
    except Exception as exc:
        logger.warning("[Boss] 详情页抓取失败（退回卡片描述）: %s | %s", url[:70], exc)
        return "", []


# =====================================================================
# 主入口
# =====================================================================

def _detail_targets(cards: list[JobCard], seen, limit: int) -> list[JobCard]:
    """
    # [表面] 决定这一轮让哪几条岗位进详情页
    # [本质] 列表页前排永远是同一批热门岗，它们早就入库了。以前按位置切
    #        cards[:limit]，配额整轮被老岗占住，真正要入库的新岗拿不到 JD，
    #        抽取时只看到卡片上几个技能标签 → 模型只能返回空数组，
    #        最终卡片上就出现「未能抽出职责与要求」。所以配额要按「是否已入库」发
    # [后果] 返回最多 limit 条未入库的卡；全已入库时返回空列表（一条都不白跑）
    """
    if limit <= 0:
        return []
    if seen is None:
        return cards[:limit]
    return [card for card in cards if not seen(card.url)][:limit]


def _dump_debug(cards: list[JobCard], cfg: dict) -> None:
    """
    # [表面] 把本轮抓到的原始内容落到 debug_job.txt
    # [本质] 「卡上没有职责/要求」有两种完全不同的成因（详情页没抓到 vs 抓到了
    #        但模型没抽出来），只看卡片根本分不清。默认关闭，需要排查时
    #        在 config.yaml 里把 job_source.debug_dump 打开
    # [后果] 出事时手里有一份可回看的原文，不用重新跑浏览器复现
    """
    if not bool((cfg.get("job_source") or {}).get("debug_dump")):
        return
    out = Path("debug_job.txt")
    lines = [f"[{datetime.now():%Y-%m-%d %H:%M:%S}] 本轮抓取取证：{len(cards)} 条", ""]
    for i, card in enumerate(cards, 1):
        lines.append(f"#{i} {card.title} | {card.company} | 薪资={card.salary!r}")
        lines.append(f"    url: {card.url}")
        lines.append(f"    card_desc({len(card.card_desc)} 字): {card.card_desc[:200]}")
        lines.append(f"    jd_text({len(card.jd_text)} 字): {card.jd_text[:800]}")
        lines.append(f"    benefits({len(card.benefits)} 个): {'、'.join(card.benefits[:10])}")
        lines.append("")
    out.write_text("\n".join(lines), encoding="utf-8")
    logger.info("[Boss] 抓取取证已写入 %s", out.resolve())


def crawl_jobs(cfg: dict, seen=None) -> list[JobCard]:
    """
    # [表面] 按配置打开 Boss 搜索页，抓前 N 条岗位（可选进详情页）
    # [本质] Camoufox 的 humanize=True 自动注入拟真鼠标轨迹与指纹扰动，
    #        外层再补滚动与随机等待，双保险过基础风控；
    #        整个轮次只开一次浏览器，详情页复用同一个标签页。
    #        seen(url)->bool 用于决定「详情页配额给谁」，见下面详情页段落的注释
    # [后果] 十几秒内拿到 10 条岗位，其中「真正还没入库的」前几条带完整 JD
    """
    src = cfg.get("job_source") or {}
    keyword = str(src.get("keyword") or "AI")
    city_code = str(src.get("city_code") or "101010100")
    max_items = int(src.get("max_items") or 10)
    headless = bool(src.get("headless", False))
    fetch_detail = bool(src.get("fetch_detail", True))
    detail_limit = int(src.get("detail_limit") or 3)
    cookie = str(src.get("cookie") or "").strip()

    url = f"{BOSS_BASE}?query={keyword}&city={city_code}"
    logger.info("[Boss] 开始抓取: %s", url)

    # [表面] 延迟 import 重依赖
    # [本质] camoufox 只在真的要开浏览器时才加载，单测不需要它
    from camoufox import DefaultAddons
    from camoufox.sync_api import Camoufox
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

    cards: list[JobCard] = []

    # [表面] headless 默认 False：Boss 对无头浏览器检测很凶，可见窗口存活率高
    # [本质] exclude_addons 关掉内置 uBlock Origin——它每次启动都去
    #        addons.mozilla.org 现下，本机被 451 挡回，纯拖慢并刷红字
    # [后果] 定时任务机器上会弹浏览器窗口，属预期行为
    with Camoufox(humanize=True, headless=headless, exclude_addons=[DefaultAddons.UBO]) as browser:
        page = browser.new_page()

        # [表面] 先注入登录 Cookie，再打开搜索页
        # [本质] Cookie 加在 context 上、且必须在第一个请求之前，首页才会
        #        以登录态渲染；加在 goto 之后，Boss 已经按游客身份下发过
        #        抹掉薪资的 HTML 与登录墙，再刷新也只是重新走一遍游客判定
        # [后果] 有 Cookie 时薪资/详情页正常；没配就静默跳过，行为同改造前
        if cookie:
            _apply_cookie(page.context, cookie)
        else:
            logger.info("[Boss] 未配置 BOSS_COOKIE，按未登录态抓取（薪资可能缺失）")

        page.goto(url, timeout=LIST_TIMEOUT_MS, wait_until="domcontentloaded")
        _random_pause(2.0, 4.0)

        # [表面] 等岗位卡挂到 DOM
        # [本质] 卡片带入场动画，「可见」判定会被持续重绘卡住，只能等 attached；
        #        真被风控时页面是验证页，等多久都不会有卡，必须识别出来
        # [后果] 慢网络不误判成改版，风控也不冒充空结果
        try:
            page.wait_for_selector(
                ",".join(CARD_SELECTORS), state="attached", timeout=CARD_WAIT_MS
            )
        except PlaywrightTimeoutError:
            head_text = _page_text(page)
            # [表面] 风控页 / 改版都要抛 CrawlError，而不是 return []
            # [本质] 返回空列表与「今天真没有新岗位」在日志上完全一样，
            #        站点改版或封禁会被误当成「没更新」，一挂就是好几天没人发现。
            #        抛出去由上层打红字堆栈，并继续推库里的存量
            # [后果] 「抓取失败」和「确实没有」从日志到退出码都能区分
            if _looks_blocked(head_text):
                raise CrawlError(f"被风控/安全验证/登录墙拦截（等几小时冷却，或先手动登录一次）: {url}")
            raise CrawlError(f"{CARD_WAIT_MS // 1000} 秒内未见岗位卡（改版或加载过慢）: {url}")

        _human_scroll(page, times=6)

        nodes = page.locator(",".join(CARD_SELECTORS)).all()
        logger.info("[Boss] 列表页命中 %d 张岗位卡", len(nodes))

        for node in nodes:
            if len(cards) >= max_items:
                break
            try:
                title = _safe_text(node, TITLE_SELECTORS)
                if not title:
                    continue
                company = _safe_text(node, COMPANY_SELECTORS)
                salary = _safe_text(node, SALARY_SELECTORS)
                desc = _safe_text(node, DESC_SELECTORS, timeout=1000)
                link = ""
                try:
                    link = node.locator("a").first.get_attribute("href", timeout=1000) or ""
                except Exception:
                    link = ""
                if link and not link.startswith("http"):
                    link = "https://www.zhipin.com" + link
                if not link:
                    link = url

                cards.append(
                    JobCard(
                        title=collapse_spaces(title),
                        company=collapse_spaces(company),
                        salary=collapse_spaces(salary),
                        card_desc=collapse_spaces(desc),
                        jd_text="",
                        url=link,
                    )
                )
                _random_pause(0.2, 0.6)
            except Exception as exc:
                logger.warning("[Boss] 单卡提取失败（可能风控或改版）: %s", exc)
                continue

        # [表面] 进详情页补 JD，配额只给「还没入库」的岗位
        # [本质] 列表页前排永远是同一批热门岗，它们早就入库了；按位置切
        #        cards[:detail_limit] 会让配额整轮被老岗占住，真正要入库的
        #        新岗拿不到 JD，抽取时只看到卡片上几个技能标签，
        #        模型只能老实返回空数组 —— 这正是「未抽出职责与要求」的根因
        # [后果] 每轮配额都花在「这轮真要入库的那几条」上；全已入库时一条都不白跑
        if fetch_detail and cards:
            targets = _detail_targets(cards, seen, detail_limit)
            if targets:
                logger.info(
                    "[Boss] 详情页配额：%d 条新岗（上限 %d，已在库的卡不再占配额）",
                    len(targets),
                    detail_limit,
                )
            else:
                logger.info("[Boss] 列表里全是已在库的岗位，本轮不进详情页")
            detail_page = browser.new_page()
            try:
                for card in targets:
                    card.jd_text, card.benefits = _fetch_detail(detail_page, card.url)
                    _random_pause(0.8, 1.6)
            finally:
                try:
                    detail_page.close()
                except Exception:
                    pass

    if not cards:
        logger.error("[Boss] 本轮没抓到任何岗位: %s", url)
    else:
        detail_ok = sum(1 for c in cards if c.jd_text)
        logger.info("[Boss] 本轮抓到 %d 条岗位，其中 %d 条有完整 JD", len(cards), detail_ok)
        _dump_debug(cards, cfg)
    return cards
