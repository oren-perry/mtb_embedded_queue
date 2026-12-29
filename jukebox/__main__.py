import logging

from aiohttp import web

from . import config
from .server import make_app

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# Pages hold their connection open for good; waiting for them would only delay a restart.
web.run_app(make_app(), port=config.PORT, print=None, shutdown_timeout=2)
