# -*- coding: utf-8 -*-
"""
=====================================================================
[文件] news_ai_job/llm_extractor.py
[职责] 把岗位 JD 抽成严格三段式 JSON：职责 / 要求 / 待遇。
      本文件只关心招聘信息，不掺任何新闻摘要逻辑（与 news_ai_science
      的提示词完全独立，两套模板不共享）。

[重要] 输出结构由飞书卡片直接消费；缺字段一律给空串/空数组，
      卡片层据此整段跳过，绝不会出现「薪资:」后面空着。
=====================================================================
"""
from __future__ import annotations

import json
import re

from news_ai_job.contracts.models import JobCard
from news_ai_job.core.errors import LLMError
from news_ai_job.core.logger import get_logger
from news_ai_job.core.text import truncate
from news_ai_job.stages.generate.client import LLMClient

logger = get_logger(__name__)

# [表面] 每段最多几条、每条多长
# [本质] 卡片上三段并列，条数太多会撑爆一屏；40 字够说清一件事
# [后果] 卡片版面稳定，不因 JD 长短而忽高忽低
ITEMS_MIN = 2
ITEMS_MAX = 4
ITEM_CHARS = 40

FORMAT_RETRIES = 2

# [表面] 条目开头的列表符号：- • · * 或 1. 1、 1)
# [本质] 卡片每条自己会加「- 」，模型再带一层就变成「- - 职责」/「- 1. 职责」
# [后果] 不管模型怎么排版，卡片上永远是一层统一的项目符号
_LIST_MARK_RE = re.compile(r"^\s*(?:[-•·*]+|\d+\s*[.、)）])\s*")

# [表面] 模型「什么都没抽到」时会吐的占位词
# [本质] 提示词要求它绝不能返回空列表，只允许返回 ["内容缺失"]；
#        但这个哨兵一旦进卡片就会渲染成「- 内容缺失」，比不显示更难看。
#        所以这里是「提示词侧的哨兵」与「展示侧的空」之间的转换点
# [后果] 模型永远有话说，卡片永远是干净的
_MISSING_MARKS = {
    "内容缺失", "（内容缺失）", "(内容缺失)", "暂无", "无", "未提供", "未提及",
    "没有提及", "N/A", "n/a", "-", "—", "未知",
}


# =====================================================================
# 提示词
# =====================================================================

SYSTEM_PROMPT = (
    "你是一名资深 HR，擅长把招聘启事整理成结构化摘要。"
    "即使原文没有小标题、只有一整段连续描述，你也必须自己归纳出要点，"
    "不得因为「没看到分点」就返回空数组。"
    "你的回答必须是一个 JSON 对象，不要输出任何解释、寒暄或 markdown 代码块标记。"
)


def build_messages(card: JobCard) -> list[dict]:
    """
    # [表面] 拼 system + user
    # [本质] JD 截断到 2500 字：三段式摘要只需要职责/要求/待遇的事实，
    #        整篇塞进去只会拖慢私有模型并诱发编造；
    #        同时把已知的卡片字段（公司/薪资）作为参考喂进去，
    #        避免详情页缺失时连公司名都抽不出来
    # [后果] 单次调用 token 可控，且模型有足够上下文
    """
    jd = truncate(card.jd, 2500, suffix="…")
    benefits = "、".join(card.benefits[:12]) if card.benefits else "（未标注）"
    user_content = (
        f"岗位标题：{card.title}\n"
        f"公司名称：{card.company or '（未知）'}\n"
        f"卡片标注薪资：{card.salary or '（未标注）'}\n"
        f"详情页福利标签：{benefits}\n"
        f"岗位原文：\n{jd}\n\n"
        "【任务要求】\n"
        "1. 你是资深 HR，请阅读上面的岗位描述：原文分点明确就直接提取；"
        "如果原文是一整段连续描述，请你从段落中归纳提炼出 2~3 条【岗位职责】"
        "和 2~3 条【任职要求】。不要因为原文没写「岗位职责：」这类小标题就返回空数组。\n"
        f"2. responsibilities（岗位职责）与 requirements（任职要求）各 "
        f"{ITEMS_MIN} 到 {ITEMS_MAX} 条，每条不超过 {ITEM_CHARS} 字，"
        "用动宾短语，不要复述整段 JD。\n"
        "3. compensation（薪资待遇）由薪资与福利两部分组成：有薪资数字就写「20-35K·14薪」；"
        "只有福利就写「福利：五险一金、年终奖、带薪年假」；两者都没有才返回空字符串。"
        "禁止写「面议」「未提及」这类占位词。\n"
        "4. company 统一用公司简称（去掉「有限公司」等后缀）。\n"
        '5. 只有在原文确实完全没有提到任何职责和要求（极罕见）时，'
        '才返回 ["内容缺失"]，绝不能返回空列表 []。\n\n'
        "【返回格式】\n"
        '{"job_title": "中文岗位标题", "company": "公司简称", '
        '"responsibilities": ["职责1", "职责2"], '
        '"requirements": ["要求1", "要求2"], '
        '"compensation": "20-35K·14薪，六险一金"}'
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]


