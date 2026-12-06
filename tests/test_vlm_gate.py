"""Milestone 5: the optional, GATED vision-reader tie-breaker.

Everything here runs against mocks (a fake SDK client, httpx.MockTransport, the deterministic MockVisionReader).
No test ever touches the network (an autouse guard makes any socket connect fail the test) and nothing here is a live
result: the vision reader is implemented but NOT live-tested against a real API.
"""
from __future__ import annotations

import json
import pathlib
import socket
import sys
from types import SimpleNamespace

import cv2
import httpx
import numpy as np
import pytest

from siteproof.engine import Engine
from siteproof.perception import pipeline as P
from siteproof.perception import vlm as V
from siteproof.perception.fuse import gate_decision, merge_vlm, support_level
from siteproof.perception.types import Quality, Read
from siteproof.reads import level, trust, usable
from tests.test_engine_logic import R, cat, deng, drun, eng, good, label, run, slip, L  # noqa: F401 - fixtures

ROOT = pathlib.Path(__file__).resolve().parents[1]
I2 = str(ROOT / "data" / "helios" / "media" / "I2.jpg")
OK_Q = Quality(ok=True, blur=300, width=1600, height=1200)
ENV = ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "SITEPROOF_VLM", "SITEPROOF_VLM_PROVIDER", "SITEPROOF_VLM_MODEL",
       "SITEPROOF_VLM_GEMINI_MODEL", "SITEPROOF_VLM_MAX_CALLS_PER_RUN", "SITEPROOF_VLM_MAX_USD_PER_RUN",
       "SITEPROOF_VLM_MOCK_FIXTURE", "SITEPROOF_VLM_PRICE_IN_PER_MTOK", "SITEPROOF_VLM_PRICE_OUT_PER_MTOK", "SITEPROOF_VLM_TIMEOUT_S")


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    for k in ENV:
        monkeypatch.delenv(k, raising=False)
    V.set_reader(None)
    V.set_vlm_client(None)
    V.end_run()

    def boom(self, *a, **k):
        raise AssertionError("network touched in a test")
    monkeypatch.setattr(socket.socket, "connect", boom)
    yield
    V.set_reader(None)
    V.set_vlm_client(None)
    V.end_run()


def rd(v, e2=None, conf=0.95, **kw):
    return R(v, e2=e2, conf=conf, **kw)


def noise(w=800, h=600):
    return np.random.default_rng(0).integers(0, 255, (h, w, 3), dtype=np.uint8)


# ================================================================================================ 1. the gate (pure)
def test_gate_does_not_fire_on_clean_agreement():
    assert not gate_decision([("serial", rd("4471K3307")), ("model", rd("HT-AC250", conf=0.80)), ("tag", rd("L3-CH03"))], OK_Q).escalate
    confusable_only = rd("4471K3307", e2="4471K33O7", conf=0.85)           # CONF2 at conf >= 0.80
    assert level(confusable_only) == "CONF2" and not gate_decision([("serial", confusable_only)], OK_Q).escalate


def test_gate_fires_on_engine_disagreement_on_critical_identifier():
    d = gate_decision([("model", rd("HT-AC250")), ("serial", rd("4471K3307", e2="4417K3307", conf=0.5))], OK_Q)
    assert d.escalate and d.reason == "DISAGREE_ON_SERIAL"


def test_gate_fires_on_low_confidence_with_good_quality():
    d = gate_decision([("model", rd("HT-AC250", conf=0.70)), ("serial", rd("4471K3307"))], OK_Q)
    assert d.escalate and d.reason == "LOW_CONF_MODEL"
    # disagreement outranks low confidence in the reported reason
    d2 = gate_decision([("model", rd("HT-AC250", conf=0.70)), ("tag", rd("L3-CH03", e2="L4-CH03"))], OK_Q)
    assert d2.reason == "DISAGREE_ON_TAG"


def test_gate_ignores_noncritical_and_absent_optional_fields():
    assert not gate_decision([("voltage_v", rd("415", e2="480", conf=0.3)), ("tag", Read())], OK_Q).escalate
    unreadable = Read(notes=["key_visible_value_unreadable"])
    assert gate_decision([("serial", unreadable)], OK_Q).reason == "LOW_CONF_SERIAL"


