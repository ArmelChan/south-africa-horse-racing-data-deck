"""未啟用的下游模組登記。首版只做資料整理及初步研究；以下模組一律不啟用，呼叫即拋錯。"""

from __future__ import annotations

from racedeck.errors import ModuleDisabledError

MODULES: dict[str, str] = {
    "live_going": "臨場場地",
    "live_odds": "即時賠率",
    "scratch_rider_monitor": "退出／換人監控",
    "post_race_review": "賽後覆盤",
    "rank_ability": "能力排序",
    "rank_win": "勝出排序",
    "rank_betting": "投注排序",
    "selection_core2_coverage4_reserve2": "Core 2／Coverage 4／Reserve 2",
}


def disabled_modules() -> list[dict]:
    return [{"name": k, "label": v, "enabled": False} for k, v in MODULES.items()]


def run(name: str, *args, **kwargs):
    label = MODULES.get(name, name)
    raise ModuleDisabledError(f"下游模組「{label}」（{name}）未啟用；MVP 不做投注策略、模型或排名")
