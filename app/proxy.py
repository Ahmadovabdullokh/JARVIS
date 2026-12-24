"""Автоматический обход мёртвого системного прокси.

Windows хранит прокси в реестре, и ``requests``/``httpx`` начинают
ходить через него. Если локальный VPN/прокси выключен, каждая
попытка Telegram/Groq/DeepSeek висит и пишет ошибку. Этот модуль
раз в 30 секунд проверяет TCP-доступность прокси и временно ставит
``NO_PROXY=*``, пока прокси не оживёт.

Модуль намеренно не трогает ``HTTP_PROXY``/``HTTPS_PROXY``: он лишь
разрешает обход, когда прокси действительно недоступен.
"""

from __future__ import annotations

import os
import socket
import threading
from urllib.parse import urlparse
from urllib.request import getproxies

from app.logging import get_logger

log = get_logger(__name__)

_PROXY_KEYS = ("https", "http")
_ORIGINAL_NO_PROXY = {
    key: os.environ.get(key) for key in ("NO_PROXY", "no_proxy")
}
_PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "http_proxy",
    "https_proxy",
)
_ORIGINAL_PROXY_ENV = {
    key: os.environ.get(key) for key in _PROXY_ENV_KEYS
}
_PROXY_ENV_INJECTED = False
_STOP = threading.Event()
_THREAD = None
_LOCK = threading.Lock()
_BYPASS = False

# Проверять не чаще, чем раз в 30 секунд: проверка дешёвая, но
# незачем дёргать сокет на каждый сетевой запрос.
CHECK_INTERVAL = 30.0
CONNECT_TIMEOUT = 1.0


def _clean_proxy(value):
    text = str(value or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    return text


def _registry_proxy():
    """Читает прокси напрямую из реестра Windows.

    ``urllib.request.getproxies()`` возвращает только окружение, если
    задан хотя бы ``NO_PROXY`` (а он у нас задан всегда). Поэтому
    реестр читаем сами, иначе мёртвый прокси останется незамеченным.
    """

    if os.name != "nt":
        return ""
    try:
        import winreg

        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        )
        try:
            enabled = winreg.QueryValueEx(key, "ProxyEnable")[0]
            if not enabled:
                return ""
            server = str(
                winreg.QueryValueEx(key, "ProxyServer")[0] or ""
            ).strip()
        finally:
            key.Close()
        if not server:
            return ""
        if "=" in server or ";" in server:
            for part in server.split(";"):
                if "=" not in part:
                    continue
                protocol, address = part.split("=", 1)
                if protocol.strip().lower() in ("http", "https"):
                    return _clean_proxy(address)
            return ""
        return _clean_proxy(server)
    except (OSError, ValueError, TypeError):
        return ""


def system_proxy():
    """Возвращает первый заданный системный прокси или пустую строку."""

    registry = _registry_proxy()
    if registry:
        return registry
    try:
        proxies = getproxies()
    except Exception:
        return ""
    for key in _PROXY_KEYS:
        value = _clean_proxy(proxies.get(key))
        if value:
            return value
    return ""


def proxy_endpoint(value=None):
    """(host, port) системного прокси или None."""

    text = _clean_proxy(system_proxy() if value is None else value)
    if not text:
        return None
    try:
        parsed = urlparse(text)
        host = parsed.hostname
        if not host:
            return None
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        return host, int(port)
    except (TypeError, ValueError):
        return None


def _tcp_alive(endpoint, timeout=CONNECT_TIMEOUT):
    """Проверяет не только TCP-порт, но и реальный HTTP CONNECT.

    VPN-клиент может слушать порт, но не туннелировать (нода выключена):
    тогда TCP-connect успешен, а все запросы висят до таймаута. Ждём
    ``200 Connection established`` на CONNECT api.telegram.org:443.
    """

    try:
        with socket.create_connection(endpoint, timeout=timeout) as sock:
            sock.settimeout(max(0.3, timeout))
            request = (
                "CONNECT api.telegram.org:443 HTTP/1.1\r\n"
                "Host: api.telegram.org:443\r\n"
                "Proxy-Connection: keep-alive\r\n\r\n"
            ).encode("ascii")
            sock.sendall(request)
            data = sock.recv(256)
            line = data.split(b"\r\n", 1)[0]
            return line.startswith(b"HTTP/1.") and b" 200" in line
    except OSError:
        return False


def _set_bypass(enabled):
    global _BYPASS
    if enabled:
        os.environ["NO_PROXY"] = "*"
        os.environ["no_proxy"] = "*"
    else:
        for key, original in _ORIGINAL_NO_PROXY.items():
            if original is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = original
    _BYPASS = bool(enabled)


def _set_proxy_env(enabled, endpoint=None):
    """Пробрасывает живой системный прокси в HTTP(S)_PROXY.

    На Windows requests/httpx перестают читать прокси из реестра, если
    в окружении задан NO_PROXY (а он обычно задан). Поэтому, когда
    системный прокси жив и пользователь не задал свои HTTP(S)_PROXY,
    выставляем их явно; при обходе/остановке возвращаем исходные.
    """

    global _PROXY_ENV_INJECTED
    user_defined = any(
        _ORIGINAL_PROXY_ENV.get(key) for key in _PROXY_ENV_KEYS
    )
    if enabled and endpoint is not None and not user_defined:
        value = f"http://{endpoint[0]}:{endpoint[1]}"
        for key in _PROXY_ENV_KEYS:
            os.environ[key] = value
        _PROXY_ENV_INJECTED = True
        return
    if _PROXY_ENV_INJECTED:
        for key, original in _ORIGINAL_PROXY_ENV.items():
            if original is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = original
        _PROXY_ENV_INJECTED = False


def is_bypassing():
    return bool(_BYPASS)


def refresh():
    """Проверяет прокси и включает/снимает обход. Возвращает alive."""

    endpoint = proxy_endpoint()
    if endpoint is None:
        _set_proxy_env(False)
        if _BYPASS:
            _set_bypass(False)
        return False

    alive = _tcp_alive(endpoint)
    if not alive:
        _set_proxy_env(False)
        if not _BYPASS:
            _set_bypass(True)
            log.info(
                "[NET] Прокси %s:%s не отвечает — временно хожу напрямую.",
                endpoint[0],
                endpoint[1],
            )
    else:
        if _BYPASS:
            _set_bypass(False)
            log.info(
                "[NET] Прокси %s:%s снова доступен — возвращаю его.",
                endpoint[0],
                endpoint[1],
            )
        _set_proxy_env(True, endpoint)
    return alive


def _loop():
    while not _STOP.wait(CHECK_INTERVAL):
        try:
            refresh()
        except Exception:
            continue


def start_guard():
    """Запускает фоновую проверку прокси (идемпотентно)."""

    global _THREAD
    with _LOCK:
        if _THREAD is not None and _THREAD.is_alive():
            return
        _STOP.clear()
        _THREAD = threading.Thread(
            target=_loop,
            name="JARVIS-ProxyGuard",
            daemon=True,
        )
        _THREAD.start()
    try:
        refresh()
    except Exception:
        pass


def stop_guard():
    """Останавливает проверку и восстанавливает исходные NO_PROXY."""

    global _THREAD
    _STOP.set()
    with _LOCK:
        thread = _THREAD
        _THREAD = None
    if (
        thread is not None
        and thread.is_alive()
        and thread is not threading.current_thread()
    ):
        thread.join(timeout=1.0)
    _set_proxy_env(False)
    if _BYPASS:
        _set_bypass(False)
