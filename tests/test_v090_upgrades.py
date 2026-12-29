from __future__ import annotations

import json
import sys

from conftest import FakeBackend, FakeDriver, make_element

from uia_anchor.cli import main
from uia_anchor.codegen import macro_to_python_script
from uia_anchor.gui_logic import describe_step
from uia_anchor.models import (
    TOGGLE_OFF,
    TOGGLE_ON,
    BBox,
    MacroStep,
    UIAElementAnchor,
    UIAPostCondition,
    UIElement,
    UserMacro,
    compute_macro_revision,
)
from uia_anchor.ocr_backend import OCRMatch, ocr_info, rank_ocr_candidates, score_ocr_text
from uia_anchor.pre_click import ClickCircuitBreaker, verify_and_adjust_click_point
from uia_anchor.rehearsal import explain_step_target, rehearse_macro
from uia_anchor.replayer import MacroReplayer
from uia_anchor.storage import MacroStore
from uia_anchor.uia_backend import attach_container_context, resolve_anchor_live


class _MapProbeBackend(FakeBackend):
    def __init__(self, elements, *, probe_map=None, obstruction=None, focused=None) -> None:
        super().__init__(elements, focused=focused)
        self._probe_map = probe_map or {}
        self._obstruction = obstruction

    def probe_element_at_point(self, px: int, py: int) -> UIElement | None:
        if (px, py) in self._probe_map:
            return self._probe_map[(px, py)]
        return super().probe_element_at_point(px, py)

    def check_point_obstruction(self, _px: int, _py: int):
        if self._obstruction is not None:
            return self._obstruction
        return {"obstructed": False, "covering_hwnd": 0, "covering_title": ""}


class _StaticOCR:
    def __init__(self, match: OCRMatch | None) -> None:
        self._match = match

    def find_text(self, _text: str, **_kwargs):
        return self._match


def test_container_disambiguation_and_strict_ambiguity(tmp_path) -> None:
    grp_draft = make_element(
        role="group",
        name="Bản nháp",
        automation_id="grpDraft",
        runtime_id="r:g1",
        x=0,
        y=0,
        width=260,
        height=140,
    )
    btn_draft = make_element(
        role="button",
        name="Lưu",
        automation_id="",
        runtime_id="",
        x=40,
        y=60,
        width=90,
        height=36,
    )
    grp_confirm = make_element(
        role="group",
        name="Xác nhận",
        automation_id="grpConfirm",
        runtime_id="r:g2",
        x=300,
        y=0,
        width=260,
        height=140,
    )
    btn_confirm = make_element(
        role="button",
        name="Lưu",
        automation_id="",
        runtime_id="",
        x=340,
        y=60,
        width=90,
        height=36,
    )
    pool = attach_container_context([grp_draft, btn_draft, grp_confirm, btn_confirm])
    assert btn_draft.container_name == "Bản nháp"
    assert btn_confirm.container_name == "Xác nhận"

    # Anchor specifying "Xác nhận" selects the exact button inside "Xác nhận"
    anchor_confirm = UIAElementAnchor.from_element(btn_confirm)
    assert "GRP:Xác nhận" in describe_step(0, MacroStep(action="click", anchor=anchor_confirm))
    backend = FakeBackend(pool)
    found, score, _cands = resolve_anchor_live(backend, anchor_confirm, min_score=20.0)
    assert found is btn_confirm
    assert score > 50.0

    # Without container or ordinal info, two identical buttons tie -> strict_ambiguity pauses safely
    ambiguous_anchor = UIAElementAnchor(role="button", name="Lưu")
    step = MacroStep(step_index=1, action="click", x=0, y=0, anchor=ambiguous_anchor, post_delay_ms=0)
    macro = UserMacro.new("ambig", steps=[step])
    driver = FakeDriver()
    rep = MacroReplayer(backend=backend, driver=driver, store=MacroStore(tmp_path / "m.json"))
    res = rep.replay(macro, on_ui_change="relocate", strict_ambiguity=True, step_timeout_ms=10)
    assert res.status == "paused"
    assert res.reason == "ambiguous_target"
    assert driver.events == []


