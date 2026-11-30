"""screenhall — 受保护显示寄存区的优先级反转教学分析台（仅标准库、全程离线）。

模块：
  model      课室/显示区/任务/占区工序数据模型与三种合同常量
  loader     课室 JSON 描述加载与解析期校验
  scheduler  naive / PIP / PCP 三种合同的逐拍调度模拟
  analyzer   阻塞项 B_i、响应时间分析、天花板/继承合同核定、拒排条件
  guard      值守台开机核验（屏口/读件人/预留内存/显示许可）与正式页
"""
from .analyzer import HallAnalysis, analyze_hall
from .guard import GuardReport, inspect, write_license, write_page
from .loader import HallSpecError, load_hall_file, load_hall_text
from .model import (
    METER,
    NAIVE,
    PCP,
    PIP,
    PROTOCOLS,
    STAMP,
    URGENT,
    DisplayRegion,
    Hall,
    Job,
    LockOp,
)
from .scheduler import ScheduleResult, schedule

__all__ = [
    "HallAnalysis", "analyze_hall",
    "GuardReport", "inspect", "write_license", "write_page",
    "HallSpecError", "load_hall_file", "load_hall_text",
    "METER", "NAIVE", "PCP", "PIP", "PROTOCOLS", "STAMP", "URGENT",
    "DisplayRegion", "Hall", "Job", "LockOp",
    "ScheduleResult", "schedule",
]
