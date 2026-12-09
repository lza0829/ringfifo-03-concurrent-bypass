# -*- coding: utf-8 -*-
from __future__ import annotations

import datetime as _dt
import os
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from .catalog import DRILLS, INSTANCES, SEGMENTS, SEGMENT_KEYS, seg_name
from .workspace import MAIN_SEGMENTS, MIN_ROUNDS, RingWorkspace, _int0

ROOT = Path(
    os.environ.get("环队目录")
    or os.environ.get("RINGFIFO_ROOT")
    or str(Path(__file__).resolve().parents[2])
)
SIM_MS_LIMIT = float(os.environ.get("仿真耗时上限毫秒") or 15000)
SYNTH_MS_LIMIT = float(os.environ.get("综合耗时上限毫秒") or 20000)
EXPORT_DIR = Path(os.environ.get("环队导出目录") or (ROOT / "exports"))

app = FastAPI(title="环队")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

ws = RingWorkspace(ROOT)


class DrillBody(BaseModel):
    编号: str = Field(min_length=1)


class SegmentBody(BaseModel):
    段: int = Field(ge=0)
    轮数: int = Field(default=MIN_ROUNDS, ge=MIN_ROUNDS)


class SimBody(BaseModel):
    段: int | None = None
    轮数: int = Field(default=MIN_ROUNDS, ge=1)
    BYPASS: int = 1
    MASK_WR: int = 0


