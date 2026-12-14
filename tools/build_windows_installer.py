"""검증된 Windows 배포 폴더 전체를 사용자별 Inno Setup 설치 실행 파일로 묶는다."""

import json
import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def find_compiler():
    """사용자가 지정한 컴파일러 또는 설치된 Inno Setup 6을 찾는다."""
    if configured := os.environ.get("INNO_SETUP_COMPILER"):
        compiler = Path(configured)
        if not compiler.is_file():
            raise FileNotFoundError(compiler)
        return compiler
    if found := shutil.which("ISCC.exe"):
        return Path(found)
    for variable in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        if base := os.environ.get(variable):
            directory = Path(base) / "Programs" if variable == "LOCALAPPDATA" else Path(base)
            compiler = directory / "Inno Setup 6" / "ISCC.exe"
            if compiler.is_file():
                return compiler
    raise FileNotFoundError("Inno Setup 6 ISCC.exe not found. Install the compiler or set INNO_SETUP_COMPILER.")


if __name__ == "__main__":
    build = ROOT / "dist" / "강써치-Windows-x64" / "BUILD.json"
    version = json.loads(build.read_text(encoding="utf-8"))["packages"]["gangsearch"]
    subprocess.run([str(find_compiler()), "/Qp", f"/DProductVersion={version}",
                    str(ROOT / "tools/windows_installer.iss")], cwd=ROOT, check=True)
