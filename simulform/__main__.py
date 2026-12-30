"""Desktop entry point and headless, reproducible batch commands."""

import argparse
import json
import sys
from pathlib import Path

from . import __version__


def load_project(name, key=None):
    from .demo import reference_board
    from .importer import read_board
    from .project import Project

    if name in ("demo", "reference"):
        return Project.create(None if name == "demo" else reference_board())
    if Path(name).suffix.lower() == ".sform":
        return Project.load(name)
    return Project.create(read_board(name, key))


def execute(args):
    if args.output is None and (args.run or args.project or args.ki or args.signal):
        from .cli_output import default_output

        args.output = default_output(project=bool(args.project))
    if args.sweep is not None:
        if not args.signal or args.signal in ("list", "project", "all"):
            raise ValueError("请用 --signal 指定一个实验，再用 --sweep 指定参数和数值")
        from .signals.sweep import cli as sweep

        return sweep(args.signal, args.sweep, args.output, args.design)
    if args.check_engines:
        from .engines import diagnose

        return diagnose(args.check_engines)
    if args.install_engine:
        from .firmware.packages import install

        print(install(args.install_engine))
        return 0
    if args.pic_worker:
        from .firmware import pic_worker

        return pic_worker.main()
    if args.lab:
        from .ui.lab import launch_lab

        return launch_lab(args.lab, args.design, args.smoke)
    if args.signal:
        from .signals.lab import cli

        return cli(args.signal, args.output, args.design)
    if args.worker:
        from .batch import worker

        return worker(args.worker)
    if args.inspect:
        from .importer import open_design

        d = open_design(args.inspect)
        if args.key or len(d.boards) == 1:
            info = d.read(args.key).summary()
        else:
            info = [dict(name=s.title, key=s.key) for s in d.boards]
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    if args.run or args.project or args.ki:
        from .batch import solve_cases
        from .cli_output import OutputFolder, require_unused
        from .results import export_reports, summary_row

        project = load_project(args.run or args.project or args.ki, args.key)
        if args.cases:
            from .project import read_cases

            rows = json.loads(Path(args.cases).read_text("utf-8-sig"))
            project.cases = read_cases(rows, project.board if args.project else None)
            project.index = 0
        dest = Path(args.output)
        if args.project:
            require_unused(dest)
            project.save(dest)
            print(project.path)
            return 0
        from .project import protect_inputs

        sources = (project.board.source, project.path, args.cases)
        if args.ki:
            from .kipi import write_ki

            names = ("board.kipi.json", "board.kipi-setup.yml")
            protect_inputs(sources, (dest / name for name in names))
            with OutputFolder(dest, names).stage() as draft:
                files = write_ki(project.board, project.case, draft)
            print(*(dest / f.name for f in files))
            return 0
        if project.board.source and not project.path and not args.cases:
            raise ValueError("请先在桌面程序设置电源和负载，或通过 --cases 提供工况")
        # Cases are numbered by successful solves. Reserve every possible
        # destination before running, even if an earlier case later fails.
        if dest.is_dir():
            names = (
                "run.json",
                "fields.npz",
                "temperature-c.csv",
                "loads.csv",
                "branches.csv",
                "probes.csv",
                "hotspots.csv",
                "load-steps.csv",
            )
            protect_inputs(sources, (dest / "report.html", dest / "comparison.csv"))
            protect_inputs(
                sources,
                (dest / f"case-{i:02d}" / name for i in range(1, len(project.cases) + 1) for name in names),
            )
        target = OutputFolder(dest, ("report.html", "comparison.csv"), numbered="case")
        out = []
        errors = solve_cases(project, range(len(project.cases)), lambda i, r: out.append(r))
        if out:
            with target.stage() as draft:
                report = export_reports(draft, out, project.board)
            print(dest / report.name)
            for run in out:
                print(json.dumps(summary_row(run), ensure_ascii=False))
        for i, message in errors.items():
            print(project.cases[i].name, message, file=sys.stderr)
        return int(bool(errors))
    from .ui.main import launch

    return launch(args.file, smoke=args.smoke)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf8")
    p = argparse.ArgumentParser(prog="simulform", description="Simulform · 离线 PCB 仿真")
    p.add_argument("--version", action="version", version=f"Simulform {__version__}", help="显示程序版本")
    p.add_argument("file", nargs="?", help="打开板图、.sform、Touchstone 或电路网表")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--inspect", metavar="FILE", help="列出工程板图或打印板图摘要")
    group.add_argument("--run", metavar="PROJECT", help="运行 demo、reference 或 .sform，并导出报告")
    group.add_argument("--project", metavar="FILE", help="生成独立 .sform 文件")
    group.add_argument("--ki", metavar="PROJECT", help="导出 KiPI 的板图和工况")
    group.add_argument(
        "--install-engine",
        metavar="FILE",
        help="校验本地 Renode 或 PICSimLab 发行包并解压到程序的 engines 目录",
    )
    group.add_argument(
        "--check-engines",
        nargs="?",
        const="core",
        choices=[
            "list",
            "core",
            "all",
            "board",
            "spice",
            "signals",
            "local",
            "renode",
            "picsimlab",
            "openems",
        ],
        help="检查本地组件，list 只显示路径，core 自检基础组件，all 包括已配置的可选组件",
    )
    group.add_argument("--pic-worker", action="store_true", help=argparse.SUPPRESS)
    group.add_argument("--worker", help=argparse.SUPPRESS)
    group.add_argument(
        "--signal",
        metavar="EXPERIMENT",
        help="运行信号样例、Touchstone、网表或实验 JSON，list 列举，all 运行所有样例，project 运行工程中的实验",
    )
    group.add_argument(
        "--lab",
        nargs="?",
        const="step",
        metavar="EXPERIMENT",
        help="在信号与电路界面打开样例、Touchstone、网表或 JSON",
    )
    p.add_argument(
        "--sweep", metavar="NAME=V1,V2", help="配合 --signal 运行 2 至 8 组参数，list 列出可选参数"
    )
    p.add_argument("--design", help="实验所引用的 .sform 工程")
    p.add_argument("--smoke", help=argparse.SUPPRESS)
    p.add_argument("--key", help="工程中的板名或板图编号")
    p.add_argument("--cases", help="使用 JSON 工况列表")
    p.add_argument(
        "-o", "--output", help="导出到新目录或新 .sform 文件。省略时在 output 下自动选用空闲名称"
    )
    a = p.parse_args(argv)
    try:
        return execute(a)
    except (ValueError, RuntimeError, OSError) as e:
        if sys.stderr:
            print(str(e), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