def _gates(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    extra = extra or {}
    sim = extra.get("仿真") or ws._last_sim
    synth = extra.get("综合") or ws._last_synth
    if sim is None:
        sim = {"通过": False, "失败条数": 1, "耗时毫秒": ws.stats.last_sim_ms}
    if synth is None:
        synth = {"通过": False, "锁存告警": 1, "耗时毫秒": ws.stats.last_synth_ms}
    fail_n = _int0(extra.get("未过条数", sim.get("失败条数")), 0)
    faults = int(extra.get("进程异常合计", ws.stats.process_faults))
    sim_ms = float(sim.get("耗时毫秒") or 0.0)
    synth_ms = float(synth.get("耗时毫秒") or 0.0)
    latch = _int0(synth.get("锁存告警"), 0)
    cross = extra.get("对拍")
    if cross is None:
        cross = ws._cross_check(sim) if sim.get("节拍") else {"一致": False, "缺席": ["波迹屏"]}
    return {
        "进程异常": {"通过": faults == 0, "实际": faults, "上限": 0, "说明": "仿真/综合不得异常退出"},
        "仿真对拍": {
            "通过": bool(sim.get("通过")) and fail_n == 0,
            "实际": fail_n,
            "上限": 0,
            "说明": "波形节拍与期望水位、读数据须一致",
        },
        "四席对拍": {
            "通过": bool(cross.get("一致")) and not cross.get("缺席"),
            "缺席": cross.get("缺席") or [],
            "说明": "入队席、出队席、波迹屏、导出摘要同轮对拍读数据与水位；缺席整笔未完成",
        },
        "锁存告警": {
            "通过": latch == 0 and bool(synth.get("通过")),
            "实际": latch,
            "上限": 0,
            "说明": "综合不得推断锁存",
        },
        "仿真耗时": {
            "通过": sim_ms <= SIM_MS_LIMIT,
            "实际毫秒": round(sim_ms, 2),
            "上限毫秒": SIM_MS_LIMIT,
            "说明": "单次仿真耗时",
        },
        "综合耗时": {
            "通过": synth_ms <= SYNTH_MS_LIMIT,
            "实际毫秒": round(synth_ms, 2),
            "上限毫秒": SYNTH_MS_LIMIT,
            "说明": "单次综合耗时",
        },
    }


@app.get("/api/health")
def health():
    return {"状态": "正常", "服务": "环队"}


@app.get("/api/status")
def status():
    data = ws.status_view()
    data["导出次数"] = len(_list_exports())
    # 次数递增：与上一次观测相比不得回退（仿真与综合各自单调）。
    prev = getattr(app.state, "last_counts", None)
    if prev is None:
        prev = (data["仿真次数"], data["综合次数"])
        data["机况递增"] = True
    else:
        data["机况递增"] = (
            data["仿真次数"] >= prev[0] and data["综合次数"] >= prev[1]
        )
    app.state.last_counts = (data["仿真次数"], data["综合次数"])
    return data


@app.get("/api/catalog")
def catalog():
    return ws.catalog_view()


@app.get("/api/level")
def level():
    return ws.level_view()


@app.get("/api/wave")
def wave():
    return ws.wave_view()


@app.get("/api/seat/in")
def seat_in():
    return ws.seat_view("in")


@app.get("/api/seat/out")
def seat_out():
    return ws.seat_view("out")


@app.post("/api/sim/run")
def sim_run(body: SimBody | None = None):
    body = body or SimBody()
    sim = ws.run_sim(seg=body.段, rounds=body.轮数, bypass=body.BYPASS, mask_wr=body.MASK_WR)
    gates = _gates({"仿真": sim, "综合": ws._last_synth or {
        "通过": False, "锁存告警": 0, "耗时毫秒": 0,
    }})
    return {"仿真": sim, "门槛": gates}


@app.post("/api/synth/run")
def synth_run():
    synth = ws.run_synth()
    gates = _gates({"综合": synth})
    return {"综合": synth, "门槛": gates}


@app.get("/api/limits")
def limits():
    return {"门槛": _gates({}), "工具": ws.tool_status()}


@app.get("/api/drills")
def drills():
    return {"演阵": DRILLS}


@app.post("/api/drill/run")
def drill_run(body: DrillBody):
    try:
        row = ws.run_drill(body.编号)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    # 负例/打架探针（A14/A16）以「判红」为过；其余演阵以仿真对拍口径核门。
    probe = body.编号 in ("A14", "A16")
    if probe:
        gates = _gates({})
    else:
        gates = _gates({
            "未过条数": 0 if row["核对通过"] else 1,
            "仿真": row.get("仿真"),
            "对拍": row.get("对拍"),
        })
    return {"结果": row, "门槛": gates}


@app.post("/api/drill/run-all")
def drill_all():
    batch = ws.run_all_drills()
    if ws._last_synth is None:
        ws.run_synth()
    gates = _gates({
        "未过条数": batch["未过条数"],
        "进程异常合计": batch["进程异常合计"],
        "仿真": ws._last_sim,
        "综合": ws._last_synth,
    })
    batch["门槛"] = gates
    batch["整批通过"] = batch["未过条数"] == 0 and all(g["通过"] for g in gates.values())
    return batch


@app.get("/api/segments")
def segments():
    view = []
    for seg in SEGMENTS:
        last = ws._seg_runs.get(seg["编号"])
        view.append({
            **seg,
            "已跑": bool(last),
            "过门": bool(last.get("核对通过")) if isinstance(last, dict) else False,
        })
    return {"段": view, "至少轮数": MIN_ROUNDS}


@app.post("/api/segment/run")
def segment_run(body: SegmentBody):
    try:
        row = ws.run_segment(body.段, body.轮数)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    gates = _gates({
        "未过条数": 0 if row["核对通过"] else 1,
        "仿真": row["仿真"],
        "综合": row["综合"],
        "对拍": row["对拍"],
    })
    return {"结果": row, "门槛": gates}


@app.post("/api/segment/run-all")
def segment_run_all():
    batch = ws.run_all_segments()
    gates = _gates({
        "未过条数": batch["未过条数"],
        "进程异常合计": batch["进程异常合计"],
        "仿真": ws._last_sim,
        "综合": ws._last_synth,
    })
    batch["门槛"] = gates
    batch["整批通过"] = batch["未过条数"] == 0 and all(g["通过"] for g in gates.values())
    return batch


# ---------- 导出摘要 ----------

def _now_tag() -> str:
    return _dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def _trace_lines(sim: dict[str, Any], limit: int = 24) -> list[str]:
    """导出段内读数据与水位痕迹：逐拍给出读数据、写数据、水位、满空。"""
    rows = sim.get("节拍") or []
    picked = [r for r in rows if r["读使能"] == "是"]
    if not picked:
        picked = rows[-limit:]
    lines = ["读拍痕迹（节拍 / 深度档 / 写数据 / 读数据 / 水位 / 满 / 空）："]
    for r in picked[-limit:]:
        lines.append(
            f"  节拍 {r['节拍']:>3} 档{r['深度档']} 写{r['写数据']} 读{r['读数据']} "
            f"水位{r['水位']} 满{r['满']} 空{r['空']} 段{r['段']}"
        )
    return lines


def _seg_report(title: str, sim: dict[str, Any], synth: dict[str, Any] | None) -> list[str]:
    summ = sim.get("段摘要") or {}
    seg = sim.get("段")
    name = seg_name(int(seg)) if seg is not None else "未定段"
    lines = [
        f"〔{name} · 段 {seg}〕",
        f"  仿真：{'通过' if sim.get('通过') else '未过'} · "
        f"失败 {sim.get('失败条数')}（水位 {sim.get('水位失败')} / 读数据 {sim.get('数据失败')}）",
        f"  末态水位 {summ.get('末态水位')} · 满 {summ.get('末态满')} · "
        f"空 {summ.get('末态空')} · 末读数据 {summ.get('末读数据')}",
    ]
    if synth:
        lines.append(
            f"  综合：{'通过' if synth.get('通过') else '未过'} · "
            f"锁存告警 {synth.get('锁存告警')} · {synth.get('耗时毫秒')} ms"
        )
    lines.extend(_trace_lines(sim))
    return lines


def _write_export(kind: str, lines: list[str]) -> dict[str, Any]:
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    tag = _now_tag()
    fn = f"{tag}-{kind}.txt"
    path = EXPORT_DIR / fn
    body = "\n".join(lines)
    path.write_text(body + "\n", encoding="utf-8")
    return {
        "时间戳": tag,
        "类别": kind,
        "文件": str(path),
        "正文": body,
        "行": [{"内容": ln} for ln in lines],
    }


@app.post("/api/export/red")
def export_red():
    """空态读陈旧的红态导出：BYPASS=0 复现旧行为（读口吃陈旧零、水位非空）。"""
    sim = ws.run_sim(seg=0, rounds=MIN_ROUNDS, bypass=0, keep_last=True)
    synth = ws.run_synth()
    lines = [
        "环队 · 红态导出（空态读陈旧）",
        f"时间：{_dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')}",
        "现象：空队同拍既写又读时，读口吃到陈旧零，水位却已非空；读数据与水位打架。",
        "构造：BYPASS=0（关闭空态同拍旁路，复现底座旧行为）。",
        "",
    ]
    lines.extend(_seg_report("红态", sim, synth))
    lines.append("")
    lines.append(f"结论：{'红' if _int0(sim.get('失败条数'), 0) > 0 else '未复现红态'}"
                 f" · 失败 {sim.get('失败条数')} · 读数据失败 {sim.get('数据失败')}")
    out = _write_export("red", lines)
    return {**out, "仿真": sim, "综合": synth, "红态": _int0(sim.get("失败条数"), 0) > 0}


@app.post("/api/export/green")
def export_green():
    """三段同拍都过门的绿态导出：每段四轮仿真 + 段末立刻综合（锁存为零）。"""
    batch = ws.run_all_segments()
    lines = [
        "环队 · 绿态导出（三段同拍过门）",
        f"时间：{_dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')}",
        "口径：空态同拍 / 半满同拍 / 满态同拍各至少四轮仿真；每段结束立刻综合，锁存告警须为零。",
        "对拍：入队席、出队席、波迹屏、导出摘要同轮核对读数据与水位。",
        "",
    ]
    for row in batch["分段"]:
        lines.extend(_seg_report("绿态", row["仿真"], row["综合"]))
        cross = row["对拍"]
        lines.append(f"  四席对拍：{'一致' if cross.get('一致') else '不一致'} · "
                     f"缺席 {'、'.join(cross.get('缺席') or []) or '无'}")
        for seat, info in (cross.get("席位") or {}).items():
            lines.append(f"    {seat}：{info}")
        lines.append("")
    lines.append(f"三段通过：{'是' if batch.get('三段通过') else '否'} · "
                 f"未过条数 {batch.get('未过条数')} · 进程异常 {batch.get('进程异常合计')}")
    out = _write_export("green", lines)
    return {**out, "分段": batch, "三段通过": bool(batch.get("三段通过"))}


@app.post("/api/export/negative")
def export_negative():
    """负例导出：关掉同拍写使能只掩盖水位，读数据仍陈旧；须判红。"""
    sim = ws.run_sim(seg=9, rounds=MIN_ROUNDS, mask_wr=1, keep_last=True)
    caught = _int0(sim.get("数据失败"), 0) > 0
    lines = [
        "环队 · 负例导出（关掉同拍写使能）",
        f"时间：{_dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')}",
        "构造：MASK_WR=1，空态同拍整拍压掉。",
        f"现象：水位/空标志看着正常（失败水位 {sim.get('水位失败')}），"
        f"但读数据失败 {sim.get('数据失败')} 条。",
        f"结论：{'负例被抓住（读数据露馅）' if caught else '负例未被抓住（期望被放宽）'}",
        "",
    ]
    lines.extend(_seg_report("负例", sim, None))
    out = _write_export("negative", lines)
    return {**out, "仿真": sim, "负例被抓住": caught}


def _list_exports() -> list[dict[str, Any]]:
    if not EXPORT_DIR.exists():
        return []
    items = []
    for p in sorted(EXPORT_DIR.glob("*.txt")):
        parts = p.stem.split("-", 3)
        items.append({
            "文件": p.name,
            "时间戳": "-".join(parts[:3]) if len(parts) >= 4 else p.stem,
            "类别": parts[3] if len(parts) >= 4 else "unknown",
            "大小": p.stat().st_size,
            "修改": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(p.stat().st_mtime)),
        })
    return items