def test_pre_click_all_lanes_password_intentional_child_and_negative_coords(tmp_path) -> None:
    # 1. OCR fallback landing on an unexpected password field is blocked without clicking
    pw_field = make_element(
        role="edit",
        name="Account code",
        automation_id="pwd",
        runtime_id="r:pw",
        x=200,
        y=200,
        width=180,
        height=34,
        is_password=True,
    )
    ocr_step = MacroStep(
        step_index=1,
        action="click",
        x=250,
        y=217,
        anchor=UIAElementAnchor(name="Next", ocr_text="Next"),
        post_delay_ms=0,
    )
    macro_ocr = UserMacro.new("ocr-pw", steps=[ocr_step])
    driver = FakeDriver()
    rep = MacroReplayer(
        backend=_MapProbeBackend([pw_field]),
        driver=driver,
        store=MacroStore(tmp_path / "pw.json"),
        ocr_backend=_StaticOCR(OCRMatch(text="Next", bbox=BBox(200, 200, 180, 34), score=92.0)),
    )
    res_pw = rep.replay(macro_ocr, step_timeout_ms=10)
    assert res_pw.status == "failed"
    assert res_pw.reason == "unexpected_sensitive_target"
    assert driver.events == []

    # 2. Intentional child click on "×" must NOT dodge itself
    close_child = make_element(
        role="button",
        name="×",
        automation_id="closeBtn",
        runtime_id="r:x",
        x=480,
        y=105,
        width=28,
        height=28,
    )
    close_step = MacroStep(
        step_index=1,
        action="click",
        x=494,
        y=119,
        anchor=UIAElementAnchor(role="button", name="Close", bbox=BBox(480, 105, 28, 28)),
    )
    d_close = verify_and_adjust_click_point(
        _MapProbeBackend([close_child], probe_map={(494, 119): close_child}),
        close_step,
        close_child,
        candidates=[close_child],
    )
    assert d_close.ok is True
    assert d_close.adjusted is False
    assert d_close.point == (494, 119)

    # 3. Composer click with overlapping Emoji child dodges and learns safe_click_rel on adapt=True
    composer = make_element(
        role="edit",
        name="Message composer",
        automation_id="composer",
        runtime_id="r:comp",
        x=100,
        y=500,
        width=360,
        height=56,
    )
    emoji = make_element(
        role="button",
        name="Emoji",
        automation_id="btnEmoji",
        runtime_id="r:em",
        x=260,
        y=508,
        width=40,
        height=40,
    )
    comp_step = MacroStep(
        step_index=1,
        action="click",
        x=280,
        y=528,
        anchor=UIAElementAnchor.from_element(composer, click_rel=[0.5, 0.5]),
        post_delay_ms=0,
    )
    m_comp = UserMacro.new("comp-learn", steps=[comp_step])
    store_c = MacroStore(tmp_path / "comp.json")
    store_c.save(m_comp)
    drv_c = FakeDriver()
    rep_c = MacroReplayer(backend=_MapProbeBackend([composer, emoji]), driver=drv_c, store=store_c)
    r_comp = rep_c.replay(m_comp, adapt=True, step_timeout_ms=10)
    assert r_comp.ok is True
    assert len(m_comp.steps[0].anchor.safe_click_rel) == 2
    assert not emoji.bbox.contains(drv_c.events[0]["x"], drv_c.events[0]["y"])

    # 4. Negative multi-monitor coordinates are preserved without clamping to 0
    neg_btn = make_element(
        role="button",
        name="SecondaryMonitorBtn",
        automation_id="negBtn",
        runtime_id="r:neg",
        x=-1280,
        y=-240,
        width=120,
        height=40,
    )
    d_neg = verify_and_adjust_click_point(
        _MapProbeBackend([neg_btn]),
        MacroStep(step_index=1, action="click", x=-1220, y=-220, anchor=UIAElementAnchor.from_element(neg_btn)),
        neg_btn,
    )
    assert d_neg.ok is True
    assert d_neg.point == (-1220, -220)

    # 5. Circuit breaker trips after max consecutive failures
    cb = ClickCircuitBreaker(max_failures=2)
    assert cb.record_failure("s1", "blocked") is False
    assert cb.record_failure("s1", "blocked") is True
    cb.record_success("s1")
    assert cb.failure_count("s1") == 0


