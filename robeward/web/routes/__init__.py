"""Route modules, one per area. Each exposes ``router``; register new modules here."""

from robeward.web.routes import (
    core,
    files,
    imports,
    library,
    patterns,
    settings,
    suggest,
    trash,
)

ROUTERS = [
    core.router,
    library.router,
    patterns.router,
    files.router,
    trash.router,
    imports.router,
    settings.router,
    suggest.router,
]
