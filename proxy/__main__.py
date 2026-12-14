"""Start the proxy: python -m proxy"""
from aiohttp import web

from common.jsonlog import configure_logging
from proxy.app import create_app
from proxy.config import ProxyConfig


def main() -> None:
    config = ProxyConfig.from_env()
    configure_logging("proxy", config.log_level)
    web.run_app(create_app(config), host=config.host, port=config.port, access_log=None,
                keepalive_timeout=config.client_keepalive_s, print=None)


if __name__ == "__main__":
    main()