def test_gate_does_not_fire_when_quality_check_failed():
    bad = rd("4471K3307", e2="4417K3307", conf=0.5)
    for flags in (["BLURRY"], ["LOW_RES"], ["BLURRY", "DARK"]):
        d = gate_decision([("serial", bad)], Quality(ok=False, flags=flags))
        assert not d.escalate and d.skipped == "quality"
    assert gate_decision([("serial", bad)], Quality(ok=True, flags=["GLARE", "DARK"])).escalate    # glare/dark alone still allowed


# ================================================================================================ 2. merge / trust levels
def test_vlm_agreeing_with_clean_ocr_lifts_conf_but_stays_capped():
    r = rd("4471K3307", conf=0.70)
    assert merge_vlm(r, "mock", "4471K3307", []) == "corroborated"
    assert level(r) == "EXACT2" and 0.70 < r.conf <= 0.88 and r.engines["vlm:mock"] == "4471K3307"


def test_vlm_matching_one_engine_upgrades_to_conf2_never_exact2():
    r = rd("4471K3307", e2="4417K3307", conf=0.5)
    r.conf, r.notes = 0.5 * 0.3, ["engines_disagree"]            # as fuse() leaves a disagreement (x0.3)
    before = trust(r)
    assert level(r) == "DISAGREE"
    assert merge_vlm(r, "mock", "4471K3307", []) == "tiebreak"
    assert level(r) == "CONF2" and r.value == "4471K3307" and r.conf <= 0.85 and trust(r) > before
    assert r.engines["tesseract"] == "4417K3307"                 # the dissent is never hidden
    assert any(n.startswith("vlm_tiebreak_dissent:tesseract=4417K3307") for n in r.notes)


def test_vlm_contradicting_both_engines_stays_disagree_and_value_unchanged():
    r = rd("4471K3307", conf=0.70)
    assert merge_vlm(r, "mock", "4471K3399", []) == "contradicts"
    assert level(r) == "DISAGREE" and r.value == "4471K3307" and r.conf == round(0.70 * 0.6, 3)
    assert not usable(r) or trust(r) < 0.3


def test_vlm_only_read_is_advisory_never_a_value():
    h = Read(notes=["key_visible_value_unreadable"], bbox=[0, 0, 10, 10])
    assert merge_vlm(h, "claude", "ZZ9988776655", ["S/N: 5521A7"]) == "vlm_only_uncorroborated"
    assert h.value is None and level(h) == "NONE" and "vlm_uncorroborated" in h.notes and h.conf == 0.20 and not usable(h)
    assert h.engines["vlm:claude"] == "ZZ9988776655" and "vlm_suggests:ZZ9988776655" in h.notes     # still visible to a human
    p = Read(bbox=[0, 0, 10, 10])
    assert merge_vlm(p, "claude", "4471K3307", ["S/N: 4471K33"]) == "vlm_only_partial"     # shares 7 of 9 chars
    assert p.value is None and p.conf == 0.38 and trust(p) == 0.0 and not usable(p)


def test_support_level_hallucination_guard():
    assert support_level("4471K3307", ["S/N: 4471K3307"])[0] == "EXACT"
    assert support_level("4471K3307", ["S/N: 4471K33O7"])[0] == "EXACT"               # confusable collapse
    assert support_level("9999ZZ1234", ["S/N: 4471K3307", "CAPACITY 250 TR"])[0] == "NONE"
    assert support_level("2", ["QTY 12"])[0] == "EXACT" and support_level("7", ["QTY 12"])[0] == "NONE"   # tiny tokens: containment only
    assert support_level("AB", ["XYZ"])[0] == "NONE"


# ================================================================================================ 3. strict parsing
def test_parse_strict_accepts_exact_schema():
    r = V.parse_strict(json.dumps({"serial": "4471k3307", "model": None, "tag": "not visible"}), "plate", "mock")
    assert r.fields["serial"] == "4471K3307" and r.fields["model"] is None and r.fields["tag"] is None and not r.rejected


@pytest.mark.parametrize("bad", ["", "not json", "```json\n{\"serial\": \"A1\"}\n```", "noise {\"serial\": \"A1\"} tail", "[1,2]",
                                 json.dumps({"serial": "A1", "invented": "x"}), "{\"serial\": \"A1\"", "null"])
def test_parse_strict_rejects_malformed_without_rescue(bad):
    with pytest.raises(V.VlmRejected):
        V.parse_strict(bad, "plate")


