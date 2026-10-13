"""Route modules. Each exposes `router`; add new ones to ROUTERS."""

from robeward.web.routes import core, files, imports, patterns, suggest

ROUTERS = [core.router, patterns.router, files.router, suggest.router, imports.router]
