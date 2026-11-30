"""课室任务 JSON 描述的加载与校验（仅标准库）。

描述文件形如：

    {
      "hall": "three_job_classroom",
      "horizon": 120,
      "regions": [
        {"name": "DISP", "start": "0x400", "size": 32,
         "users": ["urgent", "meter"]}
      ],
      "jobs": [
        {"name": "L", "level": "meter",  "release": 0,  "deadline": 110,
         "compute": 9, "ops": [{"at": 2, "region": "DISP", "hold": 3}],
         "note": "先入区，两道工序"},
        {"name": "H", "level": "urgent", "release": 3,  "deadline": 9,
         "compute": 4, "ops": [{"at": 0, "region": "DISP", "hold": 1}]},
        {"name": "M", "level": "stamp",  "release": 1,  "deadline": 60,
         "compute": 4}
      ]
    }

时间单位为抽象“拍”（tick）。同一时刻只交一个持证作业即单处理器语义。
"""
from __future__ import annotations

import json

from .model import (
    PROTOCOLS,
    DisplayRegion,
    Hall,
    Job,
    LockOp,
    PRIORITY_LEVELS,
)


class HallSpecError(Exception):
    pass


def _int(value, what: str) -> int:
    if isinstance(value, bool):
        raise HallSpecError(f"{what} 不能是布尔值")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value, 16) if value.lower().startswith("0x") else int(value)
        except ValueError:
            pass
    raise HallSpecError(f"{what}={value!r} 不是整数")


def load_hall_text(text: str, path: str | None = None) -> Hall:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise HallSpecError(f"课室描述不是合法 JSON：{exc}") from None
    if not isinstance(data, dict):
        raise HallSpecError("课室描述顶层必须是对象")

    name = data.get("hall")
    if not isinstance(name, str) or not name:
        raise HallSpecError("缺少 hall 名称")
    horizon = _int(data.get("horizon", 0), "horizon")
    if horizon <= 0:
        raise HallSpecError("horizon 开窗时长必须为正")

    regions = _load_regions(data.get("regions", []))
    jobs = _load_jobs(data.get("jobs", []))
    if not jobs:
        raise HallSpecError("至少需要一笔任务")

    hall = Hall(name=name, regions=regions, jobs=jobs, horizon=horizon,
                source_path=path)
    problems = hall.validate()
    if problems:
        raise HallSpecError("；".join(problems))
    return hall


def _load_regions(raw) -> dict[str, DisplayRegion]:
    if not isinstance(raw, list):
        raise HallSpecError("regions 必须是数组")
    regions: dict[str, DisplayRegion] = {}
    for item in raw:
        if not isinstance(item, dict):
            raise HallSpecError("每个 region 必须是对象")
        rname = item.get("name")
        if not isinstance(rname, str) or not rname:
            raise HallSpecError("显示区缺少 name")
        if rname in regions:
            raise HallSpecError(f"显示区 {rname} 重复定义")
        start = _int(item.get("start"), f"region {rname}.start")
        size = _int(item.get("size"), f"region {rname}.size")
        if start < 0 or size <= 0:
            raise HallSpecError(f"显示区 {rname} 地址非法")
        users = item.get("users", [])
        if not isinstance(users, list) or not users:
            raise HallSpecError(f"显示区 {rname} 必须给出非空持证名单 users")
        if any(u not in PRIORITY_LEVELS for u in users):
            raise HallSpecError(
                f"显示区 {rname} 持证等级只能取 {PRIORITY_LEVELS}"
            )
        regions[rname] = DisplayRegion(
            name=rname, start=start, size=size, users=tuple(users)
        )
    return regions


def _load_jobs(raw) -> dict[str, Job]:
    if not isinstance(raw, list):
        raise HallSpecError("jobs 必须是数组")
    jobs: dict[str, Job] = {}
    for item in raw:
        if not isinstance(item, dict):
            raise HallSpecError("每个 job 必须是对象")
        jname = item.get("name")
        if not isinstance(jname, str) or not jname:
            raise HallSpecError("任务缺少 name")
        if jname in jobs:
            raise HallSpecError(f"任务 {jname} 重复定义")
        level = item.get("level")
        if level not in PRIORITY_LEVELS:
            raise HallSpecError(f"任务 {jname} 等级 {level!r} 非法")
        release = _int(item.get("release", 0), f"job {jname}.release")
        deadline = _int(item.get("deadline"), f"job {jname}.deadline")
        compute = _int(item.get("compute"), f"job {jname}.compute")
        ops = []
        for op in item.get("ops", []):
            if not isinstance(op, dict):
                raise HallSpecError(f"任务 {jname} 的工序必须是对象")
            ops.append(LockOp(
                at=_int(op.get("at"), f"job {jname}.op.at"),
                region=op.get("region"),
                hold=_int(op.get("hold"), f"job {jname}.op.hold"),
            ))
        ops.sort(key=lambda o: o.at)
        jobs[jname] = Job(
            name=jname, level=level, release=release, deadline=deadline,
            compute=compute, ops=ops, note=str(item.get("note", "")),
        )
    return jobs


def load_hall_file(path: str) -> Hall:
    with open(path, "r", encoding="utf-8") as fh:
        return load_hall_text(fh.read(), path)


def protocol_choice(value: str) -> str:
    if value not in PROTOCOLS:
        raise HallSpecError(f"未知占区合同 {value!r}，可选 {PROTOCOLS}")
    return value
