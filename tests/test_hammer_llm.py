"""망치 LLM 가설 (ADR-0010) — 가짜 Claude 응답으로 조사·판정·검증·장부·단계 연결을 본다.

실제 Claude 호출은 하지 않는다. 가짜 클라이언트는 `client.beta.messages.stream(**kw)` 모양만 흉내 내며,
`tools` 가 있으면 조사(웹 검색) 호출, 없으면 판정(구조화 출력) 호출로 본다.
"""

from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest
import yaml

from anvil_hammer.config import ThesisCard
from anvil_hammer.data.store import ParquetCache
from anvil_hammer.hammer import hammer_stage
from anvil_hammer.hammer import llm_theses as lt
from anvil_hammer.hammer.stage import TABLES
from hammer_data import ASOF, full_macro, sample_etp
from test_hammer_stage import _active_card, ctx_for, output_files

NEXT = date(2026, 12, 31)
URL1, URL2 = "https://example.org/bok-1127", "https://example.org/kospi-flow"


# --------------------------------------------------------------------------- 가짜 응답
def last(sid: str) -> float:
    m = full_macro()
    return float(m[m["series_id"] == sid].sort_values("date")["value"].iloc[-1])


def text_block(text, cites=()):
    return SimpleNamespace(
        type="text",
        text=text,
        citations=[
            SimpleNamespace(
                type="web_search_result_location", url=u, title=t, cited_text=c, encrypted_index="x"
            )
            for u, t, c in cites
        ],
    )


def msg(content, stop="end_turn", searches=0, model="m-served"):
    return SimpleNamespace(
        content=content,
        stop_reason=stop,
        stop_details=None,
        model=model,
        usage=SimpleNamespace(
            input_tokens=1000,
            output_tokens=200,
            server_tool_use=SimpleNamespace(web_search_requests=searches),
        ),
    )


def kospi_thesis(**over):
    cur = last("kospi")
    t = {
        "title": "코스피 수급 개선 (LLM)",
        "direction": "long",
        "theme": "kospi_beta",
        "hypothesis": "밸류업 정책과 외국인 순매수가 지수 재평가를 이끈다.",
        "evidence": ["kospi_200dma_gap", "vkospi"],
        "catalysts": ["12월 금통위"],
        "falsification": [{"metric": "kospi", "rule": f"close < {cur * 0.85:.2f} for 5 days"}],
        "ref_metric": "kospi",
        "ref_sign": 1,
        "target": round(cur * 1.15, 2),
        "stop": round(cur * 0.95, 2),
        "conviction": 2,
        "max_holding_weeks": 26,
        "rationale": "외국인 순매수 전환 [1][2]",
        "sources": [1, 2],
        "based_on_draft": "",
    }
    t.update(over)
    return t


def decision(new=(), existing=(), policy=None):
    if policy is None:
        policy = [
            {"key": k, "answer": "unclear", "rationale": "근거 부족", "sources": []}
            for k in sorted(lt.QUESTIONS)
        ]
        policy[0] = {
            "key": "bok_vs_economy",
            "answer": "conflict",
            "rationale": "성장 둔화에도 동결 [1]",
            "sources": [1],
        }
    return {
        "market_view": "중립",
        "policy_answers": policy,
        "existing": list(existing),
        "new_theses": list(new),
    }


class FakeStream:
    def __init__(self, m):
        self.m = m

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return self.m


class FakeClient:
    def __init__(self, dec=None, research=None, exc=None):
        self.calls: list[dict] = []
        self.dec = decision() if dec is None else dec
        self.research = research
        self.exc = exc
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **kw):
        self.calls.append(kw)
        if self.exc is not None:
            raise self.exc
        if kw.get("tools"):
            if self.research is not None:
                return FakeStream(self.research(kw))
            return FakeStream(
                msg(
                    [
                        text_block("검색합니다."),
                        SimpleNamespace(type="server_tool_use", name="web_search"),
                        SimpleNamespace(type="web_search_tool_result"),
                        text_block(
                            "한은은 11월 동결했다.",
                            [(URL1, "한은 11월 결정", "기준금리 동결")],
                        ),
                        text_block(
                            " 외국인은 순매수로 돌아섰다.",
                            [(URL2, "외국인 수급", "순매수"), (URL1, "한은 11월 결정", "동결")],
                        ),
                    ],
                    searches=3,
                )
            )
        body = self.dec if isinstance(self.dec, str) else json.dumps(self.dec, ensure_ascii=False)
        return FakeStream(msg([text_block(body)]))

    @property
    def research_calls(self):
        return [c for c in self.calls if c.get("tools")]

    @property
    def decision_calls(self):
        return [c for c in self.calls if not c.get("tools")]


