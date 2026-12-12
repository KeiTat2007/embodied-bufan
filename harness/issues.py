"""检查结果里的一条问题。

severity（严重程度）：
- error：不能执行，必须先改布局或输入。
- warn：能执行，但有风险，人要看一眼。
- unknown：缺实测数据，这项检查没法做。不是"通过"。
- info：说明性信息。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

SEVERITIES = ("error", "warn", "unknown", "info")


@dataclass(frozen=True)
class Issue:
    severity: str
    code: str
    message: str
    step: Optional[int] = None
    ids: Tuple[str, ...] = ()
    detail: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.severity not in SEVERITIES:
            raise ValueError(f"未知 severity：{self.severity}")

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {"severity": self.severity, "code": self.code, "message": self.message}
        if self.step is not None:
            d["step"] = self.step
        if self.ids:
            d["ids"] = list(self.ids)
        if self.detail:
            d["detail"] = self.detail
        return d


def count(issues, severity: str) -> int:
    return sum(1 for i in issues if i.severity == severity)
