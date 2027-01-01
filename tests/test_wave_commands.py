"""Exercise same-screen waveform commands via the two real quick find widgets."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog

from simulform.signals.lab import recipe, run_lab
from simulform.signals.pointwaves import Curve, Reading
from simulform.ui.lab import SignalLab
from simulform.ui.main import Window
from simulform.ui.wave_settings import SettingsDialog


@pytest.fixture
def home(app):
    w = Window(False)
    w.resize(1210, 760)
    w.show()
    w.activateWindow()
    app.processEvents()
    yield w
    w.waves.channel_popup.hide()
    w.waves.difference_popup.hide()
    w.waves.tools_menu.hide()
    w.waves.shutdown()
    w.close()


def choose(owner, term):
    q = owner.quick
    q.begin(term)
    assert q.matches and not q.matches[0].blocked, (term, q.detail.text())
    title = q.matches[0].title
    QTest.keyClick(q, Qt.Key_Return)
    return title


def test_split_controls_choose_layout_and_preserve_points(home):
    w, panel = home, home.waves
    assert panel.isHidden()
    choose(w, "Ctrl+4")
    assert not panel.isHidden()
    for label, value in (("左右分屏", "horizontal"), ("上下同屏", "vertical"), ("自动分屏", "auto")):
        choose(w, label)
        assert w.deck.preference == value
    for label in ("清空", "复位同屏", "测点通道", "重算波形", "两点压差"):
        w.quick.begin(label)
        assert "板图" in w.quick.matches[0].blocked
    w.quick.dismiss()
    capture = run_lab(recipe("tdr"))
    for n, name in enumerate(("U1.8", "J4.4"), 1):
        pad = w.project.board.pad(name)
        panel.add(pad, 0, pad.pos, refresh=False)
        key = "V(TX)" if n == 1 else "V(RX)"
        curve = Curve(key, capture.x, capture.values[key], "V", "TDR")
        panel.readings[n] = Reading("TDR", (curve,), capture=capture)
    panel.draw()
    assert choose(w, "P2-P1") == "测点差值"
    assert panel.difference_popup.isVisible()
    assert {a.text()[:7] for a in panel.difference_popup.actions()} == {"P1 − P2", "P2 − P1"}
    panel.difference_popup.hide()
    for label, expected in (("分轨", True), ("叠加", False)):
        choose(w, label)
        choose(w, label)
        assert panel.scope.separate is expected
    choose(w, "复位同屏")
    for label in ("收起同屏", "关闭同屏"):
        choose(w, label)
        assert panel.isHidden() and len(panel.points) == 2
    choose(w, "定位P1")
    assert panel.isVisible() and panel.active == 1 and w.view.selected is w.project.board.pad("U1.8")
    choose(w, "隐藏P2")
    choose(w, "隐藏P2")
    assert panel.hidden == {2}
    choose(w, "显示P2")
    assert not panel.hidden
    choose(w, "P2通道")
    assert panel.channel_popup.isVisible() and panel.active == 2
    panel.channel_popup.hide()
    choose(w, "删除P1")
    assert panel.channel_popup.activeAction().text() == "移除此测点"
    panel.channel_popup.hide()
    choose(w, "清空波形测点")
    assert panel.tools_menu.activeAction().text() == "清空波形测点"
    panel.tools_menu.hide()
    assert set(panel.points) == {1, 2}


def test_wave_settings_locate_actual_editors_without_applying(home, monkeypatch):
    fields = []

    def inspect(dialog):
        control = dialog.focusWidget()
        fields.append("load" if control == dialog.load else control.objectName())
        return QDialog.Rejected

    monkeypatch.setattr(SettingsDialog, "exec", inspect)
    before = home.waves.settings
    for title in (
        "供电阶跃每路去耦电容",
        "供电上升时间",
        "线路测试阶跃幅度",
        "线路测试全幅上升时间",
        "线路测试驱动内阻",
        "线路测试接收端负载",
        "线路测试负载电阻",
    ):
        choose(home, title)
    assert fields == ["capacitance_f", "rise_s", "voltage", "edge_s", "driver_ohm", "load", "receiver_ohm"]
    assert home.waves.settings == before
    choose(home, "选择来源")
    assert home.waves.source.view().isVisible()
    home.waves.source.hidePopup()


def test_lab_prefers_its_link_over_the_home_toggle(home, app):
    d = SignalLab(home, "tdr", autorun=False)
    d.show()
    d.activateWindow()
    app.processEvents()
    try:
        for term in ("同屏", "板图同屏", "板图与波形同屏", "Ctrl+4"):
            d.quick.begin(term)
            hit = d.quick.matches[0]
            assert hit.title == "板图同屏" and "时域" in hit.blocked
            QTest.keyClick(d.quick, Qt.Key_Return)
            assert not d.link_requested and home.waves.isHidden()
        d.last_data = recipe("tdr")
        d.last_data["routes"] = {"LINE": {"source": "U1.8", "destination": "J4.4"}}
        capture = run_lab(d.last_data, home.project)
        d.results.set_capture(capture)
        d.link.setEnabled(True)
        d.invalidate()
        d.quick.begin("同屏")
        assert d.quick.matches[0].blocked
        d.results.set_capture(capture)
        d.link.setEnabled(True)
        assert choose(d, "Ctrl+4") == "板图同屏"
        assert d.link_requested and d.isHidden() and home.waves.isVisible()
        assert home.waves.source.currentData() == "live" and home.waves.live.capture is capture
        assert home.waves.points[1].obj is home.project.board.pad("J4.4")
    finally:
        d.close()