@pytest.fixture
def hproject(project):
    """test_hammer_stage 와 같은 고정 스냅샷 + 사용자 active 카드(usdkrw)."""
    macro = full_macro()
    cache = ParquetCache(project / "data" / "cache")
    cache.put("macro", ASOF, macro)
    cache.put("etp_master", ASOF, sample_etp())
    (project / "theses" / "H-2026-11-01.yaml").write_text(
        yaml.safe_dump(_active_card(macro), allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    return project


@pytest.fixture
def fake(monkeypatch):
    holder = {"client": FakeClient(dec=decision([kospi_thesis()]))}

    def factory(cfg):
        return holder["client"]

    monkeypatch.setattr(lt, "CLIENT_FACTORY", factory)
    return holder


def ctx_with(root, **llm):
    """settings.hammer_llm 일부만 바꾼 컨텍스트."""
    data = yaml.safe_load((root / "config" / "settings.yaml").read_text(encoding="utf-8"))
    return ctx_for(root, hammer_llm={**data["hammer_llm"], **llm})


def ledger_dir(root):
    return root / "data" / "cache" / lt.CACHE_DIR / lt.LEDGER_DIR


def llm_thesis(h, tid=None):
    out = [t for t in h["theses"] if t["source"] == "llm"]
    return out if tid is None else next(t for t in out if t["id"] == tid)


# --------------------------------------------------------------------------- 단계 연결
def test_llm_opens_thesis_sized_like_user_card(hproject, fake):
    ctx = ctx_for(hproject)
    hammer_stage(ctx)
    h = ctx.artifacts["hammer"]
    c = fake["client"]
    assert len(c.research_calls) == 1 and len(c.decision_calls) == 1
    # 조사 호출: 웹 검색 도구·한국 위치·effort
    rk = c.research_calls[0]
    tool = rk["tools"][0]
    assert tool["type"] == "web_search_20260209" and tool["name"] == "web_search"
    assert tool["max_uses"] == ctx.config.settings.hammer_llm.max_searches
    assert tool["user_location"]["country"] == "KR"
    assert rk["output_config"] == {"effort": "high"}
    assert "기준일 2026-11-30" in rk["messages"][0]["content"]
    # 판정 호출: 구조화 출력, 도구 없음, 조사 메모와 출처 번호 포함
    dk = c.decision_calls[0]
    assert dk["output_config"]["format"]["type"] == "json_schema"
    assert "tools" not in dk
    prompt = dk["messages"][0]["content"]
    assert "한은은 11월 동결했다.[1]" in prompt and f"[2] 외국인 수급 — {URL2}" in prompt
    assert "H-2026-11-01" in prompt  # 사용자 카드도 자료로 들어간다
    # 새 LLM 가설
    t = llm_thesis(h, "L-20261130-01")
    assert t["card_status"] == "active" and t["theme"] == "kospi_beta"
    assert t["entry_ref"] == pytest.approx(last("kospi"), rel=1e-5)  # 진입 기준은 코드가 현재값으로
    assert t["llm"]["sources"] == [
        {"url": URL1, "title": "한은 11월 결정"},
        {"url": URL2, "title": "외국인 수급"},
    ]
    # 사용자 카드와 같은 사이징 규칙 (감액 없음): 확신도·R·단계 배수 그대로
    s = t["sizing"]
    assert t["weight"] == pytest.approx(s["weight"]) and s["conv_mult"] > 0
    user = next(x for x in h["theses"] if x["id"] == "H-2026-11-01")
    assert user["source"] == "user"
    assert "L-20261130-01" in h["active_theses"]
    # 정책 질문 답 (사용자 판단 칸은 그대로 빈칸)
    p = next(p for p in h["policy"] if p["key"] == "bok_vs_economy")
    assert p["llm_judgment"]["label"] == "충돌 있음" and p["user_judgment"] is None
    assert p["llm_judgment"]["sources"] == [{"url": URL1, "title": "한은 11월 결정"}]
    info = h["hammer_llm"]
    assert info["status"] == "ok" and info["opened"] == ["L-20261130-01"]
    assert info["web_searches"] == 3 and info["est_cost_usd"] > 0
    assert sorted(info["files"]) == [
        "hammer/llm/decision.json",
        "hammer/llm/research.md",
        "hammer/llm/theses/L-20261130-01.yaml",
    ]
    status = pd.read_csv(ctx.output_dir / TABLES["hammer_status"], dtype=str)
    src = dict(zip(status["id"], status["source"], strict=True))
    assert src["H-2026-11-01"] == "user" and src["L-20261130-01"] == "llm"
    # 산출 카드 YAML 은 사용자 카드 서식으로 그대로 유효 (theses/ 로 옮겨 쓸 수 있음)
    y = yaml.safe_load((ctx.output_dir / "hammer/llm/theses/L-20261130-01.yaml").read_text())
    assert ThesisCard.model_validate(y).ref_metric == "kospi"
    md = (ctx.output_dir / "hammer/llm/research.md").read_text(encoding="utf-8")
    assert URL1 in md and "검색 3회" in md
    # 장부
    led = yaml.safe_load((ledger_dir(hproject) / "20261130.yaml").read_text(encoding="utf-8"))
    assert [c["card"]["id"] for c in led["cards"]] == ["L-20261130-01"]


def test_rerun_uses_cache_and_is_byte_identical(hproject, fake):
    ctx = ctx_for(hproject)
    hammer_stage(ctx)
    first = output_files(ctx)
    n = len(fake["client"].calls)

    def boom(cfg):
        raise AssertionError("캐시가 있으면 클라이언트를 만들지 않는다")

    fake["client"] = None
    lt.CLIENT_FACTORY = boom  # monkeypatch 가 원래대로 돌린다
    ctx2 = ctx_for(hproject)
    hammer_stage(ctx2)
    assert output_files(ctx2) == first
    assert ctx2.artifacts["hammer"]["hammer_llm"]["cached"] == {"research": True, "decision": True}
    assert n == 2


def test_user_card_wins_theme_and_invalid_cards_rejected(hproject, fake):
    cur = last("kospi")
    bad = [
        kospi_thesis(
            title="사용자 테마", theme="usdkrw", ref_metric="usdkrw"
        ),  # 사용자 active 카드 테마
        kospi_thesis(title="가격 순서", target=round(cur * 0.9, 2)),  # target < 현재 (롱)
        kospi_thesis(title="문법", falsification=[{"metric": "kospi", "rule": "below 100"}]),
        kospi_thesis(title="이미 반증", falsification=[{"metric": "kospi", "rule": "close > 1"}]),
        kospi_thesis(title="정상"),
        kospi_thesis(title="같은 테마 두 번째"),
    ]
    fake["client"] = FakeClient(dec=decision(bad))
    ctx = ctx_for(hproject)
    hammer_stage(ctx)
    h = ctx.artifacts["hammer"]
    assert [t["title"] for t in llm_thesis(h)] == ["정상"]
    rej = {r["thesis"].split(" ", 1)[1]: r["reason"] for r in h["hammer_llm"]["rejected"]}
    assert "사용자 active 카드" in rej["사용자 테마"]
    assert "가격 순서" in rej["가격 순서"]
    assert "규칙·지표 오류" in rej["문법"]
    assert "열자마자 exit-review" in rej["이미 반증"]
    assert "이미 LLM 가설" in rej["같은 테마 두 번째"]


def test_ref_sign_follows_theme_price_series(hproject, fake):
    cur = last("ktb_10y")
    # 국고채 10년 금리로 듀레이션 롱 — 금리 하락이 이익이라 부호 -1. LLM 이 1 을 써도 코드가 테마 부호로 맞춘다
    t = kospi_thesis(
        title="듀레이션",
        theme="kr_duration",
        ref_metric="ktb_10y",
        ref_sign=1,
        target=round(cur - 0.5, 3),
        stop=round(cur + 0.2, 3),
        falsification=[{"metric": "ktb_10y", "rule": f"close > {cur + 1:.3f} for 5 days"}],
        evidence=["ktb_10y"],
    )
    fake["client"] = FakeClient(dec=decision([t]))
    ctx = ctx_for(hproject)
    hammer_stage(ctx)
    t = llm_thesis(ctx.artifacts["hammer"], "L-20261130-01")
    assert t["ref_sign"] == -1 and t["card_status"] == "active"


def test_ledger_carries_to_next_month_without_moving_goalposts(hproject, fake, tmp_path):
    ctx = ctx_for(hproject)
    hammer_stage(ctx)
    opened = llm_thesis(ctx.artifacts["hammer"], "L-20261130-01")
    # 다음 호: LLM 은 확신도만 바꿀 수 있다 (목표·손절은 그대로), 새 가설 없음
    fake["client"] = FakeClient(
        dec=decision(
            existing=[
                {"id": "L-20261130-01", "action": "keep", "conviction": 1, "rationale": "약화"}
            ]
        )
    )
    prior = lt.load_prior(hproject / "data" / "cache", NEXT)
    assert [c.card.id for c in prior] == ["L-20261130-01"]
    env = _env(ctx)
    ev = {}
    cards, rej = lt.apply(prior, ev, lt.Decision.model_validate(fake["client"].dec), None, env, 3)
    (c,) = cards
    assert (
        c.card.conviction == 1
        and c.card.target == opened["target"]
        and c.card.stop == opened["stop"]
    )
    assert c.history[-1]["action"] == "keep" and c.opened == "2026-11-30" and not rej


def _env(ctx, user_cards=()):
    from anvil_hammer.hammer.indicators import MacroPanel

    hr = ctx.config.hammer_rules
    st = ctx.config.settings
    panel = MacroPanel(
        full_macro(), ctx.asof, hr, st.hammer.zscore_window_years, hr.zscore.min_history_years
    )
    return lt.Env(
        ctx.asof,
        panel,
        hr.stages,
        set(ctx.config.instruments.themes),
        st.hammer.leveraged_max_holding_weeks,
        list(user_cards),
    )


def _prior_card(**over) -> lt.LedgerCard:
    cur = last("kospi")
    d = {
        "id": "L-20261031-01",
        "title": "이전 LLM 가설",
        "created": date(2026, 10, 31),
        "status": "active",
        "direction": "long",
        "theme": "kospi_beta",
        "hypothesis": "테스트",
        "evidence": [],
        "falsification": [{"metric": "kospi", "rule": f"close < {cur * 0.8:.2f} for 5 days"}],
        "instrument_candidates": ["kospi_beta"],
        "ref_metric": "kospi",
        "entry_ref": round(cur * 0.99, 2),
        "target": round(cur * 1.2, 2),
        "stop": round(cur * 0.9, 2),
        "conviction": 2,
        "max_holding_weeks": 26,
    }
    d.update(over)
    return lt.LedgerCard(ThesisCard.model_validate(d), "2026-10-31", "근거", [], [])


def _write_prior(root, cards):
    root = root / "data" / "cache"
    lt.save_ledger(root, date(2026, 10, 31), cards)


def test_prior_llm_card_closed_mechanically_by_code(hproject, fake):
    cur = last("kospi")
    # 반증 조건이 이미 충족된 이전 카드 → LLM 이 keep 이라 해도 코드가 종료
    _write_prior(
        hproject,
        [_prior_card(falsification=[{"metric": "kospi", "rule": f"close < {cur * 1.5:.2f}"}])],
    )
    fake["client"] = FakeClient(
        dec=decision(
            existing=[
                {"id": "L-20261031-01", "action": "keep", "conviction": 3, "rationale": "유지"}
            ]
        )
    )
    ctx = ctx_for(hproject)
    hammer_stage(ctx)
    h = ctx.artifacts["hammer"]
    t = llm_thesis(h, "L-20261031-01")
    assert t["card_status"] == "closed" and t["weight"] == 0
    assert t["llm"]["close_reason"].startswith("코드 자동 종료 (exit-review)")
    assert h["hammer_llm"]["closed"] == ["L-20261031-01"]
    # 판정 프롬프트에도 코드 제안이 실린다
    assert "코드 제안 exit-review" in fake["client"].decision_calls[0]["messages"][0]["content"]


def test_llm_close_and_user_precedence_for_prior_cards(hproject, fake):
    _write_prior(
        hproject,
        [
            _prior_card(),
            _prior_card(id="L-20261031-02", theme="usdkrw", ref_metric="usdkrw",
                        instrument_candidates=["usdkrw"],
                        falsification=[{"metric": "usdkrw", "rule": "close < 1 for 5 days"}],
                        entry_ref=last("usdkrw"), target=last("usdkrw") * 1.1,
                        stop=last("usdkrw") * 0.95),
        ],
    )  # fmt: skip
    fake["client"] = FakeClient(
        dec=decision(
            existing=[
                {
                    "id": "L-20261031-01",
                    "action": "close",
                    "conviction": 0,
                    "rationale": "근거 소멸",
                }
            ]
        )
    )
    ctx = ctx_for(hproject)
    hammer_stage(ctx)
    h = ctx.artifacts["hammer"]
    a = llm_thesis(h, "L-20261031-01")
    b = llm_thesis(h, "L-20261031-02")
    assert a["card_status"] == "closed" and a["llm"]["close_reason"] == "LLM 종료: 근거 소멸"
    assert b["card_status"] == "closed" and "사용자 카드 우선" in b["llm"]["close_reason"]
    led = yaml.safe_load((ledger_dir(hproject) / "20261130.yaml").read_text(encoding="utf-8"))
    assert {c["card"]["status"] for c in led["cards"]} == {"closed"}
    assert lt.load_prior(hproject / "data" / "cache", NEXT) == []  # 닫힌 카드는 이월하지 않는다


def test_no_key_keeps_prior_ledger_and_applies_mechanical_rules(hproject, monkeypatch):
    _write_prior(hproject, [_prior_card()])
    ctx = ctx_for(hproject)  # conftest 가 키 환경변수를 지운다 → 키 없음
    hammer_stage(ctx)
    h = ctx.artifacts["hammer"]
    info = h["hammer_llm"]
    assert info["status"] == "skipped" and "API 키 없음" in info["failure"]
    t = llm_thesis(h, "L-20261031-01")
    assert t["card_status"] == "active"  # 판정 없이 이월
    assert any("LLM 가설 판정 건너뜀" in n for n in h["notes"])
    p = next(p for p in h["policy"] if p["key"] == "bok_vs_economy")
    assert p["llm_judgment"] is None


@pytest.mark.parametrize(
    ("dec", "stop", "why"),
    [
        ("{not json", "end_turn", "판정 형식 오류"),
        (decision(), "refusal", "거절"),
        (decision(), "max_tokens", "잘림"),
    ],
)
def test_decision_failures_are_recorded(hproject, fake, dec, stop, why):
    c = FakeClient(dec=dec)
    orig = c._stream

    def stream(**kw):
        s = orig(**kw)
        if not kw.get("tools"):
            s.m.stop_reason = stop
        return s

    c.beta.messages.stream = stream
    fake["client"] = c
    ctx = ctx_for(hproject)
    hammer_stage(ctx)
    info = ctx.artifacts["hammer"]["hammer_llm"]
    assert info["status"] == "skipped" and why in info["failure"]
    assert not llm_thesis(ctx.artifacts["hammer"])
    assert not ledger_dir(hproject).exists()


def test_pause_turn_continues_with_accumulated_content(hproject, fake):
    turns = iter(
        [
            msg([text_block("1부 ", [(URL1, "t1", "c1")])], stop="pause_turn", searches=2),
            msg([text_block("2부 ", [(URL2, "t2", "c2")])], stop="pause_turn", searches=1),
            msg([text_block("끝")]),
        ]
    )
    c = FakeClient(dec=decision(), research=lambda kw: next(turns))
    fake["client"] = c
    ctx = ctx_for(hproject)
    hammer_stage(ctx)
    r = c.research_calls
    assert len(r) == 3
    assert [m["role"] for m in r[2]["messages"]] == ["user", "assistant"]
    assert [b.text for b in r[2]["messages"][1]["content"]] == ["1부 ", "2부 "]
    memo = (ctx.output_dir / "hammer/llm/research.md").read_text(encoding="utf-8")
    assert "1부 [1]2부 [2]끝" in memo
    assert ctx.artifacts["hammer"]["hammer_llm"]["web_searches"] == 3


def test_sdk_error_is_recorded_but_bugs_propagate(hproject, fake):
    class AuthenticationError(Exception):
        pass

    AuthenticationError.__module__ = "anthropic._exceptions"
    fake["client"] = FakeClient(exc=AuthenticationError("401"))
    ctx = ctx_for(hproject)
    hammer_stage(ctx)
    assert (
        "API 오류: AuthenticationError (인증)" in ctx.artifacts["hammer"]["hammer_llm"]["failure"]
    )

    fake["client"] = FakeClient(exc=KeyError("bug"))
    with pytest.raises(KeyError):
        hammer_stage(ctx_with(hproject, web_search=False))


def test_without_web_search_decides_from_data_only(hproject, fake):
    ctx = ctx_with(hproject, web_search=False)
    hammer_stage(ctx)
    c = fake["client"]
    assert not c.research_calls and len(c.decision_calls) == 1
    assert "웹 검색 미사용" in c.decision_calls[0]["messages"][0]["content"]
    t = llm_thesis(ctx.artifacts["hammer"], "L-20261130-01")
    assert t["llm"]["sources"] == []


def test_disabled_ignores_ledger(hproject, fake):
    _write_prior(hproject, [_prior_card()])
    ctx = ctx_with(hproject, enabled=False)
    hammer_stage(ctx)
    h = ctx.artifacts["hammer"]
    assert h["hammer_llm"] == {"status": "disabled"}
    assert all(t["source"] == "user" for t in h["theses"]) and not fake["client"].calls


def test_cache_key_changes_with_inputs(hproject, fake):
    ctx = ctx_for(hproject)
    hammer_stage(ctx)
    day = hproject / "data" / "cache" / lt.CACHE_DIR / "20261130"
    before = sorted(p.name for p in day.iterdir())
    ctx2 = ctx_with(hproject, effort="medium")
    hammer_stage(ctx2)
    after = sorted(p.name for p in day.iterdir())
    assert len(after) == len(before) + 2  # 조사·판정 모두 새 키


def test_flash_does_not_call_and_does_not_write_ledger(hproject, fake):
    ctx = ctx_for(hproject)
    hammer_stage(ctx)
    n = len(fake["client"].calls)
    led = (ledger_dir(hproject) / "20261130.yaml").read_bytes()
    import dataclasses

    flash = dataclasses.replace(
        ctx, output_dir=ctx.output_dir / "flash_x", artifacts={}, cadence="flash"
    )
    hammer_stage(flash)
    h = flash.artifacts["hammer"]
    assert len(fake["client"].calls) == n
    assert h["hammer_llm"]["status"] == "flash" and h["hammer_llm"]["files"] == []
    assert llm_thesis(h, "L-20261130-01")["card_status"] == "active"  # 같은 날 장부 포함
    assert (ledger_dir(hproject) / "20261130.yaml").read_bytes() == led


def test_schema_enums_bind_metric_ids_and_themes():
    s = lt.decision_schema(["kospi", "usdkrw"], ["kospi_beta"])
    th = s["properties"]["new_theses"]["items"]["properties"]
    assert th["ref_metric"]["enum"] == ["kospi", "usdkrw"]
    assert th["theme"]["enum"] == ["kospi_beta"]
    assert s["properties"]["policy_answers"]["items"]["properties"]["key"]["enum"] == sorted(
        lt.QUESTIONS
    )

    # 모든 객체는 additionalProperties: false 와 전 필드 required (구조화 출력 요건)
    def walk(x):
        if isinstance(x, dict):
            if x.get("type") == "object":
                assert x["additionalProperties"] is False
                assert sorted(x["required"]) == sorted(x["properties"])
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(s)


def test_asof_constant():
    assert date(2026, 11, 30) == ASOF
