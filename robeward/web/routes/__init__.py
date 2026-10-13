"""Route modules. Each exposes `router`; add new ones to ROUTERS."""

from robeward.web.routes import core, files, patterns, settings, suggest, trash

ROUTERS = [core.router, patterns.router, files.router, suggest.router, trash.router,
           settings.router]
