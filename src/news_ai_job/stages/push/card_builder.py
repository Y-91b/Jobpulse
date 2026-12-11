# -*- coding: utf-8 -*-
"""
=====================================================================
[文件] news_ai_job/card_builder.py
[职责] 把一条岗位记录组装成飞书 2.0 interactive 卡片 JSON。纯函数，不发请求。
      版式：标题(带链接) -> 公司/薪资 -> 职责 -> 要求 -> 待遇 -> 查看详情按钮。
[铁律] 任何一个槽位为空，整段跳过；绝不出现「薪资：」后面空着。
=====================================================================
"""
from __future__ import annotations

import re
from datetime import datetime

from news_ai_job.core.text import truncate

# [表面] 像不像「薪资数字」
# [本质] 「20-35K」「15k」「1.5万」这类才算薪资；剩下的就是纯福利清单
# [后果] 待遇段能自动补上「福利：」前缀，读起来不会像一串无主语的名词
SALARY_LIKE_RE = re.compile(r"\d+\s*[-~至]\s*\d+|\d+\s*[kK千万]")


def _format_compensation(text: str) -> str:
    """
    # [表面] 给待遇文本补语义前缀
    # [本质] 有薪资数字就原样展示；只有福利时加「福利：」，
    #        避免卡片上出现「团建聚餐、零食下午茶、带薪年假」这种没头没尾的一行
    # [后果] 「待遇」这一段永远读得懂
    """
    value = (text or "").strip()
    if not value:
        return ""
    if value.startswith(("福利", "薪资", "待遇")):
        return value
    if SALARY_LIKE_RE.search(value):
        return value
    return "福利：" + value


# [表面] 卡片头模板色
# [本质] 岗位卡用蓝色，新闻卡用绿色，群里一眼能分清两个机器人
TEMPLATE = "blue"

# [表面] 爬虫/兜底可能带上的方括号
# [本质] markdown 的 [文字](链接) 语法里，文字部分的 [ ] 会被当成嵌套链接的
#        起止，导致整段链接渲染失败甚至直接显示原文
# [后果] 标题里带 [ ] 也能正常渲染成可点击链接
def _link_text(text: str) -> str:
    return (text or "").replace("[", "【").replace("]", "】")


def _header(title: str, subtitle: str, template: str = TEMPLATE) -> dict:
    return {
        "title": {"tag": "plain_text", "content": title},
        "subtitle": {"tag": "plain_text", "content": subtitle},
        "template": template,
    }


def _bullets(label: str, items: list[str]) -> dict | None:
    """
    # [表面] 一个小标题 + 若干条圆点
    # [本质] 空列表返回 None，由调用方跳过——这正是「空字段不展示」的落点
    # [后果] 卡片上永远不会出现只有标题没有内容的段落
    """
    if not items:
        return None
    body = "\n".join(f"- {truncate(item, 40, suffix='…')}" for item in items if str(item).strip())
    if not body:
        return None
    return {"tag": "markdown", "content": f"**{label}**\n{body}"}


def _company_line(company: str) -> str:
    """
    # [表面] 「公司：X」灰色小字
    # [本质] 薪资不放在这行——它已经独立成「薪资与福利」一段，
    #        同一句话在卡片上出现两遍纯属噪音
    # [后果] 这行只有公司名，没有就整行不渲染
    """
    return f"公司：{company}" if company else ""


def build_job_card(record: dict, headline: str = "💼 AI 岗位日报") -> dict:
    """
    # [表面] 一张岗位卡
    # [本质] 三段式摘要（职责/要求/待遇）是硬要求，这里是它的输出端：
    #        每段独立成块、独立判断是否为空；薪资待遇单独一段而不是塞进标题行，
    #        所以「薪资:」后面留空的 bug 从结构上就不可能出现
    # [后果] 数据丰满时是完整三段，数据稀疏时自动缩成标题 + 公司 + 按钮
    """
    info = record.get("info") or {}
    url = str(record.get("url") or "")
    job_title = str(info.get("job_title") or record.get("title") or "未命名岗位").strip()
    company = str(info.get("company") or record.get("company") or "").strip()
    salary = str(info.get("compensation") or "").strip()

    elements: list[dict] = []

    # 标题行：唯一的可点击入口（飞书 img/文本组件不支持绑定跳转，只能靠链接）
    elements.append({"tag": "markdown", "content": f"**[{_link_text(job_title)}]({url})**"})

    meta = _company_line(company)
    if meta:
        elements.append({"tag": "markdown", "content": f"<font color='grey'>{meta}</font>"})

    elements.append({"tag": "hr"})

    for label, key in (
        ("📌 岗位职责", "responsibilities"),
        ("🎯 任职要求", "requirements"),
    ):
        block = _bullets(label, info.get(key) or [])
        if block is not None:
            elements.append(block)

    # [表面] 薪资与福利段（三段式的第三段）
    # [本质] 独立成段，非空才渲染。Boss 未登录时这里显示的是「福利：五险一金、
    #        年终奖…」——来自详情页的真实标签，而不是「薪资：面议」这种空话
    # [后果] 三段式结构稳定，「薪资:」后留空的 bug 从结构上不可能出现
    if salary:
        elements.append(
            {"tag": "markdown", "content": f"**💰 薪资与福利**\n{_format_compensation(salary)}"}
        )

    if not info.get("responsibilities") and not info.get("requirements"):
        # [表面] 职责与要求都缺时的占位说明
        # [本质] 这句是给用户看的，不是给开发看的。原文确实没写职责要求
        #        （Boss 上很常见，尤其销售/实习岗）时，写「未能抽出」会让人
        #        以为机器人坏了；现在改成中性的「暂无详细描述」+ 指路原文
        # [后果] 降级状态对用户可见，但语气不像是故障
        elements.append(
            {"tag": "markdown", "content": "<font color='grey'>暂无详细描述，请查看原文</font>"}
        )

    elements.append(
        {
            "tag": "button",
            "text": {"tag": "plain_text", "content": "📄 查看岗位详情"},
            "type": "primary",
            "width": "default",
            "behaviors": [{"type": "open_url", "default_url": url}],
        }
    )

    subtitle = datetime.now().strftime("%Y-%m-%d %H:%M") + " · 今日 1 条"
    return {
        "schema": "2.0",
        "config": {"update_multi": True},
        "header": _header(title=headline, subtitle=subtitle),
        "body": {"elements": elements},
    }


def build_fallback_text(record: dict) -> str:
    """
    # [表面] 卡片被拒时的纯文本降级版
    # [本质] 飞书偶发卡片校验失败时退回 text 消息，保推送不断
    # [后果] 极端情况用户仍收到岗位，只是排版降级
    """
    info = record.get("info") or {}
    lines = [
        "💼 AI 岗位日报 " + datetime.now().strftime("%Y-%m-%d %H:%M"),
        str(info.get("job_title") or record.get("title") or ""),
    ]
    if info.get("company"):
        lines.append("公司：" + str(info["company"]))
    for item in (info.get("responsibilities") or [])[:3]:
        lines.append("· " + str(item))
    if info.get("compensation"):
        lines.append("待遇：" + str(info["compensation"]))
    lines.append("链接: " + str(record.get("url") or ""))
    return "\n".join(lines)
