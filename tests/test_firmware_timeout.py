"""Exercise worker deadlines and output limits with local short-lived processes."""

import os
import sys

import pytest

from simulform.board import DesignError
from simulform.firmware import renode, runner
from simulform.firmware.images import STM
from simulform.firmware.plant import RCNode


@pytest.fixture
def children(monkeypatch):
    processes = []
    launch = runner.subprocess.Popen

    def track(*args, **kwargs):
        child = launch(*args, **kwargs)
        processes.append(child)
        return child

    monkeypatch.setattr(runner.subprocess, "Popen", track)
    yield processes
    for child in processes:
        if child.poll() is None:
            child.kill()
            child.wait()


def execute(folder, code, cancel=None, timeout=10):
    return runner.run_worker([sys.executable, "-I", "-S", "-B", "-c", code], folder, cancel, timeout)


def test_worker_timeout_reports_deadline_and_reaps_process(tmp_path, children):
    with pytest.raises(DesignError, match="超时.*0[.]1 秒.*负载") as exc:
        execute(tmp_path, "import time; time.sleep(30)", timeout=0.1)
    assert "日志" not in str(exc.value)
    assert len(children) == 1 and children[0].returncode not in (None, 0)


def test_worker_cancel_before_or_after_launch(tmp_path, children):
    with pytest.raises(DesignError, match="取消"):
        execute(tmp_path, "pass", cancel=lambda: True)
    assert not children
    with pytest.raises(DesignError, match="取消"):
        execute(tmp_path, "import time; time.sleep(30)", cancel=lambda: bool(children))
    assert len(children) == 1 and children[0].returncode not in (None, 0)


@pytest.mark.parametrize("fast_exit", [False, True])
def test_worker_rejects_oversized_log_even_if_already_exited(tmp_path, children, monkeypatch, fast_exit):
    code = "import os, time; os.lseek(1, 8_000_000, 0); os.write(1, b'x')"
    if fast_exit:
        launch = runner.subprocess.Popen

        def completed(*args, **kwargs):
            child = launch(*args, **kwargs)
            assert child.wait(timeout=10) == 0
            return child

        monkeypatch.setattr(runner.subprocess, "Popen", completed)
    else:
        code += "; time.sleep(30)"
    with pytest.raises(DesignError, match="日志.*8 MB") as exc:
        execute(tmp_path, code)
    assert "超时" not in str(exc.value)
    assert len(children) == 1 and children[0].returncode is not None
    assert (children[0].returncode == 0) == fast_exit


def test_log_limit_is_inclusive_and_exit_diagnostic_survives(tmp_path):
    code = "import os; os.lseek(1, 7_999_996, 0); os.write(1, b'done')"
    assert execute(tmp_path, code).endswith("done")
    with pytest.raises(DesignError, match="异常退出 [(]9[)]") as exc:
        execute(tmp_path, "print('invalid program'); raise SystemExit(9)")
    assert "invalid program" in str(exc.value)


def test_renode_uses_private_history_and_still_requires_complete_timeline(tmp_path, monkeypatch):
    monkeypatch.setattr(renode, "find_renode", lambda: tmp_path / "renode")
    monkeypatch.setattr(renode, "description", lambda *_: "test")

    def without_timeline(argv, folder, cancel, timeout, extra_env):
        assert timeout == 300
        assert argv[-2:] == ["--execute", "include @case.resc"]
        assert (folder / "case.resc").is_file()
        config = argv[argv.index("--config") + 1]
        assert config.parent == folder
        assert config.read_text("utf8").splitlines() == [
            "[general]",
            f"history-path = {folder.resolve() / 'monitor.history'}",
        ]
        return "no clock"

    monkeypatch.setattr(renode, "run_worker", without_timeline)
    with pytest.raises(DesignError, match="未完成时间同步"):
        renode.simulate(STM, b"test", 0, RCNode(1, 0.3, 0.5, True), 100, 10)


@pytest.mark.external
def test_renode_two_chip_check_with_spaces_and_chinese_in_temp_path(tmp_path, monkeypatch):
    from simulform.engines import check

    if os.environ.get("SIMULFORM_TEST_RENODE") != "1":
        pytest.skip("Set SIMULFORM_TEST_RENODE=1 with Renode 1.17.1 available")
    folder = tmp_path / "固件 复测"
    folder.mkdir()
    monkeypatch.setattr(renode.tempfile, "tempdir", str(folder))
    assert check("renode")
    assert not list(folder.glob("simulform-elf-*"))
