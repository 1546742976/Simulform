"""The home search and the experiment library must rank the same query alike."""

from dataclasses import dataclass

import pytest

from simulform.ui.search import normalized, rank, ranked


@dataclass
class Item:
    title: str
    aliases: tuple[str, ...] = ()
    detail: str = ""


def test_normalize_preserves_chinese_and_model_numbers():
    assert normalized("Ｉ２Ｃ · 上拉") == normalized("i²c上拉") == "i2c上拉"
    assert normalized("ＲＳ－４８５") == "rs485"
    assert normalized("Ctrl + Shift + L") == "ctrlshiftl"


@pytest.mark.parametrize(
    ("query", "title"),
    [
        ("电热", "电气与热参数"),
        ("电流度", "查看电流密度"),
        ("参数调", "参数与工况调整"),
        ("I2C上拉", "I²C · 开漏与上拉"),
        ("上拉　i²c", "I2C · 开漏与上拉"),
        ("usb2", "USB 2.0 HS · 480 Mb/s"),
        ("ＵＢＳ", "USB 2.0 HS"),
        ("SPi", "SPI · 时钟与数据"),
        ("RS485", "RS-485 · 双端终端"),
        ("vltg", "Voltage drop"),
        ("hlp", "Help"),
        ("hepl", "Help"),
        ("uatr", "UART · 串口"),
        ("curent", "current"),
        ("currennt", "current"),
        ("currext", "current"),
        ("tuchstnoe", "Touchstone"),
    ],
)
def test_shortcuts_typing_errors_and_mixed_queries(query, title):
    assert rank(query, title) > 0


@pytest.mark.parametrize(
    ("query", "title"),
    [
        ("Ｉ３Ｃ", "I²C · 开漏与上拉"),
        ("rs486", "RS-485"),
        ("rs45", "RS-485"),
        ("stm32f407", "STM32F401 · Discovery"),
        ("usb3", "USB 2.0 HS"),
        ("SBI", "SPI · 时钟与数据"),
        ("DDR", "divider"),
        ("IR", "pair"),
        ("CAN", "chuan kou"),
        ("CAN", "cai yang"),
        ("CAN", "cha fen"),
        ("CSV", "ESP32-C3 · RISC-V"),
        ("SPI", "ngspice"),
        ("sine", "贴片天线 · Altium Designer"),
        ("EDA", "eye diagram"),
        ("X", "电气与热参数"),
        ("流电", "电流密度"),
        ("压降", "电压 电流 频率 扫描 降低温度"),
        ("xxxxqqq", "串扰 · 电感"),
        ("…？", "全部"),
        ("a" * 257, "a" * 270),
    ],
)
def test_rejects_unrelated_titles_and_other_model_numbers(query, title):
    assert rank(query, title) is None


def test_words_can_match_different_fields_but_all_are_required():
    case = Item("查看电压降", ("ya jiang", "ir drop", "dian ya"), "比较负载和铜厚")
    for query in ("yj", "yajiang", "yajiagn", "ya jiang", "dianya", "电降 铜厚", "负载 ir", "IR DROP 铜厚"):
        assert ranked(query, [case]) == [case]
    assert not ranked("压降 地网", [case])
    assert rank("ir", "电压降", ("保存", "ir drop")) is not None
    assert rank("irdrop", "电压降", ("ir", "drop")) is None


def test_long_descriptions_do_not_fabricate_matches():
    assert rank("spi", "RC 充电", detail="网表 ngspice 电容 充电") is None
    assert rank("电流", "UART", detail="电容与回流") is None
    assert rank("SPI", "串行总线", detail="PCB SPI 时钟") > 0
    assert rank("回波损耗", "Touchstone", detail="史密斯图 smith S 参数 回波损耗 阻抗") > 0


def test_exact_names_and_aliases_beat_prefix_skips_typos_and_details():
    entries = [
        Item("电流", detail="Help"),
        Item("Heap"),
        Item("Healp"),
        Item("Helpful"),
        Item("帮助", ("help",)),
        Item("Help"),
    ]
    assert ranked("heLP", entries) == entries[::-1]
    c3 = Item("ESP32-C3 · RISC-V", ("esp32c3",))
    lx6 = Item("ESP32 · Xtensa LX6", ("esp32",))
    assert ranked("esp32", [c3, lx6]) == [lx6, c3]
    assert ranked("ESP32 C3", [lx6, c3]) == [c3]
    split = Item("ir", ("drop",))
    phrase = Item("压降", ("ir drop",))
    assert ranked("ir drop", [split, phrase]) == [phrase, split]


def test_ranking_an_iterator_is_stable_and_returns_the_original_objects():
    saved = Item("双芯片 · 交叉反馈")
    example = Item("双芯片 · 交叉反馈")
    third = Item("低通扫频")
    assert rank(" \t　", "双芯片") == 0
    assert ranked("\n", iter([third, saved, example])) == [third, saved, example]
    hits = ranked("交叉", iter([saved, third, example]))
    assert len(hits) == 2 and hits[0] is saved and hits[1] is example


def test_modified_shortcuts_do_not_autocorrect_to_other_commands():
    save = Item("保存", ("Ctrl+S",))
    theme = Item("切换深浅主题", ("Ctrl+Shift+L",))
    window = Item("窗口", ("window", "Ctrl+O"))
    entries = [save, window, theme]
    for q in ("Ctrl+W", "ctrl w", "ＣＴＲＬ　＋　Ｗ", "ctrl+l", "ctrl+shift+k"):
        assert not ranked(q, entries)
    assert ranked("ctrl", entries) == entries
    assert ranked("ctrl+shift", entries) == [theme]
    assert ranked("ctrl + shift", entries) == [theme]
    assert ranked("Ctrl + S", entries) == [save]
    assert ranked("ctrl shift l", entries) == [theme]
    assert ranked("alti", [Item("Altium Designer")])
