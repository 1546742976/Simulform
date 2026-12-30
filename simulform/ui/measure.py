"""Import, align and independently evaluate measurements."""

import csv
from pathlib import Path

from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox, QTabWidget

from ..measure import compare, template
from ..results import write_rows
from .exports import new_folder, output_file
from .style import btn, fill_table, label, layout, row, table


def fmt(value):
    return "—" if value is None else f"{value:.7g}"


class Measurements(QDialog):
    def __init__(self, parent, runs):
        super().__init__(parent)
        self.runs = runs
        self.data = []
        self.summary = []
        self.sources = set()
        area = self.screen().availableGeometry()
        compact = area.height() < 640
        self.resize(min(970, area.width() - 40), min(600, area.height() - 40))
        self.setWindowTitle("测量对照与校准")
        l = layout(self, margin=10 if compact else 16, spacing=6 if compact else 12)
        l.addWidget(label("按工况和测点对齐", "title"))
        l.addWidget(
            label(
                "先导出模板，填入读数。用 fit 标记校准工况，用 test 标记独立验证工况。留空的读数会跳过。校准只影响对照表，不改变物理模型。",
                "sub",
                True,
            )
        )
        self.out = btn("导出对照表", "export", self.save)
        self.out.setEnabled(False)
        row(
            l,
            btn("导出模板", "save", self.example),
            btn("导入测量 CSV", "open", self.read, "primary"),
            None,
            self.out,
        )
        self.tabs = QTabWidget()
        self.raw = table(
            ["工况", "测点", "指标", "用途", "单位", "测量", "仿真", "偏差", "偏差 %", "校准后"]
        )
        self.score = table(
            ["指标", "测点", "单位", "校准数", "增益", "偏移", "验证数", "原 RMSE", "校准 RMSE"]
        )
        self.tabs.addTab(self.raw, "读数对照")
        self.tabs.addTab(self.score, "独立验证")
        l.addWidget(self.tabs, 1)
        self.state = label("等待导入。误差按仿真值减去测量值计算。", "sub", True)
        l.addWidget(self.state)
        row(l, None, btn("关闭", fn=self.accept))

    def example(self):
        target, _ = QFileDialog.getSaveFileName(self, "导出模板", "measurements.csv", "CSV (*.csv)")
        if not target:
            return
        try:
            path = output_file(target, ".csv", sources=self.sources)
            write_rows(path, list(template(self.runs)))
            self.state.setText(f"模板已写入 {path}")
        except (ValueError, OSError) as exc:
            self.state.setText(f"模板未导出。{exc}")

    def read(self):
        source, _ = QFileDialog.getOpenFileName(self, "导入测量数据", "", "CSV (*.csv)")
        if source:
            try:
                self.show_file(source)
            except (ValueError, OSError, csv.Error) as exc:
                QMessageBox.warning(self, "数据无法对齐", str(exc))

    def show_file(self, source):
        self.sources.add(Path(source).absolute())
        try:
            self.data, self.summary = compare(source, self.runs)
        except (ValueError, OSError, csv.Error):
            self.data, self.summary = [], []
            self.raw.setRowCount(0)
            self.score.setRowCount(0)
            self.out.setEnabled(False)
            self.state.setText(f"{Path(source).name} 导入失败。请检查测量数据后重新导入。")
            raise
        fill_table(
            self.raw,
            [
                [
                    x["case"],
                    x["point"],
                    x["metric"],
                    x["split"],
                    x["unit"],
                    *[fmt(x[k]) for k in ("measured", "simulated", "error", "relative_pct", "calibrated")],
                ]
                for x in self.data
            ],
        )
        fill_table(
            self.score,
            [
                [
                    x["metric"],
                    x["point"],
                    x["unit"],
                    x["fit_count"],
                    fmt(x["gain"]),
                    fmt(x["offset"]),
                    x["test_count"],
                    fmt(x["rmse"]),
                    fmt(x["post_rmse"]),
                ]
                for x in self.summary
            ],
        )
        n = sum(x["test_count"] for x in self.summary)
        self.state.setText(
            f"{Path(source).name} 已对齐 {len(self.data)} 条读数，其中 {n} 条用于独立验证。验证数为零时不报告精度。"
        )
        self.out.setEnabled(True)

    def save(self):
        if not self.data:
            return
        folder = QFileDialog.getExistingDirectory(self, "选择导出位置")
        if not folder:
            return
        try:
            from datetime import datetime

            path = new_folder(folder, "measure-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
            write_rows(path / "measurements.csv", self.data)
            write_rows(path / "summary.csv", self.summary)
            self.state.setText("已导出 " + str(path))
        except (ValueError, OSError) as exc:
            self.state.setText(f"对照表导出失败。{exc}")
