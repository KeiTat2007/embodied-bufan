"""一次搭建的状态（build.json）和 Python 强制的规则。

每个目标积木（布局里的编号）的状态：

    pending        还没抓
    holding        已经抓在手里，等着放
    placed         放好了，等复检
    verified       复检 PASS
    verify_failed  复检 FAIL：依赖它的积木都不能再放
    failed         抓了 pick.max_attempts 次都没成，或者放置失败后积木下落不明

规则（违反就拒绝，不靠模型自觉）：
- 结果未知不重发：任何一步结果未知（超时、崩溃）就把整个搭建锁住（blocked），
  只能看状态（status）和由人核实后解锁（resolve）。
- 一次只做一件事：有动作做到一半（action）时，只能继续它，或者收手（retreat）。
- 手里有东西时不能再抓；不能放手里没有的积木。
- 先复检再继续：有放好但还没复检的积木时，不能开始抓下一块。
- 支撑先行：一块积木的支撑块都 PASS 了才能抓它。
- 顺序安全：按已经放好的积木算，现在放它会不会被挡住、手指能不能伸进去、搭到一半稳不稳。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from . import store
from .layout import Layout
from .structure import Structure

BUILD_FORMAT = "team-build/1"
STATUSES = ("pending", "holding", "placed", "verified", "verify_failed", "failed")
PRESENT = ("placed", "verified", "verify_failed")      # 已经在结构上的


class RuleError(Exception):
    """违反规则，命令被拒绝。message 是给人和模型看的中文说明。"""

    def __init__(self, message: str, code: str = "REFUSED", **detail: Any):
        self.code = code
        self.detail = detail
        super().__init__(message)


class Build:
    """build.json 的内容，加上规则检查。不做任何 I/O。"""

    def __init__(self, data: Dict[str, Any]):
        if data.get("format") != BUILD_FORMAT:
            raise store.StoreError(f"不是 {BUILD_FORMAT} 格式的搭建记录")
        self.d = data

    # ---------- 基本属性 ----------
    @property
    def mode(self) -> str:
        return self.d["mode"]

    @property
    def targets(self) -> Dict[str, Dict[str, Any]]:
        return self.d["targets"]

    @property
    def order(self) -> List[str]:
        return self.d["plan"]["order"]

    @property
    def holding(self) -> Optional[Dict[str, Any]]:
        return self.d.get("holding")

    @property
    def allow_rotate(self) -> bool:
        """这次搭建的入口能不能转腕放置。harness 不能（一直是 False）；fastbuild 打开搭建时按 yaw.mode 写进
        build.json 的 yaw_place 字段（它有 place_with_yaw，见 fastbuild/yawplace.py）。"""
        return bool(self.d.get("yaw_place"))

    @property
    def action(self) -> Optional[Dict[str, Any]]:
        return self.d.get("action")

    @property
    def blocked(self) -> Optional[Dict[str, Any]]:
        return self.d.get("blocked")

    def target(self, tid: str) -> Dict[str, Any]:
        t = self.targets.get(tid)
        if t is None:
            raise RuleError(f"布局里没有 {tid}。有的编号：{', '.join(self.order)}", "NO_SUCH_TARGET")
        return t

    def ids_with(self, *statuses: str) -> List[str]:
        return [i for i in self.order if self.targets[i]["status"] in statuses]

    # ---------- 规则 ----------
    def require_not_blocked(self) -> None:
        b = self.blocked
        if b:
            raise RuleError(f"搭建被锁住了：{b['reason']}。只能先运行 status 看情况，"
                            f"由 B 到现场核实后运行 resolve 解锁。不要重发刚才的动作。", "BLOCKED")

    def require_no_action(self, allow_kind: Optional[str] = None, allow_target: Optional[str] = None) -> None:
        a = self.action
        if not a:
            return
        if a["kind"] == allow_kind and a["target"] == allow_target:
            return
        raise RuleError(f"{a['kind']} {a['target']} 还做到一半（阶段 {a['stage']}）。"
                        f"先把它做完，或者运行 retreat 收手放弃。", "ACTION_IN_PROGRESS",
                        action=dict(a))

    def structure_codes(self, structure: Structure, tid: str) -> List[str]:
        present = self.ids_with(*PRESENT)
        return structure.placement_codes(tid, present)

    def check_pickable(self, tid: str, structure: Structure, max_attempts: int) -> None:
        self.require_not_blocked()
        self.require_no_action()
        t = self.target(tid)
        if self.holding:
            raise RuleError(f"手里已经拿着 {self.holding['target']}，先放下它（place {self.holding['target']}）。",
                            "HOLDING")
        if t["status"] != "pending":
            raise RuleError(f"{tid} 的状态是 {t['status']}，不能再抓。", "BAD_STATUS", status=t["status"])
        if t["attempts"] >= max_attempts:
            raise RuleError(f"{tid} 已经抓了 {t['attempts']} 次（上限 {max_attempts}），不再自动重试，交给人处理。",
                            "TOO_MANY_ATTEMPTS")
        if t["rotate"] and not self.allow_rotate:
            raise RuleError(f"{tid} 要转 {t['yaw_equiv_deg']:g}°，这个入口不能转腕放置（harness 没有 place_with_yaw，用 fastbuild），抓起来也放不了，"
                            f"所以不抓。可以改布局把角度改到 ±{t['yaw_ignore_deg']:g}° 以内。", "ROTATION_NOT_SUPPORTED")
        unverified = self.ids_with("placed")
        if unverified:
            raise RuleError(f"{', '.join(unverified)} 放好了还没复检，先运行 verify。", "VERIFY_FIRST",
                            ids=unverified)
        bad = [s for s in t["supports"] if self.targets[s]["status"] != "verified"]
        if bad:
            desc = "、".join(f"{s}（{self.targets[s]['status']}）" for s in bad)
            raise RuleError(f"{tid} 的支撑块 {desc} 还没有复检 PASS，不能抓它（支撑先行）。", "SUPPORT_NOT_VERIFIED",
                            supports=bad)
        codes = self.structure_codes(structure, tid)
        if codes:
            raise RuleError(f"按已经放好的积木，现在放 {tid} 不行：{', '.join(codes)}。"
                            f"先放别的（status 里有可以放的编号）。", "ORDER", codes=codes)

    def check_placeable(self, tid: str, structure: Structure) -> None:
        self.require_not_blocked()
        self.require_no_action(allow_kind="place", allow_target=tid)
        t = self.target(tid)
        h = self.holding
        if not h:
            raise RuleError(f"手里没有积木，先 pick {tid}。", "NOT_HOLDING")
        if h["target"] != tid:
            raise RuleError(f"手里拿的是给 {h['target']} 的积木，不是 {tid}。", "HOLDING_OTHER")
        if t["world"] is None or t["z_base_m"] is None:
            raise RuleError(f"{tid} 没有世界坐标或下方顶面高度（底板没标定或缺桌面高度），不能放。", "NO_WORLD")
        if t["rotate"] and not self.allow_rotate:
            raise RuleError(f"{tid} 要转 {t['yaw_equiv_deg']:g}°，这个入口不能转腕放置（harness 没有 place_with_yaw，用 fastbuild），不能放。"
                            f"可以改布局把角度改到 ±{t['yaw_ignore_deg']:g}° 以内。", "ROTATION_NOT_SUPPORTED")
        bad = [s for s in t["supports"] if self.targets[s]["status"] != "verified"]
        if bad:
            raise RuleError(f"{tid} 的支撑块 {', '.join(bad)} 还没有复检 PASS，不能放（支撑先行）。",
                            "SUPPORT_NOT_VERIFIED", supports=bad)
        codes = self.structure_codes(structure, tid)
        if codes:
            raise RuleError(f"按已经放好的积木，现在放 {tid} 不行：{', '.join(codes)}。", "ORDER", codes=codes)

    def next_pickable(self, structure: Structure, max_attempts: int) -> List[str]:
        out = []
        for tid in self.order:
            try:
                self.check_pickable(tid, structure, max_attempts)
            except RuleError:
                continue
            out.append(tid)
        return out

    def dependents(self, tid: str) -> List[str]:
        """直接或间接压在 tid 上的积木。"""
        out: List[str] = []
        frontier = [tid]
        while frontier:
            cur = frontier.pop()
            for i in self.order:
                if cur in self.targets[i]["supports"] and i not in out:
                    out.append(i)
                    frontier.append(i)
        return out


def make_build(build_id: str, mode: str, layout: Layout, layout_path: str, layout_sha256: str,
               plan: Dict[str, Any], config_overrides: Dict[str, Any], board: Optional[Dict[str, Any]],
               official: Dict[str, Any], sim: Optional[Dict[str, Any]], yaw_ignore_deg: float) -> Dict[str, Any]:
    targets: Dict[str, Dict[str, Any]] = {}
    for s in plan["steps"]:
        targets[s["id"]] = {
            "order": s["order"], "color": s["color"], "layer": s["layer"], "supports": list(s["supports"]),
            "center": s["center"], "yaw_deg": s["yaw_deg"], "yaw_equiv_deg": s["yaw_equiv_deg"],
            "rotate": bool(s["rotate"]), "yaw_ignore_deg": yaw_ignore_deg, "kinds": s["kinds"],
            "world": s["world"], "z_base_m": s["z_base_m"],
            "status": "pending", "attempts": 0, "source": None, "placed": None, "verify": None,
        }
    return {
        "format": BUILD_FORMAT,
        "build_id": build_id,
        "mode": mode,
        "created_at": store.now_text(),
        "layout": {"path": layout_path, "sha256": layout_sha256, "name": layout.name, "format": layout.format},
        "config_overrides": config_overrides,
        "board": board,
        "plan": {"ok": plan["ok"], "ready_for_robot": plan["ready_for_robot"],
                 "blocking_unknowns": plan["blocking_unknowns"], "order": plan["order"]["ids"],
                 "order_source": plan["order"]["source"], "needs": plan["layout"]["needs"],
                 "issues": plan["issues"]},
        "targets": targets,
        "holding": None,
        "action": None,
        "blocked": None,
        "official": official,
        "sim": sim,
        "observation": None,
        "used_sources": [],
        "counters": {"events": 0},
    }


@dataclass
class Session:
    """打开一次搭建：拿锁、读 build.json；save() 原子写回；event() 追加流水。"""
    build_dir: Path
    build: Build
    lock: store.BuildLock
    command: str
    extra_locks: List[store.BuildLock] = field(default_factory=list)

    @classmethod
    def open(cls, command: str, build_id: Optional[str] = None, root: Optional[Path] = None) -> "Session":
        r = root or store.run_root()
        bid = build_id or store.current_build_id(r)
        if not bid:
            raise store.StoreError(f"还没有开始搭建（{r / store.CURRENT_FILE} 不存在）。先运行 start <布局>。")
        bdir = r / bid
        if not (bdir / "build.json").is_file():
            raise store.StoreError(f"找不到搭建记录 {bdir / 'build.json'}")
        lock = store.BuildLock(bdir)
        lock.acquire(command)
        try:
            build = Build(store.read_json(bdir / "build.json"))
        except Exception:
            lock.release()
            raise
        s = cls(bdir, build, lock, command)
        return s

    def save(self) -> None:
        store.write_json_atomic(self.build_dir / "build.json", self.build.d)

    def event(self, kind: str, **data: Any) -> None:
        self.build.d["counters"]["events"] = self.build.d["counters"].get("events", 0) + 1
        store.append_jsonl(self.build_dir / "events.jsonl",
                           {"at": store.now_text(), "command": self.command, "kind": kind, **data})

    def add_lock(self, lock: store.BuildLock) -> None:
        """再拿一把锁（比如机器人锁），close 时一起放。拿不到抛 StoreError。"""
        lock.acquire(self.command)
        self.extra_locks.append(lock)

    def close(self) -> None:
        for lk in reversed(self.extra_locks):
            lk.release()
        self.extra_locks = []
        self.lock.release()

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


def recent_events(build_dir: Path, n: int = 10) -> List[Dict[str, Any]]:
    import json
    p = build_dir / "events.jsonl"
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines[-n:]:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def short_list(xs: Sequence[str]) -> str:
    return "、".join(xs) if xs else "无"
