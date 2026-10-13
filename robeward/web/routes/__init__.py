"""Route modules. Each exposes `router`; add new ones to ROUTERS."""

from robeward.web.routes import (
    core,
    files,
    imports,
    library,
    patterns,
    preview,
    projector,
    settings,
    suggest,
    trash,
)

ROUTERS = [core.router, library.router, patterns.router, files.router, suggest.router,
           trash.router, settings.router, imports.router, preview.router, projector.router]
