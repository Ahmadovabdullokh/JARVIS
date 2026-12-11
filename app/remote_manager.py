"""Ленивый запуск remote-сервера и cloudflared.

ПК-приложение больше не поднимает телефонный сервер и туннель на
каждом старте. Они запускаются по требованию: при показе QR или
явном вызове ``remote_start``. Это убирает фоновые reconnect-логи
cloudflared и лишнюю сетевую активность на слабом ноутбуке.
"""

from __future__ import annotations

import threading

from app.logging import get_logger

log = get_logger(__name__)


class RemoteManager:
    def __init__(self, bridge):
        self._bridge = bridge
        self._lock = threading.RLock()
        self._server = None
        self._tunnel = None

    def _remote_config(self):
        from app import config as config_module

        config = config_module.read_config_file()
        remote = config.get("remote")
        return remote if isinstance(remote, dict) else {}

    def status(self):
        with self._lock:
            server = self._server
            tunnel = self._tunnel
        public_url = ""
        if tunnel is not None:
            try:
                from app.tunnel import current_public_url

                public_url = current_public_url()
            except Exception:
                public_url = ""
        return {
            "running": server is not None,
            "url": getattr(server, "url", "") if server else "",
            "lan_url": getattr(server, "lan_url", "") if server else "",
            "tailscale_url": (
                getattr(server, "tailscale_url", "") if server else ""
            ),
            "tunnel": tunnel is not None,
            "public_url": public_url,
        }

    def start(self, with_tunnel=True):
        """Поднимает сервер (и туннель) или возвращает текущий статус."""

        with self._lock:
            if self._server is not None:
                return self.status()
            from app.remote_server import RemoteServer, write_status

            remote = self._remote_config()
            host = (
                str(remote.get("host") or "127.0.0.1").strip()
                or "127.0.0.1"
            )
            server = RemoteServer(self._bridge, host=host)
            server.start()
            self._server = server
            try:
                self._bridge.attach_remote(server)
            except Exception:
                pass
            write_status(server)
            log.info("[REMOTE] Сервер для телефона запущен: %s", server.url)
            lan = server.lan_url
            if lan:
                log.info("[REMOTE] Для телефона в той же Wi-Fi: %s", lan)
            if with_tunnel:
                try:
                    from app.tunnel import start_auto_tunnel

                    self._tunnel = start_auto_tunnel(force=True)
                    if self._tunnel is not None:
                        log.info("[TUNNEL] Туннель поднят по требованию.")
                except Exception as error:
                    log.info(
                        "[TUNNEL] Не удалось поднять по требованию: %s: %s",
                        type(error).__name__,
                        error,
                    )
            return self.status()

    def stop(self):
        with self._lock:
            tunnel = self._tunnel
            server = self._server
            self._tunnel = None
            self._server = None
        if tunnel is not None:
            try:
                tunnel.stop()
            except Exception:
                pass
        if server is not None:
            try:
                server.stop()
            except Exception:
                pass
        try:
            self._bridge.attach_remote(None)
        except Exception:
            pass
        if tunnel is not None or server is not None:
            log.info("[REMOTE] Удалённый доступ остановлен.")

    def ensure_started(self, with_tunnel=True):
        if self._server is not None:
            return self.status()
        return self.start(with_tunnel=with_tunnel)

    def start_if_configured(self):
        remote = self._remote_config()
        if remote.get("auto_start", True) is False:
            log.info(
                "[REMOTE] Автозапуск отключён (remote.auto_start=false)."
            )
            return self.status()
        return self.start(
            with_tunnel=bool(remote.get("auto_tunnel", False))
        )