def test_diacritic_safe_vietnamese_ocr_and_nested_idempotent_typing(tmp_path) -> None:
    # ASCII en-US OCR tolerance preserved
    assert score_ocr_text("Đăng nhập", "dang nhap") == 100.0
    assert score_ocr_text("Bản nháp", "Bản nháp") == 100.0
    # Adversarial conflicting explicit diacritics rejected below min_score=62.0
    assert score_ocr_text("Bản nháp", "Bàn nhập") < 62.0
    assert score_ocr_text("Lưu Bản nháp", "Lưu Bàn nhập") < 62.0

    cands = [
        OCRMatch(text="Bàn nhập", bbox=BBox(10, 10, 90, 24), kind="line"),
        OCRMatch(text="Bản nháp", bbox=BBox(10, 50, 90, 24), kind="line"),
    ]
    ranked = rank_ocr_candidates("Bản nháp", cands, min_score=62.0)
    assert len(ranked) == 1
    assert ranked[0].text == "Bản nháp"

    info = ocr_info()
    assert "languages" in info and "native_vietnamese" in info

    # Nested editable focus (container -> child richInput) passes type_text and post_condition
    wrapper = make_element(
        role="group",
        name="chat-input-container",
        automation_id="chat-input-container-id",
        runtime_id="r:wrap",
        x=100,
        y=500,
        width=400,
        height=60,
    )
    rich_input = make_element(
        role="edit",
        name="richInput",
        automation_id="richInput",
        runtime_id="r:rich",
        x=120,
        y=510,
        width=280,
        height=38,
        value="Xin chào",
        focused=True,
    )
    step = MacroStep(
        step_index=1,
        action="type_text",
        text="Xin chào",
        anchor=UIAElementAnchor.from_element(wrapper),
        post_condition=UIAPostCondition(expected_focus_automation_id="chat-input-container-id"),
        post_delay_ms=0,
    )
    macro = UserMacro.new("nested-type", steps=[step])
    backend = FakeBackend([wrapper, rich_input], focused=rich_input)
    driver = FakeDriver()
    rep = MacroReplayer(backend=backend, driver=driver, store=MacroStore(tmp_path / "nt.json"))
    res = rep.replay(macro, idempotent_typing=True, step_timeout_ms=10, post_verify_timeout_ms=10)
    assert res.ok is True
    assert not any(e["type"] in ("type_text", "paste_text") for e in driver.events)
    assert any(e["event"] == "already_satisfied" for e in res.log)

    script = macro_to_python_script(macro, idempotent_typing=True, strict_ambiguity=True)
    assert "idempotent_typing=True" in script
    assert "strict_ambiguity=True" in script


def test_rehearsal_explain_and_dry_run_preserve_paused_state(tmp_path, monkeypatch, capsys) -> None:
    btn = make_element(
        role="button",
        name="Apply",
        automation_id="btnApply",
        runtime_id="r:a1",
        x=20,
        y=20,
        width=100,
        height=36,
    )
    macro = UserMacro.new(
        "rehearse-demo",
        steps=[
            MacroStep(step_index=1, action="click", x=70, y=38, anchor=UIAElementAnchor.from_element(btn)),
            MacroStep(
                step_index=2,
                action="if",
                condition={"type": "var_equals", "var": "x", "value": "1"},
                then_steps=[
                    MacroStep(
                        step_index=1,
                        action="click",
                        x=10,
                        y=10,
                        anchor=UIAElementAnchor(role="button", name="GhostMissing"),
                    )
                ],
            ),
        ],
    )
    store_path = tmp_path / "reh.json"
    store = MacroStore(store_path)
    store.save(macro)
    store.save_paused_state({"macro_id": macro.macro_id, "paused_on_step": 1, "reason": "manual"})

    backend = FakeBackend([btn])
    # dry_run must NOT wipe .paused.json
    rep = MacroReplayer(backend=backend, driver=FakeDriver(), store=store)
    dry_res = rep.replay(macro, dry_run=True, step_timeout_ms=10)
    assert dry_res.ok is True
    assert store.load_paused_state() is not None

    # rehearse_macro inspects nested branch and reports missing child without touching .paused.json
    report = rehearse_macro(macro, backend=backend)
    assert report["read_only"] is True
    assert report["ok"] is False
    assert report["counts"]["ready"] == 1
    assert report["counts"]["control_flow"] == 1
    assert report["counts"]["missing"] == 1
    assert store.load_paused_state() is not None

    expl = explain_step_target(backend, macro.steps[0])
    assert expl["status"] == "ready"
    assert expl["source"] == "uia"
    assert "Apply" in expl["explanation"]

    # CLI explain & rehearse smoke
    monkeypatch.setattr("uia_anchor.cli.WindowsUIABackend", lambda: backend)
    assert main(["--store", str(store_path), "explain", "rehearse-demo", "--step", "1", "--no-ocr", "--no-image"]) == 0
    expl_cli = json.loads(capsys.readouterr().out)
    assert expl_cli["status"] == "ready"

    assert main(["--store", str(store_path), "rehearse", "rehearse-demo", "--no-ocr", "--no-image"]) == 1
    reh_cli = json.loads(capsys.readouterr().out)
    assert reh_cli["counts"]["missing"] == 1


