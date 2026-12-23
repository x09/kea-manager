"""Клиент управляющего сокета Kea (unix domain socket).

Kea DHCP-серверы принимают команды в формате JSON через UNIX-сокет,
настроенный параметром ``control-socket`` (или ``control-sockets`` в
новых версиях). Команда имеет вид::

    {"command": "lease4-del", "arguments": {"ip-address": "192.0.2.10"}}

Ответ — JSON: либо map ``{"result": 0, "text": "..."}``, либо список из
одного такого map. Значения ``result``:
    0  успех
    1  ошибка
    2  команда не поддерживается (нет hook-библиотеки)
    3  запрошенный объект не найден (пустой результат)

Удаление аренд (``lease4-del`` / ``lease6-del``) требует загруженной в Kea
hook-библиотеки ``libdhcp_lease_cmds``. Если она не загружена, сервер
вернёт result==2.

Используется только стандартная библиотека (``socket``, ``json``).
"""

from __future__ import annotations

import json
import socket
import threading
import time
from typing import Any, Dict, List, Optional

# Значения поля result в ответах Kea
RESULT_SUCCESS = 0
RESULT_ERROR = 1
RESULT_UNSUPPORTED = 2
RESULT_EMPTY = 3
MAX_RESPONSE_BYTES = 16 * 1024 * 1024


def lease_type_name(value) -> str:
    """Normalize the numeric memfile and textual API representations."""
    value = str(value).strip().upper() if value is not None else ""
    return {"0": "IA_NA", "1": "IA_TA", "2": "IA_PD"}.get(value, value)


class ControlSocketError(Exception):
    """Ошибка связи с управляющим сокетом Kea."""


class _RequestDeadline:
    """Bound reads including slow HTTP headers/chunks, not just idle time."""

    def __init__(self, timeout):
        self.end = time.monotonic() + timeout
        self.expired = threading.Event()
        self.sock = None
        self.timer = threading.Timer(timeout, self._expire)
        self.timer.daemon = True

    def _expire(self):
        self.expired.set()
        if self.sock is not None:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def check(self):
        if self.expired.is_set() or time.monotonic() >= self.end:
            raise ControlSocketError("Превышено время ожидания ответа Kea")

    def attach(self, sock):
        self.sock = sock
        self.check()
        sock.settimeout(max(0.001, self.end - time.monotonic()))

    def __enter__(self):
        self.timer.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.timer.cancel()
        self.check()


def _check_limits(timeout, max_response_bytes):
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    if not isinstance(max_response_bytes, int) or max_response_bytes <= 0:
        raise ValueError("max_response_bytes must be a positive integer")


def _response_too_large(limit):
    return ControlSocketError(f"Ответ Kea превышает допустимый размер ({limit} байт)")


class CommandError(Exception):
    """Kea вернула ошибочный результат на команду."""

    def __init__(self, result: int, text: str):
        self.result = result
        self.text = text
        super().__init__(f"[result={result}] {text}")


def normalize_response(raw: str) -> Dict[str, Any]:
    """Разобрать сырой JSON-ответ Kea и вернуть первый map-ответ.

    Ответ может быть map ``{"result":0,...}`` или списком таких map
    (обёртка при обращении к нескольким службам). Бросает
    ControlSocketError при некорректном формате.
    """
    if not raw:
        raise ControlSocketError("Пустой ответ от сервера")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ControlSocketError(
            f"Некорректный JSON в ответе: {exc}: {raw[:200]!r}") from exc

    if isinstance(parsed, list):
        if not parsed:
            raise ControlSocketError("Пустой список в ответе")
        resp = parsed[0]
    else:
        resp = parsed
    if not isinstance(resp, dict):
        raise ControlSocketError(f"Неожиданный формат ответа: {resp!r}")
    return resp