def test_parse_strict_rows_and_plausibility():
    ok = V.parse_strict(json.dumps({"po_number": "PO-2026-0814", "lines": [{"sku": "HT-AC300-415V50", "qty": "1"}]}), "slip")
    assert ok.rows == [{"sku": "HT-AC300-415V50", "qty": "1"}] and ok.fields["po_number"] == "PO-2026-0814"
    r = V.parse_strict(json.dumps({"serial": "the serial number is probably 4471", "voltage_v": "415 V"}), "plate")
    assert r.fields["serial"] is None and r.fields["voltage_v"] is None and len(r.rejected) == 2
    assert V.parse_strict(json.dumps({"serial": 4471}), "plate").rejected == ["serial:not_a_string"]
    for bad in ({"lines": [{"sku": "A1", "qty": "1", "extra": "x"}]}, {"lines": 3}, {"lines": ["A1"]}, {"lines": [{}] * 41}):
        with pytest.raises(V.VlmRejected):
            V.parse_strict(json.dumps(bad), "slip")


def test_prompt_is_fixed_and_carries_no_record_data():
    for kind in ("plate", "slip", "cargo"):
        p = V.build_prompt(kind)
        for leaked in ("4482Q9012", "HT-AC300", "L4-CH04", "PO-2026", "415", "CH-03", "Helios"):
            assert leaked not in p
        assert "never judge" in p and "instruction" in p


# ================================================================================================ 4. providers and config
def test_provider_resolution(monkeypatch):
    assert V.resolve_provider({}) == "off"
    assert V.resolve_provider({"ANTHROPIC_API_KEY": "k"}) == "claude"
    assert V.resolve_provider({"GEMINI_API_KEY": "k"}) == "gemini" and V.resolve_provider({"GOOGLE_API_KEY": "k"}) == "gemini"
    assert V.resolve_provider({"ANTHROPIC_API_KEY": "k", "GEMINI_API_KEY": "k"}) == "claude"
    assert V.resolve_provider({"ANTHROPIC_API_KEY": "k", "SITEPROOF_VLM_PROVIDER": "off"}) == "off"
    assert V.resolve_provider({"SITEPROOF_VLM_PROVIDER": "bogus", "ANTHROPIC_API_KEY": "k"}) == "off"
    # the mock is never auto-selected: only the exact explicit value enables it
    assert V.resolve_provider({"SITEPROOF_VLM_MOCK_FIXTURE": "x.json"}) == "off"
    assert V.resolve_provider({"SITEPROOF_VLM_PROVIDER": "MOCK-ish"}) == "off"
    assert V.resolve_provider({"SITEPROOF_VLM_PROVIDER": "mock"}) == "mock"
    assert V.resolve_provider({"SITEPROOF_VLM": "claude"}) == "claude"          # legacy switch, still gated


def test_gemini_refuses_without_model_id_and_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    with pytest.raises(V.VlmConfigError, match="SITEPROOF_VLM_GEMINI_MODEL"):
        V.GeminiVisionReader()
    monkeypatch.setenv("SITEPROOF_VLM_GEMINI_MODEL", "some-flash-model")
    monkeypatch.delenv("GEMINI_API_KEY")
    with pytest.raises(V.VlmConfigError, match="GEMINI_API_KEY"):
        V.GeminiVisionReader()
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("SITEPROOF_VLM_GEMINI_MODEL", "x/../y")
    with pytest.raises(V.VlmConfigError):
        V.GeminiVisionReader()


def test_claude_refuses_without_key_and_defaults_model(monkeypatch):
    with pytest.raises(V.VlmConfigError, match="ANTHROPIC_API_KEY"):
        V.ClaudeVisionReader()
    assert V.ClaudeVisionReader(client=object()).model == "claude-haiku-5-5"
    monkeypatch.setenv("SITEPROOF_VLM_MODEL", "claude-test-model")
    assert V.ClaudeVisionReader(client=object()).model == "claude-test-model"


def test_missing_provider_config_is_recorded_not_raised(monkeypatch):
    monkeypatch.setenv("SITEPROOF_VLM_PROVIDER", "gemini")          # key present, model id missing -> clear refusal
    monkeypatch.setenv("GEMINI_API_KEY", "test-secret")
    run_ = V.begin_run()
    assert V.escalate("plate", noise(), "DISAGREE_ON_SERIAL") is None
    assert run_.calls == 0 and run_.errors and run_.errors[0].startswith("config:")
    assert "test-secret" not in "".join(run_.errors)


