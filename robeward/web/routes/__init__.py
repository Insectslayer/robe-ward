"""Route modules. Each exposes `router`; add new ones to ROUTERS."""

from robeward.web.routes import core, files, patterns, preview, projector, suggest

ROUTERS = [core.router, patterns.router, files.router, suggest.router, preview.router,
           projector.router]