class KeaClientBase:
    """Общая логика команд Kea; транспорт задаётся в ``_send_raw``.

    Подклассы реализуют ``_send_raw(payload: str) -> str`` для конкретного
    транспорта (unix-сокет либо HTTP). Вся высокоуровневая семантика команд
    и обработка кодов result — здесь.
    """

    def _send_raw(self, payload: str) -> str:  # pragma: no cover - абстракция
        raise NotImplementedError

    def send_command(self, command: str,
                     arguments: Optional[Dict[str, Any]] = None,
                     service: Optional[List[str]] = None) -> Dict[str, Any]:
        """Отправить команду и вернуть нормализованный map-ответ.

        Бросает ControlSocketError при проблемах связи и CommandError при
        result != 0 (кроме RESULT_EMPTY, который возвращается как есть).
        """
        req: Dict[str, Any] = {"command": command}
        if arguments is not None:
            req["arguments"] = arguments
        if service:
            req["service"] = service

        raw = self._send_raw(json.dumps(req))
        resp = normalize_response(raw)
        result = resp.get("result", RESULT_ERROR)
        if result not in (RESULT_SUCCESS, RESULT_EMPTY):
            raise CommandError(result, resp.get("text", ""))
        return resp

    # -- высокоуровневые операции ----------------------------------------

    def list_commands(self) -> List[str]:
        """Получить список поддерживаемых команд (для проверки lease_cmds)."""
        resp = self.send_command("list-commands")
        args = resp.get("arguments", [])
        return args if isinstance(args, list) else []

    def has_lease_cmds(self, family: int = 4) -> bool:
        """Проверить, доступна ли команда удаления аренды (hook lease_cmds)."""
        cmd = "lease4-del" if family == 4 else "lease6-del"
        try:
            return cmd in self.list_commands()
        except (ControlSocketError, CommandError):
            return False

    def lease_del(self, family: int, ip_address: str, lease_type=None) -> str:
        """Удалить аренду по IP-адресу. Возвращает текст ответа Kea.

        Бросает CommandError, если аренда не найдена или hook не загружен.
        """
        if family not in (4, 6):
            raise ValueError("Unsupported DHCP family: " + str(family))
        cmd = "lease4-del" if family == 4 else "lease6-del"
        arguments = {"ip-address": ip_address}
        if family == 6:
            value = lease_type_name("IA_NA" if lease_type is None else lease_type)
            if value not in ("IA_NA", "IA_TA", "IA_PD"):
                raise ValueError("Неизвестный тип IPv6-аренды: " + str(lease_type))
            arguments["type"] = value
        resp = self.send_command(cmd, arguments)
        if resp.get("result") == RESULT_EMPTY:
            raise CommandError(RESULT_EMPTY,
                               resp.get("text", "Аренда не найдена"))
        return resp.get("text", "")


class KeaControlSocket(KeaClientBase):
    """Синхронный клиент unix control-socket Kea."""

    def __init__(self, path: str, timeout: float = 5.0,
                 max_response_bytes: int = MAX_RESPONSE_BYTES):
        _check_limits(timeout, max_response_bytes)
        self.path = path
        self.timeout = timeout
        self.max_response_bytes = max_response_bytes

    def _send_raw(self, payload: str) -> str:
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        except AttributeError as exc:  # AF_UNIX недоступен (напр. Windows)
            raise ControlSocketError(
                "UNIX-сокеты не поддерживаются на этой платформе") from exc
        try:
            with _RequestDeadline(self.timeout) as deadline:
                deadline.attach(sock)
                sock.connect(self.path)
                sock.sendall(payload.encode("utf-8"))
                try:
                    sock.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                body = bytearray()
                while True:
                    deadline.check()
                    data = sock.recv(min(65536, self.max_response_bytes + 1 - len(body)))
                    if not data:
                        break
                    body.extend(data)
                    if len(body) > self.max_response_bytes:
                        raise _response_too_large(self.max_response_bytes)
                    # Kea can keep the connection open after a complete JSON reply.
                    buf = body.decode("utf-8", errors="replace").strip()
                    if buf and buf[-1] in "}]":
                        try:
                            json.loads(buf)
                            return buf
                        except json.JSONDecodeError:
                            pass
                return body.decode("utf-8", errors="replace").strip()
        except OSError as exc:
            raise ControlSocketError(
                f"Ошибка связи с сокетом {self.path!r}: {exc}") from exc
        finally:
            sock.close()