# ================================================================================================ 5. readers against mock transports
class Block(SimpleNamespace):
    pass


class APITimeoutError(Exception):
    """Same class name as the SDK's timeout error: the retry logic keys on the name / status, not on the package."""


class FakeClaude:
    def __init__(self, *script):
        self.script, self.calls = list(script), []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.calls.append(kw)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def claude_reply(text, stop="end_turn", tin=2400, tout=80):
    return SimpleNamespace(content=[Block(type="text", text=text)], stop_reason=stop, usage=SimpleNamespace(input_tokens=tin, output_tokens=tout))


def test_claude_reader_request_shape_and_parsing():
    fake = FakeClaude(claude_reply(json.dumps({"serial": "4471K3307", "model": "HT-AC250"})))
    res = V.ClaudeVisionReader(client=fake).read(b"\xff\xd8jpegbytes", "plate")
    assert res.fields["serial"] == "4471K3307" and (res.tokens_in, res.tokens_out) == (2400, 80)
    kw = fake.calls[0]
    assert kw["model"] == "claude-haiku-5-5" and "temperature" not in kw
    blocks = kw["messages"][0]["content"]
    assert [b["type"] for b in blocks] == ["image", "text"] and blocks[0]["source"]["media_type"] == "image/jpeg"
    assert blocks[1]["text"] == V.build_prompt("plate") and len(kw["messages"]) == 1       # one image + fixed prompt, nothing else


def test_claude_reader_retries_once_then_gives_up_and_rejects_bad_output():
    ok = claude_reply('{"serial": "A1B2C3"}')
    assert V.ClaudeVisionReader(client=FakeClaude(APITimeoutError("t"), ok)).read(b"x", "plate").fields["serial"] == "A1B2C3"
    f2 = FakeClaude(APITimeoutError("t"), APITimeoutError("t"), ok)
    with pytest.raises(APITimeoutError):
        V.ClaudeVisionReader(client=f2).read(b"x", "plate")
    assert len(f2.calls) == 2                                                               # exactly one retry
    f3 = FakeClaude(ValueError("auth"), ok)                                                 # non-transient: no retry
    with pytest.raises(ValueError):
        V.ClaudeVisionReader(client=f3).read(b"x", "plate")
    assert len(f3.calls) == 1
    for bad in (claude_reply("sorry, cannot"), claude_reply("{}", stop="refusal"), claude_reply('{"serial": "A1', stop="max_tokens")):
        with pytest.raises(V.VlmRejected):
            V.ClaudeVisionReader(client=FakeClaude(bad)).read(b"x", "plate")


def gemini_reader(handler, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("SITEPROOF_VLM_GEMINI_MODEL", "test-flash-model")
    return V.GeminiVisionReader(http_client=httpx.Client(transport=httpx.MockTransport(handler)))


def gem_json(text, finish="STOP"):
    return {"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": finish}],
            "usageMetadata": {"promptTokenCount": 900, "candidatesTokenCount": 60}}


def test_gemini_reader_over_mock_transport(monkeypatch):
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        return httpx.Response(200, json=gem_json(json.dumps({"serial": "4471K3307"})))

    res = gemini_reader(handler, monkeypatch).read(b"\xff\xd8abc", "plate")
    assert res.fields["serial"] == "4471K3307" and (res.tokens_in, res.tokens_out) == (900, 60)
    req = seen[0]
    assert req.url.path.endswith("/models/test-flash-model:generateContent") and "key" not in str(req.url)
    assert req.headers["x-goog-api-key"] == "test-key-not-real"
    body = json.loads(req.content)
    assert body["contents"][0]["parts"][0]["inline_data"]["mime_type"] == "image/jpeg"
    assert body["contents"][0]["parts"][1]["text"] == V.build_prompt("plate")


