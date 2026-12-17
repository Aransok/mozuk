# SPDX-License-Identifier: AGPL-3.0-or-later
import sys

if sys.argv[1:3] == ["hook", "stop"]:  # before cli: its imports (argparse, ...) cost the Stop hook ~30 ms
    from .live import stop

    raise SystemExit(stop())

from .cli import main  # noqa: E402

raise SystemExit(main())
