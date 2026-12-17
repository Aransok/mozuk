"""Re-record the terminal demo: python docs/demo/record.py

Builds the recorder image (docs/demo/Dockerfile), runs demo.tape inside a Linux
container on a synthetic dataset only, then copies demo.gif and demo.mp4 into
docs/assets/. Needs Docker. The container sees src/ and pyproject.toml read-only,
docs/demo/ read-only and a fresh temp folder for the output; nothing else from
this machine (no home folder, no ~/.claude, no ~/.mozuk).

To add a scene, add commands to demo.tape (and data to make_dataset.py) and re-run.
"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
ASSETS = REPO / "docs" / "assets"
IMAGE = "mozuk-demo-recorder"
OUTPUTS = ("demo.gif", "demo.mp4")
MAX_GIF = 5 * 1024 * 1024


def run(cmd):
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True)


def main():
    run(["docker", "build", "-t", IMAGE, "-f", str(HERE / "Dockerfile"), str(HERE)])
    with tempfile.TemporaryDirectory(prefix="mozuk-demo-") as out:
        run(["docker", "run", "--rm", "--hostname", "demo", "--shm-size", "512m", "-w", "/out",
             "-v", f"{REPO / 'src'}:/src/src:ro",
             "-v", f"{REPO / 'pyproject.toml'}:/src/pyproject.toml:ro",
             "-v", f"{HERE}:/demo:ro",
             "-v", f"{out}:/out",
             IMAGE, "/demo/demo.tape"])
        for name in OUTPUTS:
            src = Path(out) / name
            if not src.is_file():
                sys.exit(f"record: {name} was not produced")
            shutil.copyfile(src, ASSETS / name)
            print(f"record: {ASSETS / name} ({src.stat().st_size / 1024:.0f} KB)")
    if (ASSETS / "demo.gif").stat().st_size > MAX_GIF:
        sys.exit("record: demo.gif is over 5 MB; shorten the tape or lower Framerate")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