def test_macro_versioning_diff_rollback_and_crash_safe_resume(tmp_path, capsys) -> None:
    store_path = tmp_path / "ver.json"
    store = MacroStore(store_path)
    btn = make_element(
        role="button",
        name="Like",
        automation_id="likeBtn",
        runtime_id="r:l1",
        x=10,
        y=10,
        width=80,
        height=32,
        value=TOGGLE_OFF,
    )
    nxt = make_element(
        role="button",
        name="Next",
        automation_id="nextBtn",
        runtime_id="r:n1",
        x=120,
        y=10,
        width=80,
        height=32,
    )
    step1 = MacroStep(
        step_index=1,
        action="click",
        x=50,
        y=26,
        anchor=UIAElementAnchor.from_element(btn, pressed_before=TOGGLE_OFF),
        post_condition=UIAPostCondition(expected_toggle_after=TOGGLE_ON),
        post_delay_ms=0,
    )
    step2 = MacroStep(step_index=2, action="click", x=160, y=26, anchor=UIAElementAnchor.from_element(nxt), post_delay_ms=0)
    macro = UserMacro.new("ver-demo", steps=[step1, step2])
    store.save(macro, reason="create")
    rev1 = compute_macro_revision(macro)

    # Save modified version -> versions & diff track it
    macro.steps.append(MacroStep(step_index=3, action="type_text", text="password=topsecret"))
    store.save(macro, reason="edit")
    versions = store.list_versions(macro.macro_id)
    assert len(versions) == 2
    assert versions[0]["reason"] == "edit"
    # Secret redacted inside persisted version history
    v2_saved = store.get_version(macro.macro_id, versions[0]["version_id"])
    assert "topsecret" not in v2_saved.steps[2].text

    assert main(["--store", str(store_path), "versions", "ver-demo"]) == 0
    vers_out = json.loads(capsys.readouterr().out)
    assert len(vers_out["versions"]) == 2

    assert main(["--store", str(store_path), "diff", "ver-demo", "--from", "1"]) == 0
    diff_out = json.loads(capsys.readouterr().out)
    assert diff_out["added_steps"] == [3]

    assert main(["--store", str(store_path), "rollback", "ver-demo", "--version", "1"]) == 0
    rb_out = json.loads(capsys.readouterr().out)
    assert rb_out["ok"] is True
    restored = store.require("ver-demo")
    assert compute_macro_revision(restored) == rev1

    # Corrupt .versions.json recovers gracefully without breaking saves
    store.versions_path().write_text("{corrupt", encoding="utf-8")
    store.save(restored, reason="after-corrupt")
    assert store.versions_path().with_name(f"{store.versions_path().name}.corrupt").is_file()

    # Revision-safe resume rejects modified macro unless allow_modified_macro=True
    store.save_paused_state(
        {
            "macro_id": restored.macro_id,
            "macro_name": restored.name,
            "macro_revision": "0000000000000000",
            "phase": "before_action",
            "paused_on_step": 1,
            "resume_from_step": 1,
            "options": {},
        }
    )
    backend = FakeBackend([btn, nxt])
    driver = FakeDriver()
    rep = MacroReplayer(backend=backend, driver=driver, store=store)
    mod_res = rep.resume_paused_replay()
    assert mod_res.status == "failed" and mod_res.reason == "macro_modified_since_pause"
    assert store.load_paused_state() is not None

    # In-flight crash simulation: post-condition NOT met -> pauses with uncertain_inflight_step
    class _CrashDriver(FakeDriver):
        def click(self, x: int, y: int, *, button: str = "left") -> None:
            super().click(x, y, button=button)
            raise RuntimeError("simulated mid-click crash")

    store.clear_paused_state()
    rep_crash = MacroReplayer(backend=backend, driver=_CrashDriver(), store=store)
    try:
        rep_crash.replay(restored, step_timeout_ms=10, post_verify_timeout_ms=0)
    except RuntimeError:
        pass
    paused = store.load_paused_state()
    assert paused is not None and paused["phase"] == "dispatched"

    rep_rec = MacroReplayer(backend=backend, driver=FakeDriver(), store=store)
    unc = rep_rec.resume_paused_replay()
    assert unc.status == "paused" and unc.reason == "uncertain_inflight_step"

    # Now live toggle IS already ON -> resume verifies it independently and skips duplicate click!
    btn.value = TOGGLE_ON
    drv_ok = FakeDriver()
    rep_ok = MacroReplayer(backend=backend, driver=drv_ok, store=store)
    ok_res = rep_ok.resume_paused_replay()
    assert ok_res.ok is True
    assert any(e["event"] == "inflight_verified_already_applied" for e in ok_res.log)
    assert len([e for e in drv_ok.events if e["type"] == "click"]) == 1
    assert drv_ok.events[0] == {"type": "click", "x": 160, "y": 26, "button": "left"}


