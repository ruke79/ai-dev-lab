"""domain-rag の仮想環境の python で動かし直す — `python3 stage3.py …` と打っても、必要なパッケージが見つかるように。

探す順: 環境変数 DR_VENV → このチェックアウトの domain-rag/.venv → git の worktree の元になっているチェックアウトの domain-rag/.venv
→ リポジトリ直下(または元のチェックアウト)の .env に書かれた DR_VENV。見つからなければ、そのまま進む(足りないパッケージのエラーが出る)。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _roots() -> list[Path]:
    roots = [ROOT]
    try:      # worktree なら、元のチェックアウトにある仮想環境を使う
        common = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                capture_output=True, text=True, timeout=5).stdout.strip()
        if common and Path(common).parent != ROOT:
            roots.append(Path(common).parent)
    except (OSError, subprocess.SubprocessError):
        pass
    return roots


def _from_env_file(root: Path) -> str | None:
    try:
        for line in (root / ".env").read_text(encoding="utf-8").splitlines():
            if line.startswith("DR_VENV="):
                return line.split("=", 1)[1].strip().strip("'\"")
    except OSError:
        pass
    return None


def ensure() -> None:
    if os.environ.get("_E04_VENV"):          # もう動かし直した
        return
    try:
        import fastapi, PIL, psycopg  # noqa: F401, E401, I001
        return
    except ImportError:
        pass
    roots = _roots()
    found = [os.environ.get("DR_VENV"), *(str(r / "domain-rag" / ".venv") for r in roots), *(_from_env_file(r) for r in roots)]
    for venv in found:
        python = Path(venv) / "bin" / "python" if venv else None
        if python and python.exists() and Path(venv).resolve() != Path(sys.prefix).resolve():      # python は symlink なので、場所で比べる
            os.environ["_E04_VENV"] = "1"
            os.execv(str(python), [str(python), *sys.argv])
    sys.exit("⛔ 必要なパッケージが見つかりません。domain-rag の仮想環境の python で実行するか、DR_VENV にその場所を指定してください。\n"
             "   例: DR_VENV=/path/to/domain-rag/.venv python3 " + " ".join(sys.argv))