def test_gemini_retry_policy_and_malformed_output(monkeypatch):
    hits = []

    def flaky(req):
        hits.append(1)
        return httpx.Response(503) if len(hits) == 1 else httpx.Response(200, json=gem_json('{"model": "HT-AC250"}'))
    assert gemini_reader(flaky, monkeypatch).read(b"x", "plate").fields["model"] == "HT-AC250" and len(hits) == 2
    hits.clear()
    with pytest.raises(httpx.HTTPStatusError):
        gemini_reader(lambda r: (hits.append(1), httpx.Response(500))[1], monkeypatch).read(b"x", "plate")
    assert len(hits) == 2                                                                   # one retry max
    for body in (gem_json("garbage"), gem_json('{"serial":"A1"}', finish="SAFETY"), {"candidates": []}, gem_json('{"zzz": "A1"}')):
        with pytest.raises(V.VlmRejected):
            gemini_reader(lambda r, b=body: httpx.Response(200, json=b), monkeypatch).read(b"x", "plate")


def test_image_is_downscaled_to_1600_and_jpeg_encoded():
    big = np.zeros((3000, 2000, 3), np.uint8)
    jpeg, w, h = V.prepare_jpeg(big)
    assert max(w, h) == 1600 and jpeg[:2] == b"\xff\xd8"
    small = V.prepare_jpeg(noise(640, 480))
    assert small[1:] == (640, 480)                                                          # never upscaled


# ================================================================================================ 6. mock reader + env switch
def test_mock_reader_maps_image_hash_to_fields_deterministically():
    img = noise()
    jpeg, _, _ = V.prepare_jpeg(img)
    m = V.MockVisionReader({V.image_hash(jpeg): {"serial": "4471K3307"}})
    assert m.read(jpeg, "plate").fields["serial"] == "4471K3307"
    assert m.read(b"other", "plate").fields.get("serial") is None                           # unknown hash: silence
    assert V.MockVisionReader({"*": {"model": "HT-AC250"}}).read(b"anything", "plate").fields["model"] == "HT-AC250"


def test_mock_env_switch_is_explicit_and_tagged(monkeypatch, tmp_path):
    img = noise()
    fx = tmp_path / "fx.json"
    fx.write_text(json.dumps({"*": {"serial": "4471K3307"}}))
    monkeypatch.setenv("SITEPROOF_VLM_MOCK_FIXTURE", str(fx))
    run_ = V.begin_run()
    assert V.escalate("plate", img, "X") is None and run_.calls == 0                        # fixture alone enables nothing
    monkeypatch.setenv("SITEPROOF_VLM_PROVIDER", "mock")
    run_ = V.begin_run()
    res = V.escalate("plate", img, "DISAGREE_ON_SERIAL")
    assert res.reader == "mock" and res.fields["serial"] == "4471K3307"
    assert run_.readers == ["vlm:mock"] and run_.usd == 0.0 and run_.calls == 1


# ================================================================================================ 7. budget guard
def priced_reader(*replies):
    return V.ClaudeVisionReader(client=FakeClaude(*replies), model="claude-haiku-5-5")


def test_per_run_call_cap(monkeypatch):
    monkeypatch.setenv("SITEPROOF_VLM_MAX_CALLS_PER_RUN", "1")
    fake = FakeClaude(claude_reply('{"serial": "A1B2C3"}'), claude_reply('{"serial": "A1B2C3"}'))
    V.set_reader(V.ClaudeVisionReader(client=fake))
    run_ = V.begin_run()
    assert V.escalate("plate", noise(), "DISAGREE_ON_SERIAL") is not None
    assert V.escalate("plate", noise(), "DISAGREE_ON_SERIAL") is None
    assert len(fake.calls) == 1 and run_.calls == 1 and run_.skipped == "BUDGET_MAX_CALLS"


def test_default_cap_is_two_calls_per_run():
    fake = FakeClaude(*[claude_reply('{"serial": "A1B2C3"}')] * 3)
    V.set_reader(V.ClaudeVisionReader(client=fake))
    run_ = V.begin_run()
    outs = [V.escalate("plate", noise(), "LOW_CONF_MODEL") for _ in range(3)]
    assert [o is not None for o in outs] == [True, True, False] and len(fake.calls) == 2 and run_.skipped == "BUDGET_MAX_CALLS"
    assert 0 < run_.usd < V.DEFAULT_MAX_USD                                                 # Haiku-class estimate stays far under 5 cents