def test_new_v090_modules_do_not_import_tkinter() -> None:
    import importlib

    for mod in ("uia_anchor.pre_click", "uia_anchor.rehearsal"):
        importlib.import_module(mod)
    assert "tkinter" not in sys.modules or mod not in sys.modules  # safe inside pytest


def test_role_ordinal_prevents_false_ambiguity_in_replayer_and_rehearsal(tmp_path) -> None:
    b1 = make_element(role="button", name="Lưu", automation_id="", runtime_id="", x=10, y=10, width=80, height=32)
    b2 = make_element(role="button", name="Lưu", automation_id="", runtime_id="", x=10, y=80, width=80, height=32)
    backend = FakeBackend([b1, b2])
    anchor = UIAElementAnchor(role="button", name="Lưu", role_ordinal=2)
    step = MacroStep(step_index=1, action="click", x=50, y=96, anchor=anchor, post_delay_ms=0)

    expl = explain_step_target(backend, step, check_obstruction=False)
    assert expl["ambiguous"] is False
    assert expl["status"] == "ready"
    assert expl["planned_point"] == [50, 96]

    driver = FakeDriver()
    rep = MacroReplayer(backend=backend, driver=driver, store=MacroStore(tmp_path / "ord.json"))
    res = rep.replay(UserMacro.new("ord-demo", steps=[step]), strict_ambiguity=True, step_timeout_ms=10)
    assert res.ok is True
    assert driver.events == [{"type": "click", "x": 50, "y": 96, "button": "left"}]


