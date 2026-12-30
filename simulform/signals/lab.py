"""Portable lab recipes shared by the desktop and command line."""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..board import DesignError
from ..firmware.feedback import MODELS as FIRMWARE
from ..firmware.pair import PAIR
from .adc import MODELS as ADC
from .antenna import MODELS as ANTENNA
from .bridge import validate_mapping
from .circuit import Experiment, import_cir, simulate
from .compare import compare
from .differential import MODELS as DIFF
from .examples import EXAMPLES, example
from .motor import MODELS as MOTOR
from .rf import MODELS as RF
from .rf import NETWORK_MODELS as RF_FILES
from .rf import ROUTES as RF_ROUTES
from .route import TARGETS as PORTS
from .route import add_provenance, paths_for
from .serial import MODELS as SERIAL
from .si import MODELS as SI
from .si import NETWORK_MODELS as SI_FILES
from .si import ROUTES as SI_ROUTES
from .touchstone import attach_network

PORTS.update(SI_ROUTES)
PORTS.update(RF_ROUTES)
NETWORK_MODELS = set(SI_FILES) | RF_FILES
MODELS = {**MOTOR, **ADC, **SERIAL, **DIFF, **FIRMWARE, "pair": PAIR, **SI, **RF, **ANTENNA}
TITLES = {**EXAMPLES, **{key: m.name for key, m in MODELS.items()}}


def recipe(name):
    if name in EXAMPLES:
        return {"type": "circuit", "config": example(name).data()}
    if name in MODELS:
        return {"type": name, "config": MODELS[name].config()}
    file = Path(name)
    if not file.is_file():
        raise DesignError("请输入样例名、JSON、网表或 Touchstone 文件")
    if file.suffix.lower() in (".cir", ".sp", ".spice", ".net"):
        return {"type": "circuit", "config": import_cir(file).data()}
    if re.fullmatch(r"\.(s\d{1,2}p|ts)", file.suffix, re.IGNORECASE):
        data = recipe("touchstone")
        data["network"] = attach_network(file)
        data["config"]["name"] = file.name[:100]
        return data
    if file.stat().st_size > 16 * 1024 * 1024:
        raise DesignError("信号配置文件不能超过 16 MB")
    raw = json.loads(file.read_text("utf-8-sig"))
    if not isinstance(raw, dict):
        raise DesignError("实验配置必须是 JSON 对象")
    if "circuit" in raw:
        return {"type": "circuit", "config": raw}
    return raw


def run_lab(data, project=None, cancel=None):
    if not isinstance(data, dict):
        raise DesignError("实验需要一个配置对象")
    if not isinstance(data.get("type"), str):
        raise DesignError("实验缺少类别")
    if data.get("network") is not None and data["type"] not in NETWORK_MODELS:
        raise DesignError("此实验不支持导入 Touchstone 文件")
    if data.get("type") == "circuit":
        exp = Experiment.from_data(data.get("config", {}))
        if exp.mapping and not project:
            raise DesignError("电路引用了 PCB 焊盘，请同时打开对应的 .sform 工程")
        board = validate_mapping(exp, project) if project and exp.mapping else None
        result = simulate(exp, cancel=cancel)
        if board:
            result.info["board"] = board
    elif data["type"] in MODELS:
        model = MODELS[data["type"]]
        config = data.get("config", {})
        if not isinstance(config, dict) or not isinstance(config.get("name", model.name), str):
            raise DesignError("实验名称或参数格式无效")
        params = model.values(config.get("params"))
        routes = paths_for(data["type"], project, data.get("routes"), cancel)
        if data.get("firmware") is not None and data["type"] not in FIRMWARE:
            raise DesignError("当前实验不支持加载固件")
        result = model.run(
            {**params, "_routes": routes, "_elf": data.get("firmware"), "_network": data.get("network")},
            project,
            cancel,
        )
        if routes:
            add_provenance(result, routes, data["type"], params)
        result.info.update(
            model=data["type"],
            title=config.get("name", model.name),
            parameters=params,
            conditions=model.about,
        )
    else:
        raise DesignError("未知实验类型")
    if data.get("reference") is not None:
        compare(result, data["reference"])
    return result


def cli(name, output, design=None, all_examples=False):
    from ..cli_output import OutputFolder
    from ..project import Project, protect_inputs, write_json

    app = Project.load(design) if design else None
    if name == "list":
        for k, v in TITLES.items():
            print(k, v)
        return 0
    tasks = {}
    if name == "project":
        if not app or not app.analysis.get("experiments"):
            raise DesignError("请通过 --design 指定已保存信号实验的 .sform")
        for i, experiment in enumerate(app.analysis["experiments"], 1):
            tasks[f"experiment-{i:02d}"] = experiment
    elif name == "all":
        tasks = {k: recipe(k) for k in TITLES}
    else:
        tasks["analysis"] = recipe(name)
    reserved = (
        "experiment.json",
        "solver.cir",
        "capture.json",
        "signals.html",
        "waveforms.csv",
        "metrics.csv",
        "events.csv",
        "comparison.csv",
        "port.csv",
        "channel.csv",
        "eye.csv",
        "rf.csv",
        "smith.svg",
        "eye.svg",
        "polar.svg",
        "response.svg",
        "port.svg",
        "impedance.svg",
        *(f"network.s{i}p" for i in range(1, 17)),
    )
    if Path(output).is_dir():
        # Preserve source-specific diagnostics for replays of previous exports.
        sources = [app.board.source, design] if app else []
        if name not in ("project", "all") and name not in TITLES:
            sources.append(name)
        folders = [Path(output) / k for k in tasks] if len(tasks) > 1 else [Path(output)]
        protect_inputs(sources, (f / n for f in folders for n in reserved))
    if len(tasks) > 1:
        reserved += tuple(tasks)
    target = OutputFolder(output, reserved, numbered="experiment")
    errors = 0
    completed = []
    with target.stage() as draft:
        for key, lab in tasks.items():
            try:
                result = run_lab(lab, app)
            except (ValueError, RuntimeError, OSError, TypeError) as ex:
                errors += 1
                print(key, str(ex))
                continue
            p = result.export(draft / key if len(tasks) > 1 else draft)
            write_json(p.parent / "experiment.json", lab)
            completed.append(
                (result.info["title"], result.info["engine"], len(result.x), p.relative_to(draft))
            )
    for title, engine, samples, path in completed:
        print(title, engine, samples, Path(output) / path)
    return int(errors > 0)