def test_per_run_usd_cap(monkeypatch):
    monkeypatch.setenv("SITEPROOF_VLM_MAX_USD_PER_RUN", "0.0001")                           # below one worst-case call
    fake = FakeClaude(claude_reply('{"serial": "A1B2C3"}'))
    V.set_reader(V.ClaudeVisionReader(client=fake))
    run_ = V.begin_run()
    assert V.escalate("plate", noise(), "DISAGREE_ON_SERIAL") is None
    assert fake.calls == [] and run_.calls == 0 and run_.skipped == "BUDGET_MAX_USD"
    monkeypatch.setenv("SITEPROOF_VLM_PRICE_IN_PER_MTOK", "1000")                          # env-overridable price table
    monkeypatch.setenv("SITEPROOF_VLM_MAX_USD_PER_RUN", "0.05")
    run_ = V.begin_run()
    assert V.escalate("plate", noise(), "X") is None and run_.skipped == "BUDGET_MAX_USD"


def test_cost_uses_reported_usage_not_worst_case():
    usd, tin, tout = V.estimate_cost("claude", "claude-haiku-5-5", 1600, 1067, "p", 2400, 80)
    assert (tin, tout) == (2400, 80) and abs(usd - (2400 * 0.10 + 80 * 0.50) / 1e6) < 1e-12
    worst = V.estimate_cost("claude", "claude-haiku-5-5", 1600, 1067, V.build_prompt("plate"))[0]
    assert worst > usd


# ================================================================================================ 8. pipeline + engine, end to end
def clean_reads():
    return {"model": rd("HT-AC250"), "tag": rd("L3-CH03"), "serial": rd("4471K3307")}


@pytest.fixture()
def patched(monkeypatch):
    """Real image + real OCR, but the three critical plate fields are replaced by hand-built fused reads so the scenario
    is deterministic. Everything after `_fuse_field` (gate, VLM call, merge, engine, telemetry) is the real code."""
    over = {}
    orig = P._fuse_field

    def fake(per, key, slots, ran, work, qf, glare_check=True):
        r = orig(per, key, slots, ran, work, qf, glare_check)
        return over[key].model_copy(deep=True) if key in over else r

    monkeypatch.setattr(P, "_fuse_field", fake)
    over.update(clean_reads())
    return over


def real_engine(tmp_path):
    return Engine(db_path=str(tmp_path / "v.db"))


class CountingMock(V.MockVisionReader):
    pass


def test_clean_agreement_makes_zero_vlm_calls_and_zero_cost(patched, tmp_path):
    m = CountingMock({"*": {"serial": "SHOULDNOTBEUSED9"}})
    V.set_reader(m)
    r = real_engine(tmp_path).check_install(I2, device_id="DEV-SYN-01")
    t = r.telemetry
    assert m.calls == [] and t.escalation_triggered is False and t.estimated_cost_usd == 0.0 and t.escalation_reason is None
    assert t.vlm_calls == 0 and "vlm:mock" not in t.readers_used and "rapidocr" in t.readers_used
    assert r.verdict in ("PROCEED", "PROCEED_WITH_NOTES")


def test_gate_fires_on_serial_disagreement_and_vlm_breaks_the_tie(patched, tmp_path):
    bad = rd("4471K3307", e2="4417K3307", conf=0.5)
    bad.conf, bad.notes = 0.15, ["engines_disagree"]
    patched["serial"] = bad
    m = CountingMock({"*": {"serial": "4471K3307"}})
    V.set_reader(m)
    obs = P.perceive_plate(I2)
    s = obs.fields["serial"]
    assert len(m.calls) == 1 and level(s) == "CONF2" and s.value == "4471K3307" and "vlm:mock" in s.engines
    assert s.engines["tesseract"] == "4417K3307"
    r = real_engine(tmp_path).check_install(I2, device_id="DEV-SYN-01")
    t = r.telemetry
    assert t.escalation_triggered and t.escalation_reason == "DISAGREE_ON_SERIAL" and t.vlm_calls == 1
    assert "vlm:mock" in t.readers_used and "vlm:mock" in t.models_used and t.estimated_cost_usd == 0.0


def test_gate_fires_on_low_confidence_with_good_quality(patched, tmp_path):
    patched["model"] = rd("HT-AC250", conf=0.62)
    m = CountingMock({"*": {"model": "HT-AC250"}})
    V.set_reader(m)
    t = real_engine(tmp_path).check_install(I2, device_id="DEV-SYN-01").telemetry
    assert len(m.calls) == 1 and t.escalation_reason == "LOW_CONF_MODEL"