def test_nested_gui_path_helpers_and_cli_explain_path(tmp_path, monkeypatch, capsys) -> None:
    from uia_anchor.gui_logic import (
        apply_step_edits_at_path,
        duplicate_step_at_path,
        get_step_at_path,
        parse_step_path_label,
    )

    nested_btn = make_element(role="button", name="Confirm", automation_id="btnC", runtime_id="r:c", x=10, y=10, width=90, height=32)
    macro = UserMacro.new(
        "nested-paths",
        steps=[
            MacroStep(action="set_var", var_name="k", var_value="1"),
            MacroStep(
                action="if",
                condition={"type": "var_equals", "var": "k", "value": "1"},
                then_steps=[
                    MacroStep(action="click", x=55, y=26, anchor=UIAElementAnchor.from_element(nested_btn)),
                ],
                elif_branches=[
                    {
                        "condition": {"type": "var_equals", "var": "k", "value": "2"},
                        "steps": [MacroStep(action="type_text", text="branch2")],
                    }
                ],
            ),
        ],
    )
    assert get_step_at_path(macro, (1, "then", 0)).anchor.name == "Confirm"
    duplicate_step_at_path(macro, (1, "then", 0))
    assert len(macro.steps[1].then_steps) == 2
    apply_step_edits_at_path(macro, (1, "then", 1), {"x": "77"})
    assert macro.steps[1].then_steps[1].x == 77
    assert macro.steps[1].then_steps[0].x == 55

    step_found, norm = parse_step_path_label(macro, "2.then[1]")
    assert step_found is not None and norm == "2.then[1]"
    step_elif, norm_elif = parse_step_path_label(macro, "2.elif[1][1]")
    assert step_elif is not None and step_elif.text == "branch2" and norm_elif == "2.elif[1][1]"

    store_path = tmp_path / "np.json"
    MacroStore(store_path).save(macro)
    monkeypatch.setattr("uia_anchor.cli.WindowsUIABackend", lambda: FakeBackend([nested_btn]))
    assert main(["--store", str(store_path), "explain", "nested-paths", "--path", "2.then[1]", "--no-ocr", "--no-image"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["path"] == "2.then[1]"
    assert out["status"] == "ready"


def test_nested_loop_inflight_crash_recovery_advances_cursor_cleanly(tmp_path) -> None:
    btn_toggle = make_element(
        role="button",
        name="Like",
        automation_id="likeBtn",
        runtime_id="r:lt",
        x=10,
        y=10,
        width=80,
        height=32,
        value=TOGGLE_OFF,
    )
    btn_next = make_element(
        role="button",
        name="Done",
        automation_id="doneBtn",
        runtime_id="r:dn",
        x=120,
        y=10,
        width=80,
        height=32,
    )
    macro = UserMacro.new(
        "loop-crash",
        steps=[
            MacroStep(
                action="loop",
                loop_kind="count",
                loop_count=1,
                max_iterations=3,
                body_steps=[
                    MacroStep(
                        action="click",
                        x=50,
                        y=26,
                        anchor=UIAElementAnchor.from_element(btn_toggle, pressed_before=TOGGLE_OFF),
                        post_condition=UIAPostCondition(expected_toggle_after=TOGGLE_ON),
                        post_delay_ms=0,
                    ),
                    MacroStep(
                        action="click",
                        x=160,
                        y=26,
                        anchor=UIAElementAnchor.from_element(btn_next),
                        post_delay_ms=0,
                    ),
                ],
            )
        ],
    )
    store = MacroStore(tmp_path / "lc.json")
    store.save(macro)
    backend = FakeBackend([btn_toggle, btn_next])

    class _CrashFirstDriver(FakeDriver):
        def click(self, x: int, y: int, *, button: str = "left") -> None:
            super().click(x, y, button=button)
            raise RuntimeError("mid-loop crash")

    rep_crash = MacroReplayer(backend=backend, driver=_CrashFirstDriver(), store=store)
    try:
        rep_crash.replay(macro, step_timeout_ms=10, post_verify_timeout_ms=0)
    except RuntimeError:
        pass
    paused = store.load_paused_state()
    assert paused is not None
    assert paused["phase"] == "dispatched"
    assert isinstance(paused.get("cursor_stack"), list) and len(paused["cursor_stack"]) >= 1

    # Simulate toggle already flipped before crash -> resume skips duplicate click and clicks "Done"
    btn_toggle.value = TOGGLE_ON
    drv_ok = FakeDriver()
    rep_ok = MacroReplayer(backend=backend, driver=drv_ok, store=store)
    res = rep_ok.resume_paused_replay()
    assert res.ok is True
    assert any(e["event"] == "inflight_verified_already_applied" for e in res.log)
    assert drv_ok.events == [{"type": "click", "x": 160, "y": 26, "button": "left"}]


def test_template_interpolation_in_container_and_rehearsal_vars(tmp_path) -> None:
    btn_a = make_element(
        role="button",
        name="Save",
        automation_id="save_a",
        runtime_id="r:sa",
        x=10,
        y=10,
        width=80,
        height=32,
    )
    btn_a.container_name = "Panel A"
    btn_b = make_element(
        role="button",
        name="Save",
        automation_id="save_b",
        runtime_id="r:sb",
        x=200,
        y=10,
        width=80,
        height=32,
    )
    btn_b.container_name = "Panel B"
    backend = FakeBackend([btn_a, btn_b])
    step = MacroStep(
        action="click",
        x=0,
        y=0,
        anchor=UIAElementAnchor(role="button", name="Save", container_name="${panel}", automation_id="save_${suffix}"),
        post_delay_ms=0,
    )
    macro = UserMacro.new("tmpl-grp", steps=[step])
    reh = rehearse_macro(macro, backend=backend, variables={"panel": "Panel B", "suffix": "b"}, check_obstruction=False)
    assert reh["ok"] is True
    assert reh["steps"][0]["planned_point"] == [240, 26]
    assert reh["steps"][0]["container"] == "Panel B"

    driver = FakeDriver()
    rep = MacroReplayer(backend=backend, driver=driver, store=MacroStore(tmp_path / "tg.json"))
    res = rep.replay(macro, variables={"panel": "Panel B", "suffix": "b"}, step_timeout_ms=10)
    assert res.ok is True
    assert driver.events == [{"type": "click", "x": 240, "y": 26, "button": "left"}]


def test_multiscale_dpi_image_matching_and_offset_scaling() -> None:
    import pytest

    np = pytest.importorskip("numpy")
    from uia_anchor.vision_backend import _resize_gray_array, match_arrays_multiscale

    rng = np.random.default_rng(42)
    base_tpl = rng.integers(0, 255, size=(24, 32), dtype=np.uint8).astype(np.float32)
    scaled_tpl = _resize_gray_array(base_tpl, 40, 30)  # 1.25x DPI scale
    screen = np.zeros((100, 120), dtype=np.float32)
    screen[25:55, 40:80] = scaled_tpl
    found = match_arrays_multiscale(screen, base_tpl, min_score=0.80)
    assert found is not None
    x_idx, y_idx, score, mw, mh, best_scale = found
    assert (x_idx, y_idx) == (40, 25)
    assert (mw, mh) == (40, 30)
    assert abs(best_scale - 1.25) < 0.05
    assert score >= 0.85


def test_self_heal_container_sync_validation_and_doctor_modified_flag(tmp_path) -> None:
    from uia_anchor.diagnostics import doctor
    from uia_anchor.self_heal import attempt_self_heal
    from uia_anchor.validation import validate_macro

    # Validation catches bad safe_click_rel and empty condition specs
    bad = UserMacro.new(
        "bad-v09",
        steps=[
            MacroStep(action="click", anchor=UIAElementAnchor(name="Ok", safe_click_rel=[1.5, 0.5])),
            MacroStep(action="if", condition={"type": "ocr_exists", "text": ""}, then_steps=[MacroStep(action="click")]),
            MacroStep(action="if", condition={"type": "uia_exists"}, then_steps=[MacroStep(action="click")]),
        ],
    )
    issues = validate_macro(bad)
    assert any("safe_click_rel" in msg for msg in issues)
    assert any("ocr_exists" in msg for msg in issues)
    assert any("uia_exists" in msg for msg in issues)

    # attempt_self_heal propagates container_name and clears stale safe_click_rel on large resize
    old_anchor = UIAElementAnchor(
        name="Save",
        role="button",
        bbox=BBox(10, 10, 100, 40),
        safe_click_rel=[0.85, 0.5],
    )
    step = MacroStep(action="click", x=60, y=30, anchor=old_anchor)
    big_cand = make_element(
        role="button",
        name="Save",
        automation_id="btnSaveNew",
        runtime_id="r:new",
        x=10,
        y=10,
        width=220,
        height=40,
    )
    big_cand.container_name = "Settings"
    resolved_ocr = UIElement(role="ocr", name="Save", bbox=BBox(10, 10, 220, 40), source="ocr")
    outcome = attempt_self_heal(
        FakeBackend([big_cand]),
        step,
        resolved_ocr,
        (60, 30),
        fallback_confidence=95.0,
    )
    assert outcome.healed is True
    assert old_anchor.container_name == "Settings"
    assert old_anchor.safe_click_rel == []
    assert "safe_click_rel" in outcome.changed_fields

    # doctor reports versions_exists and macro_modified_since_pause
    store = MacroStore(tmp_path / "doc.json")
    macro = UserMacro.new("doc-m", steps=[MacroStep(action="click", x=10, y=10)])
    store.save(macro)
    store.save_paused_state(
        {
            "macro_id": macro.macro_id,
            "macro_name": macro.name,
            "macro_revision": "deadbeefdeadbeef",
            "phase": "dispatched",
            "paused_on_step": 1,
            "reason": "interrupted_inflight",
        }
    )
    rep = doctor(store, backend=FakeBackend([]))
    assert rep["store"]["versions_exists"] is True
    assert rep["store"]["paused"]["phase"] == "dispatched"
    assert rep["store"]["paused"]["macro_modified_since_pause"] is True

