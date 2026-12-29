"""ops/run-services.sh — 停止は、このスクリプトが起動したサービスだけに効く。"""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "ops" / "run-services.sh"
pytestmark = pytest.mark.skipif(not Path("/proc/self/cmdline").exists(), reason="/proc がない")


@pytest.mark.parametrize("args, stopped", [
    ([], False),                                                    # 再起動のあと、同じ番号を使っている無関係なプロセス
    (["uvicorn", "app", "--port", "8103"], False),                  # 別のサービス
    (["uvicorn", "app", "--port", "8102"], True),
])
def test_stop_checks_what_the_pid_is(tmp_path, args, stopped):
    (tmp_path / "ops").mkdir()
    script = shutil.copy(SCRIPT, tmp_path / "ops")
    run = tmp_path / "build" / "run"
    run.mkdir(parents=True)
    p = subprocess.Popen([sys.executable, "-c", "import time; print('up', flush=True); time.sleep(60)", *args], stdout=subprocess.PIPE)
    try:
        p.stdout.readline()
        (run / "query.pid").write_text(f"{p.pid}\n")
        done = subprocess.run(["bash", script, "stop", "query"], capture_output=True, text=True, timeout=30)
        assert done.returncode == 0, done.stderr
        if stopped:
            p.wait(timeout=5)
        assert (p.poll() is not None) == stopped and not (run / "query.pid").exists()
    finally:
        p.kill()
        p.wait()
        p.stdout.close()