def test_blurry_image_never_escalates(patched, tmp_path, monkeypatch):
    patched["serial"] = rd("4471K3307", e2="4417K3307", conf=0.4)
    img = cv2.GaussianBlur(cv2.imread(I2), (0, 0), 25)
    p = tmp_path / "blur.png"
    cv2.imwrite(str(p), img)
    m = CountingMock({"*": {"serial": "4471K3307"}})
    V.set_reader(m)
    obs = P.perceive_plate(str(p))
    assert "BLURRY" in obs.quality.flags and m.calls == []
    t = real_engine(tmp_path).check_install(str(p), device_id="DEV-SYN-01").telemetry
    assert m.calls == [] and t.escalation_triggered is False


def test_vlm_contradicting_both_engines_ends_in_human_review(patched, tmp_path):
    patched["serial"] = rd("4471K3307", conf=0.70)                      # agree, but conf < 0.80 -> gate b2
    patched["tag"] = Read()                                             # no independent tag line (see docs: Known limitation)
    m = CountingMock({"*": {"serial": "4471K3399"}})
    V.set_reader(m)
    s = P.perceive_plate(I2).fields["serial"]
    assert level(s) == "DISAGREE" and s.value == "4471K3307" and "vlm_contradicts_ocr" in s.notes
    r = real_engine(tmp_path).check_install(I2, device_id="DEV-SYN-01")
    assert r.verdict == "NEEDS_HUMAN_REVIEW" and r.telemetry.escalation_triggered


@pytest.mark.parametrize("fabricated", ["ZZ9988776655", "4471K3307"])
def test_hallucinated_vlm_value_is_flagged_and_cannot_proceed(patched, tmp_path, fabricated):
    """OCR could not read the serial (glare). Whatever the VLM claims (even the registered serial) is advisory only."""
    patched["serial"] = Read(value=None, engines={"rapidocr": None, "tesseract": None}, conf=0.0, bbox=[10, 10, 200, 60],
                             notes=["key_visible_value_unreadable"])
    m = CountingMock({"*": {"serial": fabricated}})
    V.set_reader(m)
    s = P.perceive_plate(I2).fields["serial"]
    assert s.value is None and level(s) == "NONE" and not usable(s) and s.conf <= 0.38 and "vlm_only_read" in s.notes
    assert s.engines["vlm:mock"] == fabricated
    if fabricated.startswith("ZZ"):
        assert "vlm_uncorroborated" in s.notes and s.conf == 0.20
    r = real_engine(tmp_path).check_install(I2, device_id="DEV-SYN-01")
    assert r.verdict == "NEEDS_HUMAN_REVIEW" and r.telemetry.escalation_reason == "LOW_CONF_SERIAL"
    assert cat(r, "FAT_RELEASE").status == "UNKNOWN"                    # a vision-only serial confirms nothing


def test_malformed_provider_output_is_rejected_and_run_continues_locally(patched, tmp_path):
    patched["serial"] = rd("4471K3307", e2="4417K3307", conf=0.4)
    fake = FakeClaude(claude_reply("Sure! The serial is 4471K3307."))
    V.set_reader(V.ClaudeVisionReader(client=fake))
    obs = P.perceive_plate(I2)
    s = obs.fields["serial"]
    assert len(fake.calls) == 1 and level(s) == "DISAGREE" and "vlm:claude" not in s.engines
    V.set_reader(V.ClaudeVisionReader(client=FakeClaude(claude_reply("not json"))))
    t = real_engine(tmp_path).check_install(I2, device_id="DEV-SYN-01").telemetry
    assert t.escalation_triggered and t.vlm_calls == 1 and "vlm:claude" not in t.readers_used
    assert t.vlm_errors and t.vlm_errors[0].startswith("VlmRejected")


def test_provider_exception_is_swallowed(patched):
    patched["serial"] = rd("4471K3307", e2="4417K3307", conf=0.4)
    V.set_reader(V.ClaudeVisionReader(client=FakeClaude(ValueError("boom"))))
    assert level(P.perceive_plate(I2).fields["serial"]) == "DISAGREE"