class KeaHttpClient(KeaClientBase):
    """Клиент control-channel Kea по HTTP/HTTPS.

    В Kea 3.2.0 DHCP-серверы принимают команды напрямую по HTTP(S)
    (control-sockets с socket-type http/https), без отдельного
    Control Agent. Команда отправляется POST-запросом с телом JSON и
    Content-Type application/json.

    Поддерживается базовая аутентификация (basic-auth). Для HTTPS можно
    отключить проверку сертификата (verify=False) — удобно для
    самоподписанных сертификатов в доверенной сети.
    """

    def __init__(self, host: str, port: int, use_tls: bool = False,
                 username: Optional[str] = None,
                 password: Optional[str] = None,
                 timeout: float = 10.0, verify: bool = True,
                 path: str = "/",
                 client_cert: Optional[str] = None,
                 client_key: Optional[str] = None,
                 ca_cert: Optional[str] = None,
                 max_response_bytes: int = MAX_RESPONSE_BYTES):
        _check_limits(timeout, max_response_bytes)
        self.host = host
        self.port = port
        self.use_tls = use_tls
        self.username = username
        self.password = password
        self.timeout = timeout
        self.max_response_bytes = max_response_bytes
        self.verify = verify
        self.path = path or "/"
        # клиентский сертификат (mutual TLS) — для серверов с cert-required
        self.client_cert = client_cert
        self.client_key = client_key
        # доверенный CA для проверки серверного сертификата (самоподписанный)
        self.ca_cert = ca_cert

    def _auth_header(self) -> Optional[str]:
        if not self.username:
            return None
        import base64
        token = f"{self.username}:{self.password or ''}".encode("utf-8")
        return "Basic " + base64.b64encode(token).decode("ascii")

    def _send_raw(self, payload: str) -> str:
        import http.client

        if self.use_tls:
            import ssl
            if self.verify:
                # доверяем системным CA либо явно указанному (самоподписанному)
                ctx = ssl.create_default_context(cafile=self.ca_cert)
            else:
                ctx = ssl._create_unverified_context()
            # клиентский сертификат для mutual TLS (cert-required на сервере)
            if self.client_cert:
                try:
                    ctx.load_cert_chain(certfile=self.client_cert,
                                        keyfile=self.client_key or None)
                except (ssl.SSLError, OSError) as exc:
                    raise ControlSocketError(
                        f"Не удалось загрузить клиентский сертификат: {exc}"
                    ) from exc
            conn = http.client.HTTPSConnection(
                self.host, self.port, timeout=self.timeout, context=ctx)
        else:
            conn = http.client.HTTPConnection(
                self.host, self.port, timeout=self.timeout)

        headers = {"Content-Type": "application/json",
                   "Accept": "application/json"}
        auth = self._auth_header()
        if auth:
            headers["Authorization"] = auth

        try:
            with _RequestDeadline(self.timeout) as deadline:
                conn.connect()
                # Keep the socket reference: HTTPConnection may clear conn.sock
                # for Connection: close while HTTPResponse is still reading it.
                deadline.attach(conn.sock)
                conn.request("POST", self.path, body=payload.encode("utf-8"),
                             headers=headers)
                resp = conn.getresponse()
                if resp.status == 401:
                    raise ControlSocketError(
                        "Ошибка авторизации (401): проверьте логин и пароль")
                length = resp.length  # None for chunked or close-delimited replies
                if length is not None and length > self.max_response_bytes:
                    raise _response_too_large(self.max_response_bytes)
                body = bytearray()
                while True:
                    deadline.check()
                    data = resp.read(min(65536, self.max_response_bytes + 1 - len(body)))
                    if not data:
                        break
                    body.extend(data)
                    if len(body) > self.max_response_bytes:
                        raise _response_too_large(self.max_response_bytes)
                if length is not None and len(body) != length:
                    raise ControlSocketError("Неполный HTTP-ответ Kea")
                text = body.decode("utf-8", errors="replace")
                if resp.status >= 400:
                    raise ControlSocketError(
                        f"HTTP {resp.status} {resp.reason}: {text[:200]}")
                return text.strip()
        except ControlSocketError:
            raise
        except (OSError, http.client.HTTPException) as exc:
            raise ControlSocketError(
                f"Не удалось подключиться к {self.host}:{self.port}: {exc}"
            ) from exc
        finally:
            conn.close()


def guess_socket_path(dhcp_body: dict) -> Optional[str]:
    """Определить путь control-socket из тела конфигурации службы.

    Поддерживает старый ключ ``control-socket`` (map) и новый
    ``control-sockets`` (список). Возвращает socket-name типа unix.
    """
    if not isinstance(dhcp_body, dict):
        return None
    cs = dhcp_body.get("control-socket")
    if isinstance(cs, dict) and cs.get("socket-type") == "unix":
        return cs.get("socket-name")
    css = dhcp_body.get("control-sockets")
    if isinstance(css, list):
        for entry in css:
            if isinstance(entry, dict) and entry.get("socket-type") == "unix":
                return entry.get("socket-name")
    return None
