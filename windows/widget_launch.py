"""Install the bundled market widget on demand and pass only a loopback port."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

NAME = "CS2Radar-Widget-x64.exe"


def bundled():
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / NAME
    return Path(__file__).resolve().parents[1] / "widget" / "out" / NAME


def install():
    # A stable copy survives the one-file launcher's temporary directory.
    source = bundled()
    folder = Path(os.environ["LOCALAPPDATA"]) / "CS2RadarWidget" / "bin"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / NAME
    image = source.read_bytes()
    if dest.is_file() and dest.read_bytes() == image:
        return dest
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as handle:
        temp = Path(handle.name)
        handle.write(image)
    try:
        temp.replace(dest)
    finally:
        temp.unlink(missing_ok=True)
    return dest


def launch(port):
    executable = install()
    return subprocess.Popen([str(executable), f"--dashboard={int(port)}"],
                            cwd=executable.parent, close_fds=True)
