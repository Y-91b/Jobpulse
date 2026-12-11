# -*- coding: utf-8 -*-
"""
=====================================================================
[文件] contracts/models.py
[职责] 岗位数据契约。抓取产出 JobCard，抽取与卡片都只认这个结构。
=====================================================================
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class JobCard:
    """
    # [表面] 一条岗位
    # [本质] 卡片字段和 JD 字段分开存：详情页没抓到 JD 时还能退回卡片描述，
    #        而不是让整条岗位报废；benefits 单独存，是因为 Boss 未登录时
    #        薪资数字会被抹掉，但福利标签是完整下发的
    # [后果] 「待遇」这一段永远有真实素材，不会空着
    """
    title: str
    company: str
    salary: str
    card_desc: str
    jd_text: str
    url: str
    benefits: list[str] = field(default_factory=list)

    @property
    def jd(self) -> str:
        """优先完整 JD，没有就用卡片上的简述。"""
        return self.jd_text or self.card_desc
