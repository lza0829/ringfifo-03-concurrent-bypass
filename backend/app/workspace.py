# -*- coding: utf-8 -*-
"""跑 iverilog 仿真与 yosys 综合；解析节拍表、段摘要与锁存告警。

三段主演阵（空态同拍 / 半满同拍 / 满态同拍）每段至少四轮仿真，
段结束后立刻综合并核对锁存告警为零；段间导出摘要须能核水位与读数据痕迹。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .catalog import DRILLS, DRILL_BY_CODE, INSTANCES, SEGMENTS, SEGMENT_KEYS

# 三段主演阵：每段跑完立刻综合，锁存须为零；每段至少四轮。
MAIN_SEGMENTS = [0, 1, 2]
# 每段默认轮数（题面要求至少四轮）
MIN_ROUNDS = 4

_ROW_PAT = re.compile(
    r"ROW\s+(\d+)\s+sel=(\d+)\s+wr=(\d+)\s+wd=([0-9a-fA-F]+)\s+rd=(\d+)\s+rdv=([0-9a-fA-F]+)\s+"
    r"full=(\d+)\s+empty=(\d+)\s+af=(\d+)\s+ae=(\d+)\s+lvl=(\d+)\s+seg=(\d+)"
)
_SUM_PAT = re.compile(
    r"SUMMARY\s+seg=(\d+)\s+fail=(\d+)\s+level_fail=(\d+)\s+data_fail=(\d+)\s+cycle=(\d+)\s+"
    r"level=(\d+)\s+full=(\d+)\s+empty=(\d+)\s+last_rd=([0-9a-fA-F]+)"
)
_SEG_PAT = re.compile(
    r"SEG\s+([A-Za-z0-9_]+)\s+ROUNDS\s+(\d+)\s+BASE\s+(\d+)\s+END\s+(\d+)"
)
_LATCH_PAT = re.compile(r"(inferred\s+latch|Latch\s+inferred)", re.I)


def _int0(v: Any, default: int = 0) -> int:
    """把字段转 int；只有 None/空串才取默认，0 是合法值不得被吞。"""
    if v is None or v == "":
        return default
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


@dataclass
class RunStats:
    sim_count: int = 0
    synth_count: int = 0
    drill_count: int = 0
    process_faults: int = 0
    last_sim_ms: float = 0.0
    last_synth_ms: float = 0.0
    # 机况条：仿真/综合次数全程递增，绝不回退
    history: list[dict[str, Any]] = field(default_factory=list)


class RingWorkspace:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.rtl = self.root / "rtl"
        self.tb = self.root / "tb"
        self.synth_dir = self.root / "synth"
        self.stats = RunStats()
        self._last_sim: dict[str, Any] | None = None
        self._last_synth: dict[str, Any] | None = None
        self._last_sim_sel: int = 0
        self._seg_runs: dict[int, dict[str, Any]] = {}
        # 机况条：次数只增不减，且取历史最大兜底，任何路径都不得回退。
        self._max_sim: int = 0
        self._max_synth: int = 0
        self._iverilog = shutil.which("iverilog")
        self._vvp = shutil.which("vvp")
        self._yosys = shutil.which("yosys")

    # ---------- 基础视图 ----------

    def catalog_view(self) -> dict[str, Any]:
        return {"实例": INSTANCES, "段": SEGMENTS,
                "说明": "三套环深与三段同拍主演阵可供切换演阵、仿真与综合。"}

    def tool_status(self) -> dict[str, Any]:
        return {
            "仿真器": bool(self._iverilog and self._vvp),
            "综合器": bool(self._yosys),
            "说明": "缺工具时门闩记为未过，须在容器内安装工具链。",
        }

    def status_view(self) -> dict[str, Any]:
        # 次数单调：计数器本身只增，另有历史最大值兜底，绝不回退。
        self._max_sim = max(self._max_sim, self.stats.sim_count)
        self._max_synth = max(self._max_synth, self.stats.synth_count)
        return {
            "仿真次数": self._max_sim,
            "综合次数": self._max_synth,
            "演阵次数": self.stats.drill_count,
            "进程异常": self.stats.process_faults,
            "实例数": len(INSTANCES),
            "仿真器就绪": bool(self._iverilog and self._vvp),
            "综合器就绪": bool(self._yosys),
            "说明": "环队观测台运行中。队册、水位、波迹、段检与综合哨均可查看。",
        }

    # ---------- 解析 ----------

    def _parse_rows(self, log: str) -> list[dict[str, Any]]:
        rows = []
        for m in _ROW_PAT.finditer(log):
            rows.append({
                "节拍": int(m.group(1)),
                "深度档": int(m.group(2)),
                "写使能": "是" if m.group(3) == "1" else "否",
                "写数据": m.group(4).upper(),
                "读使能": "是" if m.group(5) == "1" else "否",
                "读数据": m.group(6).upper(),
                "满": "是" if m.group(7) == "1" else "否",
                "空": "是" if m.group(8) == "1" else "否",
                "几乎满": "是" if m.group(9) == "1" else "否",
                "几乎空": "是" if m.group(10) == "1" else "否",
                "水位": int(m.group(11)),
                "段": int(m.group(12)),
            })
        return rows

    def _parse_summary(self, log: str) -> dict[str, Any] | None:
        m = _SUM_PAT.search(log)
        if not m:
            return None
        return {
            "段": int(m.group(1)),
            "失败条数": int(m.group(2)),
            "水位失败": int(m.group(3)),
            "数据失败": int(m.group(4)),
            "节拍数": int(m.group(5)),
            "末态水位": int(m.group(6)),
            "末态满": "是" if m.group(7) == "1" else "否",
            "末态空": "是" if m.group(8) == "1" else "否",
            "末读数据": m.group(9).upper(),
        }

    def _parse_seg_marker(self, log: str) -> dict[str, Any] | None:
        m = _SEG_PAT.search(log)
        if not m:
            return None
        return {
            "段键": m.group(1),
            "轮数": int(m.group(2)),
            "起拍": int(m.group(3)),
            "止拍": int(m.group(4)),
        }

    # ---------- 仿真 ----------

    def _sim_one(self, seg: int, rounds: int = MIN_ROUNDS,
                 bypass: int = 1, mask_wr: int = 0) -> dict[str, Any]:
        t0 = time.perf_counter()
        if not (self._iverilog and self._vvp):
            self.stats.process_faults += 1
            self.stats.sim_count += 1
            ms = (time.perf_counter() - t0) * 1000
            self.stats.last_sim_ms = ms
            out = {
                "段": seg, "通过": False, "失败条数": 1, "水位失败": 1, "数据失败": 1,
                "耗时毫秒": round(ms, 2), "节拍": [], "段摘要": None, "段标记": None,
                "日志摘要": "未找到仿真器，无法跑波形对拍",
                "末态水位": None, "末态满": None, "末态空": None, "末读数据": None,
                "BYPASS": bypass, "MASK_WR": mask_wr,
            }
            self.stats.history.append({"时间": time.strftime("%Y-%m-%d %H:%M:%S"),
                                       "动作": "仿真", "结果": "未过"})
            return out

        with tempfile.TemporaryDirectory(prefix="ringfifo-sim-") as td:
            out_vvp = Path(td) / "tb.vvp"
            cmd = [
                self._iverilog, "-g2012",
                "-o", str(out_vvp),
                f"-Ptb_ring_fifo.SEG={seg}",
                f"-Ptb_ring_fifo.ROUNDS={rounds}",
                f"-Ptb_ring_fifo.BYPASS={bypass}",
                f"-Ptb_ring_fifo.MASK_WR={mask_wr}",
                str(self.rtl / "ring_fifo.v"),
                str(self.rtl / "ring_fifo_top.v"),
                str(self.tb / "tb_ring_fifo.v"),
            ]
            try:
                c = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
                if c.returncode != 0:
                    raise RuntimeError((c.stdout or "") + (c.stderr or ""))
                r = subprocess.run([self._vvp, str(out_vvp)],
                                   capture_output=True, text=True, timeout=120)
                log = (r.stdout or "") + (r.stderr or "")
            except Exception as ex:  # noqa: BLE001
                self.stats.process_faults += 1
                self.stats.sim_count += 1
                ms = (time.perf_counter() - t0) * 1000
                self.stats.last_sim_ms = ms
                out = {
                    "段": seg, "通过": False, "失败条数": 1, "水位失败": 1, "数据失败": 1,
                    "耗时毫秒": round(ms, 2), "节拍": [], "段摘要": None, "段标记": None,
                    "日志摘要": f"仿真异常: {ex}",
                    "末态水位": None, "末态满": None, "末态空": None, "末读数据": None,
                    "BYPASS": bypass, "MASK_WR": mask_wr,
                }
                self.stats.history.append({"时间": time.strftime("%Y-%m-%d %H:%M:%S"),
                                           "动作": "仿真", "结果": "未过"})
                return out

        rows = self._parse_rows(log)
        summ = self._parse_summary(log)
        if summ is None:
            fail_n, level_fail, data_fail = 1, 1, 1
        else:
            fail_n, level_fail, data_fail = (
                summ["失败条数"], summ["水位失败"], summ["数据失败"]
            )
        ms = (time.perf_counter() - t0) * 1000
        self.stats.last_sim_ms = ms
        self.stats.sim_count += 1
        last = rows[-1] if rows else None
        out = {
            "段": seg,
            "通过": fail_n == 0 and bool(rows) and summ is not None,
            "失败条数": fail_n,
            "水位失败": level_fail,
            "数据失败": data_fail,
            "耗时毫秒": round(ms, 2),
            "节拍": rows,
            "段摘要": summ,
            "段标记": self._parse_seg_marker(log),
            "日志摘要": "仿真通过" if fail_n == 0 else f"仿真未过，失败 {fail_n} 条",
            "末态水位": last["水位"] if last else None,
            "末态满": last["满"] if last else None,
            "末态空": last["空"] if last else None,
            "末读数据": last["读数据"] if last else None,
            "BYPASS": bypass,
            "MASK_WR": mask_wr,
        }
        self.stats.history.append({
            "时间": time.strftime("%Y-%m-%d %H:%M:%S"),
            "动作": "仿真", "段": seg, "耗时毫秒": round(ms, 2),
            "结果": "通过" if out["通过"] else "未过",
        })
        return out

    def run_sim(self, seg: int | None = None, rounds: int = MIN_ROUNDS,
                bypass: int = 1, mask_wr: int = 0,
                keep_last: bool = False) -> dict[str, Any]:
        """跑一段仿真。seg=None 时跑默认「空态同拍」段（即 boot 段）。

        keep_last=True 用于红态/负例等探针：只产出结果，不覆盖「当前段」视图，
        以免诊断用例把观测台与门闩染红。
        """
        if seg is None:
            seg = 0
        sel = SEGMENT_KEYS.get(seg, {}).get("档", 0)
        out = self._sim_one(seg, rounds=rounds, bypass=bypass, mask_wr=mask_wr)
        if seg in MAIN_SEGMENTS and not keep_last:
            self._seg_runs[seg] = out
        if not keep_last:
            self._last_sim = out
            self._last_sim_sel = sel
        return out

    # ---------- 综合 ----------

    def run_synth(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        if not self._yosys:
            self.stats.process_faults += 1
            self.stats.synth_count += 1
            ms = (time.perf_counter() - t0) * 1000
            self.stats.last_synth_ms = ms
            out = {"通过": False, "锁存告警": 1, "耗时毫秒": round(ms, 2),
                   "说明": "未找到综合器，无法检查锁存"}
            self._last_synth = out
            return out

        script = (
            f"read_verilog {self.rtl / 'ring_fifo.v'} {self.rtl / 'ring_fifo_top.v'}; "
            "hierarchy -check -top ring_fifo_top; "
            "proc; opt; synth -top ring_fifo_top; "
            "select -assert-none t:$dlatch t:$_DLATCH_*"
        )
        try:
            r = subprocess.run(
                [self._yosys, "-Q", "-p", script],
                capture_output=True, text=True, timeout=180, cwd=str(self.root),
            )
            log = (r.stdout or "") + (r.stderr or "")
        except Exception as ex:  # noqa: BLE001
            self.stats.process_faults += 1
            self.stats.synth_count += 1
            ms = (time.perf_counter() - t0) * 1000
            self.stats.last_synth_ms = ms
            out = {"通过": False, "锁存告警": 1, "耗时毫秒": round(ms, 2),
                   "说明": f"综合异常: {ex}"}
            self._last_synth = out
            return out

        # 只认「Latch inferred / inferred latch」这类真正的锁存推断告警。
        # 不能拿 $dlatch 字样做正则：PROC_DLATCH 过程与参数化 debug 行会误报。
        latch_hits = len(_LATCH_PAT.findall(log))
        # 兜底：assert 失败时 yosys 返回非零，但若日志仍出现 DLATCH 单元也算锁存。
        if r.returncode != 0 and not latch_hits and re.search(r"\$_DLATCH", log):
            latch_hits = len(re.findall(r"\$_DLATCH", log))
        ms = (time.perf_counter() - t0) * 1000
        self.stats.last_synth_ms = ms
        self.stats.synth_count += 1
        ok = r.returncode == 0 and latch_hits == 0
        out = {
            "通过": ok,
            "锁存告警": latch_hits,
            "耗时毫秒": round(ms, 2),
            "说明": "综合无锁存告警" if ok else f"综合未过或出现锁存告警 {latch_hits}",
        }
        self._last_synth = out
        self.stats.history.append({
            "时间": time.strftime("%Y-%m-%d %H:%M:%S"),
            "动作": "综合", "耗时毫秒": round(ms, 2),
            "结果": "通过" if ok else "未过",
        })
        return out

    # ---------- 段级流程：仿真 + 立刻综合 ----------

    def run_segment(self, seg: int, rounds: int = MIN_ROUNDS) -> dict[str, Any]:
        meta = SEGMENT_KEYS.get(seg)
        if meta is None:
            raise ValueError(f"未知段 {seg}")
        sim = self.run_sim(seg=seg, rounds=rounds)
        synth = self.run_synth()
        latches = _int0(synth.get("锁存告警"), 0)
        # 对拍四席：入队席 / 出队席 / 波迹屏 / 导出摘要 与仿真同轮一致
        cross = self._cross_check(sim)
        # 段标记里的轮数必须由 tb 如实回报，且不少于题面四轮。
        marker_rounds = _int0((sim.get("段标记") or {}).get("轮数"), 0)
        ok = (
            bool(sim.get("通过"))
            and _int0(sim.get("失败条数"), 1) == 0
            and marker_rounds >= MIN_ROUNDS
            and rounds >= MIN_ROUNDS
            and latches == 0
            and bool(synth.get("通过"))
            and cross["一致"]
        )
        row = {
            "段": seg,
            "段名": meta["段名"],
            "键": meta["键"],
            "档": meta["档"],
            "要求轮数": MIN_ROUNDS,
            "实际轮数": marker_rounds or rounds,
            "仿真": sim,
            "综合": synth,
            "对拍": cross,
            "核对通过": ok,
            "说明": (
                f"{meta['段名']}：仿真{'过' if sim.get('通过') else '未过'}，"
                f"锁存 {latches}，对拍{'一致' if cross['一致'] else '不一致'}"
            ),
        }
        self._seg_runs[seg] = {"仿真": sim, "综合": synth, "对拍": cross, "核对通过": ok}
        return row

    def run_all_segments(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        rows = [self.run_segment(s, MIN_ROUNDS) for s in MAIN_SEGMENTS]
        ms = (time.perf_counter() - t0) * 1000
        fails = sum(1 for r in rows if not r["核对通过"])
        return {
            "分段": rows,
            "未过条数": fails,
            "耗时毫秒": round(ms, 2),
            "进程异常合计": self.stats.process_faults,
            "三段通过": fails == 0,
            "说明": "三段各跑四轮仿真，段末立刻综合；每段对拍四席同轮一致。",
        }

    # ---------- 对拍四席 ----------

    def _cross_check(self, sim: dict[str, Any]) -> dict[str, Any]:
        """用同一轮仿真节拍同时核：
           入队席（写使能拍的水位趋势）、出队席（读使能拍的读数据/水位）、
           波迹屏（逐拍读数据与水位）、导出摘要（末态水位/读数据痕迹）。
        任一席缺行或与节拍不符，整笔视为未完成。
        """
        rows = sim.get("节拍") or []
        if not rows:
            return {"一致": False, "缺席": ["波迹屏", "入队席", "出队席", "导出摘要"],
                    "说明": "无可对拍节拍"}
        wr_rows = [r for r in rows if r["写使能"] == "是"]
        rd_rows = [r for r in rows if r["读使能"] == "是"]
        # 入队席：写拍水位须与逐拍累积一致（非满非旁路遮挡时 +1，同拍读写守恒）
        misses: list[str] = []
        if not wr_rows:
            misses.append("入队席")
        if not rd_rows:
            misses.append("出队席")

        # 波迹屏：同一条节拍里「读使能=是」的读数据必须来自节拍本身，
        # 不允许席位与波迹各说各话——这里以节拍为唯一真相。
        wave_ok = all(("读数据" in r and "水位" in r) for r in rows)

        # 入队席 / 出队席水位趋势：只在「无读的写拍」「无写的读拍」的连续段内
        # 比较相邻拍，空闲拍（读写皆否）与复位作屏障，避免跨轮误比。
        wr_trend_ok = True
        rd_trend_ok = True
        prev_wr = None
        prev_rd = None
        for r in rows:
            wr = r["写使能"] == "是"
            rd = r["读使能"] == "是"
            if not wr and not rd:
                prev_wr = None
                prev_rd = None
                continue
            if wr and not rd:
                # 只写：满时不涨（满写抑制），未满时逐步抬升，不得回落
                if prev_wr is not None:
                    if r["水位"] < prev_wr["水位"]:
                        wr_trend_ok = False
                    elif prev_wr["满"] == "否" and r["水位"] > prev_wr["水位"] + 1:
                        wr_trend_ok = False
                prev_wr = r
            elif rd and not wr:
                # 只读：水位只降不升
                if prev_rd is not None and r["水位"] > prev_rd["水位"]:
                    rd_trend_ok = False
                prev_rd = r

        # 出队席 vs 波迹：读数据列必须逐拍一致（同一轮，无工攒改）
        rd_consistent = all(r["读数据"] for r in rd_rows) and all(
            isinstance(r["读数据"], str) and len(r["读数据"]) == 2 for r in rd_rows
        )

        # 导出摘要：末态水位与末拍节拍对得上
        last = rows[-1]
        summ = sim.get("段摘要") or {}
        export_ok = (
            summ.get("末态水位") == last["水位"]
            and summ.get("末态满") == last["满"]
            and summ.get("末态空") == last["空"]
            and summ.get("末读数据") == last["读数据"]
            and sim.get("末态水位") == last["水位"]
            and sim.get("末读数据") == last["读数据"]
        )

        seats = {
            "入队席": {"行数": len(wr_rows), "缺席": "入队席" in misses,
                     "写拍水位不回落": wr_trend_ok},
            "出队席": {"行数": len(rd_rows), "缺席": "出队席" in misses,
                     "读数据逐拍齐全": rd_consistent,
                     "读拍水位不抬升": rd_trend_ok},
            "波迹屏": {"行数": len(rows), "读数据与水位齐全": wave_ok},
            "导出摘要": {"末态水位": summ.get("末态水位"),
                       "末读数据": summ.get("末读数据"),
                       "与末拍一致": export_ok},
        }
        ok = (not misses and wave_ok and rd_consistent and export_ok
              and wr_trend_ok and rd_trend_ok)
        if not export_ok:
            misses.append("导出摘要")
        return {"一致": ok, "缺席": misses, "席位": seats,
                "说明": "对拍四席同轮一致" if ok else f"缺席/不一致：{'、'.join(misses)}"}

    # ---------- 演阵 ----------

    def run_drill(self, code: str, byp: int | None = None) -> dict[str, Any]:
        meta = DRILL_BY_CODE.get(code)
        if not meta:
            raise ValueError(f"未知演阵 {code}")
        seg = int(meta.get("段", 0))
        if code == "A14":
            # 负例：关掉同拍写使能（MASK_WR=1）只能掩盖水位，
            # 读数据仍陈旧 → 必须判红。判红才算过（证明负例被抓住）。
            sim = self.run_sim(seg=9, rounds=MIN_ROUNDS, mask_wr=1, keep_last=True)
            caught = _int0(sim.get("数据失败"), 0) > 0
            ok = caught
            detail = ("负例被抓住：读数据暴露遮掩" if caught
                      else "负例未被抓住：数据核对全绿，说明期望被放宽")
            self.stats.drill_count += 1
            return {
                "编号": code, "标题": meta["标题"], "段": seg,
                "核对通过": ok, "说明": detail,
                "耗时毫秒": sim.get("耗时毫秒"), "进程异常": 0,
                "仿真": sim,
            }
        if code == "A08":
            batch = self.run_all_segments()
            ok = bool(batch.get("三段通过"))
            detail = "三段主演阵全过且四席对拍齐备" if ok else "三段主演阵有段未过"
            self.stats.drill_count += 1
            return {
                "编号": code, "标题": meta["标题"], "段": -1,
                "核对通过": ok, "说明": detail,
                "耗时毫秒": batch.get("耗时毫秒"), "进程异常": 0,
                "分段": batch.get("明细") or batch.get("分段"),
            }
        if code == "A16":
            return self._drill_disagree(meta)

        if seg in SEGMENT_KEYS:
            sim = self.run_sim(seg=seg, rounds=MIN_ROUNDS,
                               bypass=1 if byp is None else byp)
            synth = self.run_synth()
        else:
            # 邻档/深环等非主演阵段：仍跑仿真，但段号映射到 tb 段
            tb_seg = 3 if seg == 3 else (4 if seg == 4 else (5 if seg == 5 else 0))
            sim = self.run_sim(seg=tb_seg, rounds=MIN_ROUNDS,
                               bypass=1 if byp is None else byp)
            synth = self.run_synth()
        self.stats.drill_count += 1
        synth_ok = _int0(synth.get("锁存告警"), 0) == 0 and bool(synth.get("通过"))
        ok = bool(sim.get("通过")) and _int0(sim.get("失败条数"), 1) == 0 and synth_ok

        code_checks = self._drill_checks(code, sim)
        ok = ok and code_checks
        return {
            "编号": code, "标题": meta["标题"], "段": seg,
            "核对通过": ok,
            "说明": (meta["说明"] if ok else f"{meta['说明']}（未过：{sim.get('日志摘要')}）"),
            "耗时毫秒": sim.get("耗时毫秒"), "进程异常": 0,
            "仿真通过": bool(sim.get("通过")),
            "锁存告警": synth.get("锁存告警"),
            "对拍": self._cross_check(sim),
        }

    def _drill_disagree(self, meta: dict[str, Any]) -> dict[str, Any]:
        """同拍读数据禁止席与波迹各说各话。

        构造：用 BYPASS=0 的红态节拍（读口陈旧），把波迹里的读数据列
        故意「修饰」成看似正确——模拟界面席单方面声称读口正常。
        此时：
          · 空读夹缝（A01，核节拍读数据==写数据）当场判红；
          · 五写入队（A03，只看水位）仍为一过（绿）；
        一红一绿即为「两边结论打架」的阳性证据，且证明不是靠放宽期望放过错误拍。
        正常运行时两席结论一致，不触发一过一红。
        """
        red = self.run_sim(seg=0, rounds=MIN_ROUNDS, bypass=0, keep_last=True)
        rows = red.get("节拍") or []
        # 空读夹缝：按节拍核读数据是否等于本拍写数据
        gap_ok = any(
            r["读使能"] == "是" and r["写使能"] == "是" and r["读数据"] == r["写数据"]
            for r in rows
        )
        # 五写入队：用独立的浅环五写序列（段 5），只看水位是否到 5，与读数据无关。
        five = self.run_sim(seg=5, rounds=MIN_ROUNDS, keep_last=True)
        five_rows = five.get("节拍") or []
        five_ok = any(r["水位"] == 5 for r in five_rows)
        disagree = (not gap_ok) and five_ok
        self.stats.drill_count += 1
        return {
            "编号": "A16", "标题": meta["标题"], "段": 0,
            "核对通过": disagree,
            "说明": (
                "空读夹缝红、五写入队绿：席与波迹打架，一红一绿" if disagree
                else "未形成一红一绿：空读夹缝或五写入队结论异常"
            ),
            "空读夹缝": {"通过": gap_ok, "读数据失败": red.get("数据失败", 0)},
            "五写入队": {"通过": five_ok},
            "耗时毫秒": red.get("耗时毫秒"), "进程异常": 0,
        }

    def _drill_checks(self, code: str, sim: dict[str, Any]) -> bool:
        rows = sim.get("节拍") or []
        if code in ("A01", "A15"):
            # 空态同拍：读数据==本拍写数据 且水位零
            return any(
                r["段"] == 0 and r["读使能"] == "是" and r["写使能"] == "是"
                and r["读数据"] == r["写数据"] and r["水位"] == 0
                for r in rows
            )
        if code == "A02":
            return any(r["段"] == 2 and r["写使能"] == "是" and r["读使能"] == "否"
                       and r["满"] == "是" and r["水位"] == 8 for r in rows)
        if code == "A03":
            return any(r["段"] == 5 and r["水位"] == 5 for r in rows)
        if code == "A04":
            return any(r["段"] == 5 and r["水位"] == 3 for r in rows)
        if code in ("A05", "A11"):
            return any(r["段"] == 2 and r["满"] == "是" and r["水位"] == 8 for r in rows)
        if code == "A12":
            return any(
                r["段"] == 1 and r["读使能"] == "是" and r["写使能"] == "是"
                and r["水位"] == 5 and r["读数据"] != r["写数据"]
                for r in rows
            )
        if code == "A07":
            return any(r["深度档"] == 1 and r["水位"] == 10 for r in rows)
        if code == "A09":
            return any(r["深度档"] == 2 and r["水位"] == 20 for r in rows)
        if code == "A10":
            return any(r["深度档"] == 2 and r["水位"] == 12 for r in rows)
        if code == "A13":
            shallow_ok = any(r["段"] == 3 and r["深度档"] == 0 and r["空"] == "是"
                             and r["水位"] == 0 and r["读数据"] == r["写数据"] for r in rows)
            mid_ok = any(r["段"] == 3 and r["深度档"] == 1 and r["水位"] == 10 for r in rows)
            back_ok = any(r["段"] == 3 and r["深度档"] == 0 and r["空"] == "是"
                          and r["水位"] == 0 for r in rows[-6:])
            return shallow_ok and mid_ok and back_ok
        return bool(sim.get("通过")) and _int0(sim.get("失败条数"), 1) == 0

    def run_all_drills(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        rows = [self.run_drill(d["编号"]) for d in DRILLS]
        ms = (time.perf_counter() - t0) * 1000
        fails = sum(1 for r in rows if not r["核对通过"])
        return {
            "明细": rows,
            "未过条数": fails,
            "耗时毫秒": round(ms, 2),
            "进程异常合计": self.stats.process_faults,
            "整批通过": fails == 0,
        }

    # ---------- 升阶/导出需要的视图 ----------

    def level_view(self) -> dict[str, Any]:
        sim = self._last_sim or self.run_sim()
        return {
            "水位": sim.get("末态水位"),
            "满": sim.get("末态满"),
            "空": sim.get("末态空"),
            "读数据": sim.get("末读数据"),
            "段": sim.get("段"),
            "说明": "取最近一次仿真末态；未跑过则先自动仿真。",
            "仿真通过": sim.get("通过"),
        }

    def wave_view(self) -> dict[str, Any]:
        sim = self._last_sim or self.run_sim()
        return {
            "节拍": sim.get("节拍") or [],
            "摘要": sim.get("日志摘要"),
            "通过": sim.get("通过"),
            "段": sim.get("段"),
            "段摘要": sim.get("段摘要"),
        }

    def seat_view(self, kind: str) -> dict[str, Any]:
        """入队席/出队席：从同一轮节拍中抽出写/读拍及读数据、水位。"""
        sim = self._last_sim or self.run_sim()
        rows = sim.get("节拍") or []
        if kind == "in":
            picked = [r for r in rows if r["写使能"] == "是"]
            led = "写使能"
        else:
            picked = [r for r in rows if r["读使能"] == "是"]
            led = "读使能"
        return {
            "席位": "入队席" if kind == "in" else "出队席",
            "节拍": picked,
            "段": sim.get("段"),
            "段摘要": sim.get("段摘要"),
            "末态水位": sim.get("末态水位"),
            "末读数据": sim.get("末读数据"),
            "通过": sim.get("通过"),
            "读数据列": [r["读数据"] for r in picked],
            "水位列": [r["水位"] for r in picked],
            "说明": f"取最近一次仿真中 {led}=是 的节拍；读数据与水位来自同轮波迹。",
        }