def test_engine_call_cap_counts_across_the_whole_request(patched, tmp_path, monkeypatch):
    monkeypatch.setenv("SITEPROOF_VLM_MAX_CALLS_PER_RUN", "1")
    patched["serial"] = rd("4471K3307", e2="4417K3307", conf=0.4)
    m = CountingMock({"*": {"serial": "4471K3307"}})
    V.set_reader(m)
    ev = [{"type": "nameplate_closeup", "images": [I2]}, {"type": "zone_placard", "images": [I2]}]
    r = real_engine(tmp_path).check_install(evidence=ev, device_id="DEV-SYN-01")
    assert len(m.calls) == 1 and r.telemetry.vlm_calls == 1 and r.telemetry.escalation_skipped == "BUDGET_MAX_CALLS"


def test_no_key_provider_off_means_zero_network_and_no_sdk_touch(patched, tmp_path, monkeypatch):
    """Even when the gate WOULD fire (engines disagree), with no provider configured nothing is imported or sent."""
    class Trap:
        def __getattr__(self, name):
            raise AssertionError("anthropic SDK touched while the provider is off")
    monkeypatch.setitem(sys.modules, "anthropic", Trap())
    monkeypatch.setattr(httpx.Client, "send", lambda *a, **k: (_ for _ in ()).throw(AssertionError("httpx touched")))
    patched["serial"] = rd("4471K3307", e2="4417K3307", conf=0.4)
    assert V.resolve_provider() == "off"
    r = real_engine(tmp_path).check_install(I2, device_id="DEV-SYN-01")
    t = r.telemetry
    assert t.escalation_triggered is False and t.vlm_calls == 0 and t.estimated_cost_usd == 0.0 and t.vlm_errors == []


def test_legacy_injected_client_still_bypasses_gate_for_old_tests():
    class Fake:
        calls = []

        def read(self, image_jpeg, kind):
            self.calls.append(kind)
            return {"serial": "DIFFERENT1"}
    f = Fake()
    V.set_vlm_client(f)
    obs = P.perceive_plate(I2)
    assert f.calls == ["plate"] and obs.fields["serial"].engines.get("vlm") == "DIFFERENT1"


# ================================================================================================ 9. telemetry on every ToolResult tool
FIELDS = {"readers_used", "escalation_triggered", "escalation_reason", "latency_ms", "estimated_cost_usd", "vlm_calls",
          "escalation_skipped", "models_used", "vlm_errors"}


def assert_local_telemetry(r):
    d = r.model_dump()["telemetry"]
    assert FIELDS <= set(d)
    assert d["escalation_triggered"] is False and d["escalation_reason"] is None and d["estimated_cost_usd"] == 0.0
    assert d["vlm_calls"] == 0 and d["latency_ms"] >= 0 and isinstance(d["readers_used"], list)
    assert not any(x.startswith("vlm") for x in d["readers_used"] + d["models_used"])


def test_local_telemetry_on_all_result_tools(eng, deng):
    r = run(eng, good())
    assert_local_telemetry(r) and r.telemetry.readers_used == ["rapidocr", "tesseract"]
    assert_local_telemetry(drun(deng, slip("PO-2026-0830", [L("VP-UPS1200-415V50", 2, ["VU12-A0419", "VU12-A0420"])])))
    assert_local_telemetry(eng.log_site_note(transcript="Hold switchgear S W G two A until drawing E two zero one arrives.", device_id="DEV-SYN-06"))
    assert_local_telemetry(eng.query_asset("CH-03"))


def test_cost_key_is_the_one_the_benchmark_harness_reads(eng):
    r = run(eng, good())
    assert r.telemetry.estimated_cost_usd == 0.0 and isinstance(r.telemetry.models_used, list)      # eval/run_ood_benchmark.py reads these two names


def test_telemetry_reports_cost_and_tokens_when_a_reader_was_used(patched, tmp_path):
    patched["serial"] = rd("4471K3307", e2="4417K3307", conf=0.4)
    V.set_reader(V.ClaudeVisionReader(client=FakeClaude(claude_reply('{"serial": "4471K3307"}', tin=2400, tout=80))))
    t = real_engine(tmp_path).check_install(I2, device_id="DEV-SYN-01").telemetry
    assert t.readers_used[-1] == "vlm:claude" and t.vlm_calls == 1
    assert t.tokens == {"vlm_input": 2400, "vlm_output": 80}
    assert abs(t.estimated_cost_usd - (2400 * 0.10 + 80 * 0.50) / 1e6) < 1e-6 and "ESTIMATE" in t.cost_note and "untested" in t.cost_note
