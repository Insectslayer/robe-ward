"""Route modules. Each exposes `router`; add new ones to ROUTERS."""

from robeward.web.routes import core, files, library, patterns, suggest

ROUTERS = [core.router, library.router, patterns.router, files.router, suggest.router]
