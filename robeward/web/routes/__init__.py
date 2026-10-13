"""Route modules. Each exposes `router`; add new ones to ROUTERS."""

from robeward.web.routes import core

ROUTERS = [core.router]
