# Demo recorder: VHS plus Python, restic and mozuk's runtime deps.
# mozuk itself is installed at record time from a read-only mount of src/.
FROM ghcr.io/charmbracelet/vhs:latest

RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-venv restic \
 && rm -rf /var/lib/apt/lists/*

RUN python3 -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir hatchling "zstandard>=0.22" "keyring>=25" keyrings.alt "numpy>=1.26"
