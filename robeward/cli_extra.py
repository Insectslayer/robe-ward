"""Additional CLI subcommands (import, check, thumbs, reindex).

Each feature module registers its command here so __main__ stays small. A command
function has the signature `(config: Config, args: argparse.Namespace) -> int`.
"""

from __future__ import annotations

import argparse


def register(sub: argparse._SubParsersAction) -> None:
    pass
