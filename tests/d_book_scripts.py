"""读页用的假回件排法，五页样书（测试与强杀子进程共用）。回件内容取自 work_order_c / work_order_d 的手写件。"""

from __future__ import annotations

import json

from tests.helpers import REPO_ROOT
from xinyiju.connector import ConnectorRegistry, FakeConnector, FakeScriptStep
from xinyiju.config import FoundationConfig
from xinyiju.dispatch import BookDispatcher

PDF = REPO_ROOT / "tests" / "fixtures" / "work_order_c" / "originals" / "薄线_五页.pdf"
C_GOOD = REPO_ROOT / "tests" / "fixtures" / "work_order_c" / "good"
D_GOOD = REPO_ROOT / "tests" / "fixtures" / "work_order_d" / "good"
STRONG = "fake-strong"

SEAMS = {"p1_p2": "seam_observe_p1_p2.json", "p2_p3": "seam_observe_p2_p3.json",
         "p3_p4": "seam_observe_p3_p4.json", "p4_p5": "seam_observe_p4_p5.json"}


def step(order_id: str, raw: str, **extra) -> FakeScriptStep:
    return FakeScriptStep(match_order_id=order_id, status="ok", raw_text=raw, actual_cost_micros=1_000, **extra)


def good(name: str) -> str:
    text = (C_GOOD / name).read_text(encoding="utf-8")
    return text or '{"seams":[]}'


def decisions(*entries: dict) -> str:
    return json.dumps({"decisions": list(entries)}, ensure_ascii=False)


def proofread(order_id: str, raw_doubts: str | None = None) -> list[FakeScriptStep]:
    return [step(order_id, '{"status":"已看完","notes":""}'), step(order_id, raw_doubts or '{"doubts":[]}')]


def typo_fix(doubt_ids: list[str]) -> str:
    """work_order_c 里那份改字复看写死了 Q1、Q2，疑问号照实发的换。"""
    data = json.loads(good("reading_review_fix_typo.json"))
    data["decisions"][0]["doubt_ids"] = doubt_ids
    return json.dumps(data, ensure_ascii=False)


def page_steps(transcribe: dict[str, str] | None = None) -> list[FakeScriptStep]:
    """四道接续观察和五页照录；transcribe 可按页换掉回件。"""
    out = [step(f"seam_{b}", good(name)) for b, name in SEAMS.items()]
    for i in range(1, 6):
        name = "transcribe_p2_planted_typo.json" if i == 2 else f"transcribe_p{i}.json"
        out.append(step(f"tr_p{i}", (transcribe or {}).get(f"p{i}") or good(name)))
    return out


def gap_reviews(strong: bool = True) -> list[FakeScriptStep]:
    """第 3 页四处缺口一件、第 4 页一处一件；两次都答仍拿不准。"""
    out = []
    for suffix in ("a", "b") if strong else ("a",):
        for page in ("p3", "p4"):
            out.append(step(f"rv1{suffix}_{page}", (D_GOOD / f"review_gap_{page}_unsure.json").read_text(encoding="utf-8")))
    return out


def happy_steps(strong: bool = True) -> list[FakeScriptStep]:
    out = page_steps() + gap_reviews(strong)
    for i in range(1, 6):
        raw = good(f"proofread_p{i}_typo_doubt.json") if i <= 2 else None
        out += proofread(f"pf_p{i}", raw)
    return out + [step("rv2a_p1", typo_fix(["Q6", "Q7"]))]


def open_dispatcher(store, **config) -> tuple[FakeConnector, BookDispatcher]:
    fake = FakeConnector("fake_main")
    disp = BookDispatcher(
        store,
        ConnectorRegistry({"fake_main": fake}),
        config=FoundationConfig(uncertain_wait_seconds=10.0, consecutive_failure_limit=10, **config),
    )
    return fake, disp