# =====================================================================
# 解析与兜底
# =====================================================================

def _strip_fences(raw: str) -> str:
    """剥掉 ```json ... ``` 围栏；模型再怎么被叮嘱也可能加。"""
    text = (raw or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


def _clean_list(value) -> list[str]:
    """
    # [表面] 把模型给的列表清洗成合规条目
    # [本质] 去列表符号（卡片自己用 markdown 列表渲染，带 "- " 会出现双层圆点）、
    #        去空串、剥掉「内容缺失」哨兵、按 ITEM_CHARS 截断、最多 ITEMS_MAX 条
    # [后果] 卡片里每条都干净且等长；哨兵不会变成一条假内容
    """
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for entry in value:
        # [表面] 连「1. / 1、」这类编号一起剥掉
        # [本质] 卡片每条自己会加「- 」，模型带编号就渲染成「- 1. 职责」两层符号
        # [后果] 不管模型怎么排版，卡片上都是一层统一的项目符号
        line = truncate(_LIST_MARK_RE.sub("", str(entry)).strip(), ITEM_CHARS)
        if line and line not in _MISSING_MARKS:
            out.append(line)
    return out[:ITEMS_MAX]


def parse_job_json(raw: str) -> dict | None:
    """
    # [表面] 从模型回复里抠出结构化岗位信息
    # [本质] 先剥围栏，再取第一个 { 到最后一个 }；解析不出来返回 None 交给上层重试，
    #        绝不用正则硬猜字段
    # [后果] 脏回复要么被正确救回，要么明确失败
    """
    text = _strip_fences(raw)
    if not text:
        return None
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None

    responsibilities = _clean_list(data.get("responsibilities"))
    requirements = _clean_list(data.get("requirements"))
    compensation = str(data.get("compensation") or "").strip()

    # [表面] 占位词视同没抽到
    # [本质] 模型很喜欢在没薪资时写「面议/未提及」，这正是用户明确要求
    #        不能出现的空壳信息
    # [后果] 卡片不会出现「薪资待遇：面议」这种废话
    if compensation in {"面议", "未提及", "暂无", "无", "未知", "N/A", "n/a", "-"}:
        compensation = ""

    # [表面] 职责/要求都空也照原样返回，不再判成「解析失败」
    # [本质] 模型返回空数组有两种含义：真没内容，或者格式坏了。前者是可解析的
    #        事实（标题、公司、福利都还在），判成失败会把整条丢掉重试三次，
    #        白烧两份 token 还是同样的空结果——重试只对「格式坏」有意义
    # [后果] 薄 JD 一条只花一次调用；是否值得推由 storage 的待推优先级决定
    return {
        "job_title": str(data.get("job_title") or "").strip(),
        "company": str(data.get("company") or "").strip(),
        "responsibilities": responsibilities,
        "requirements": requirements,
        "compensation": compensation,
    }


def _compensation_from_page(card: JobCard) -> str:
    """
    # [表面] 用页面事实拼出「待遇」
    # [本质] 优先薪资；没有薪资时用详情页福利标签拼成「福利：A、B、C」，
    #        绝不写「面议」这种没有信息量的话
    # [后果] 待遇段尽量非空，且每个字都来自页面
    """
    if card.salary:
        return card.salary
    if card.benefits:
        return "福利：" + "、".join(card.benefits[:6])
    return ""


def _fallback(card: JobCard, reason: str) -> dict:
    """
    # [表面] 模型不可用时的结构化兜底
    # [本质] 需求钉死：模型挂掉不等于停推。卡片字段里本来就有标题/公司/薪资，
    #        先用它们填；职责与要求留空，卡片层会自动跳过这两段，
    #        绝不拿 JD 原文硬凑成「职责」误导用户
    # [后果] 推送 100% 可用；换来的代价是这一条岗位信息较少（日志会标记）
    """
    logger.error("岗位抽取失败，走兜底: %s | %s", card.title[:30], reason)
    return {
        "job_title": card.title,
        "company": card.company,
        "responsibilities": [],
        "requirements": [],
        "compensation": _compensation_from_page(card),
        "is_fallback": True,
    }


def extract_job(card: JobCard, client: LLMClient | None) -> dict:
    """
    # [表面] 一条岗位 -> 三段式结构化 JSON
    # [本质] 三条路径：无客户端直接兜底；调用成功则严格解析；
    #        解析失败最多重试 FORMAT_RETRIES 次，并把上一轮脏输出回喂纠正
    # [后果] 单条失败不影响整轮
    """
    if client is None:
        return _fallback(card, "无 LLM 客户端")

    messages = build_messages(card)
    last_reason = "未知原因"
    for attempt in range(FORMAT_RETRIES + 1):
        try:
            # [表面] 不再硬编码 max_tokens，用客户端的配置值
            # [本质] 原来这里写死 3000，把 config.yaml 的 llm.max_tokens 顶掉了；
            #        该模型会先吃 reasoning 预算，改配置却不生效是典型的暗坑
            # [后果] 调参只需改 config.yaml
            raw = client.chat(messages, temperature=0.2)
        except LLMError as exc:
            last_reason = str(exc)
            break

        parsed = parse_job_json(raw)
        if parsed is not None:
            if not parsed["job_title"]:
                parsed["job_title"] = card.title
            if not parsed["company"]:
                parsed["company"] = card.company
            if not parsed["compensation"]:
                # [表面] 模型判定无薪资时，退回页面上的事实
                # [本质] 优先用卡片标注的薪资；Boss 未登录时薪资被抹掉，
                #        但详情页福利标签是完整下发的，用福利兜住「待遇」这一段
                # [后果] 有薪资显示薪资，只有福利显示福利，真没有才留空
                parsed["compensation"] = _compensation_from_page(card)
            parsed["is_fallback"] = False
            if not parsed["responsibilities"] and not parsed["requirements"]:
                # [表面] 薄 JD 只记警告，不再当失败重试
                # [本质] 模型老实说「原文没有职责/要求」时，重试三次也还是空数组
                # [后果] 省两次调用；卡片层会自动只渲染标题+公司+待遇
                logger.warning("JD 信息过薄，只保留标题/公司/待遇: %s", card.title[:30])
            return parsed

        last_reason = "模型返回的不是合法 JSON"
        # [表面] 把脏回复的前 200 字打进日志
        # [本质] 「解析失败」有两种成因完全不同的情况：模型吐了非 JSON 的散文，
        #        或者它老老实实返回了空数组（解析器要求职责/要求至少有一项非空）。
        #        不打原文就只能靠猜，而这两类问题的修法相反
        # [后果] 下次失败能一眼定性，不用重爬去复现
        logger.warning("JSON 解析失败(第 %d 次)，%s | 回复前 200 字: %r",
                       attempt + 1, card.title[:30], (raw or "")[:200])
        if attempt < FORMAT_RETRIES:
            messages = messages + [
                {"role": "assistant", "content": raw},
                {"role": "user", "content": "你上次的输出不是合法 JSON 对象或缺少 responsibilities/requirements。请只输出 JSON 对象本身。"},
            ]

    return _fallback(card, last_reason)