@app.get("/api/exports")
def exports():
    return {"导出目录": str(EXPORT_DIR), "导出": _list_exports()}


@app.get("/api/export/summary")
def export_summary():
    if ws._last_sim is None:
        ws.run_sim()
    if ws._last_synth is None:
        ws.run_synth()
    gates = _gates({})
    sim = ws._last_sim or {}
    synth = ws._last_synth or {}
    lines = [
        "环队 · 队况摘要",
        f"时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"当前段：{sim.get('段')} · 仿真：{'通过' if sim.get('通过') else '未过'} · "
        f"失败 {sim.get('失败条数')}（读数据失败 {sim.get('数据失败')}）",
        f"末态水位：{sim.get('末态水位')} · 满：{sim.get('末态满')} · 空：{sim.get('末态空')} "
        f"· 末读数据：{sim.get('末读数据')}",
        f"综合：{'通过' if synth.get('通过') else '未过'} · 锁存告警 {synth.get('锁存告警')}",
        "门闩：",
    ]
    for name, g in gates.items():
        lines.append(f"- {name}：{'过' if g['通过'] else '未过'} · {g['说明']}")
    lines.extend(_trace_lines(sim))
    lines.append("实例：")
    for inst in INSTANCES:
        lines.append(f"- 〔{inst['编号']}〕{inst['队名']} · 深{inst['深度']} · 位宽{inst['位宽']}")
    text = "\n".join(lines)
    return {
        "标题": "队况摘要",
        "正文": text,
        "行": [{"内容": ln} for ln in lines],
        "整包通过": all(g["通过"] for g in gates.values()),
    }


@app.post("/api/export/summary")
def export_summary_write(kind: str = Query(default="snapshot")):
    data = export_summary()
    out = _write_export(kind or "snapshot", [ln["内容"] for ln in data["行"]])
    data.update({k: out[k] for k in ("时间戳", "类别", "文件") if k in out})
    data["导出"] = _list_exports()
    return data
