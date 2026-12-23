"""Бэкенды источника конфигурации: файлы и API Kea.

Редактор поддерживает два способа работы с конфигурацией:

  * FileBackend — чтение/запись conf-файлов на диске (офлайн-режим).
    Работает даже при остановленной службе Kea, сохраняет неизвестные
    ключи round-trip.

  * ApiBackend — управление живым сервером Kea по control-channel
    (HTTP/HTTPS). Использует команды config-get / config-test /
    config-set / config-write. Позволяет подключаться с удалённой машины.

Оба бэкенда возвращают/принимают ``DhcpConfig`` — доменная модель и UI не
зависят от способа доступа.

Замечания по ApiBackend:
  * config-get не возвращает комментарии и разворачивает file-inclusion —
    это осознанное ограничение (для API-режима комментарии неважны).
  * config-set применяет конфигурацию в память немедленно (без рестарта);
    config-write сохраняет её на диск сервера.
  * Каждая служба (DHCPv4/DHCPv6) — отдельный HTTP-эндпоинт.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import List, Optional

from .config import DhcpConfig, KeaProject, ROOT_BY_FAMILY
from ..util import ctrlsocket


class ConfigConflictError(ctrlsocket.ControlSocketError):
    """The server configuration no longer matches the loaded revision."""


# ==========================================================================
# Файловый бэкенд
# ==========================================================================

class FileBackend:
    """Офлайн-режим: работа с conf-файлами в каталоге."""

    kind = "file"

    def __init__(self, directory: str):
        self.directory = directory

    def load(self) -> KeaProject:
        return KeaProject.load_dir(self.directory)

    def save(self, project: KeaProject) -> List[str]:
        return project.save_dir(self.directory)

    def describe(self) -> str:
        return f"файлы: {self.directory}"


# ==========================================================================
# API-бэкенд
# ==========================================================================

@dataclass
class Endpoint:
    """Параметры HTTP(S), включая Basic Auth и клиентские TLS-сертификаты.

    UI и мониторинг создают клиентов через этот объект, чтобы настройки
    доверенного CA и mTLS использовались для всех команд одинаково.
    """
    host: str = "127.0.0.1"
    port: int = 8000
    use_tls: bool = False
    username: Optional[str] = None
    password: Optional[str] = None
    verify: bool = True
    # mutual TLS: клиентский сертификат/ключ и доверенный CA
    client_cert: Optional[str] = None
    client_key: Optional[str] = None
    ca_cert: Optional[str] = None

    def client(self, timeout: float = 10.0) -> ctrlsocket.KeaHttpClient:
        return ctrlsocket.KeaHttpClient(
            self.host, self.port, use_tls=self.use_tls,
            username=self.username, password=self.password,
            timeout=timeout, verify=self.verify,
            client_cert=self.client_cert, client_key=self.client_key,
            ca_cert=self.ca_cert)

    def label(self) -> str:
        scheme = "https" if self.use_tls else "http"
        return f"{scheme}://{self.host}:{self.port}"


class ApiBackend:
    """Онлайн-режим: управление живым сервером Kea по control-channel."""

    kind = "api"

    def __init__(self, ep_v4: Endpoint,
                 ep_v6: Optional[Endpoint] = None,
                 timeout: float = 10.0):
        self.ep_v4 = ep_v4
        self.ep_v6 = ep_v6
        self.timeout = timeout
        self._server_configs = {}
        self._submitted_configs = {}
        self._needs_write = set()

    # -- получение конфигурации ------------------------------------------

    @staticmethod
    def _revision(response):
        arguments = response.get("arguments", {})
        if isinstance(arguments, dict):
            revision = arguments.get("hash", arguments.get("Hash"))
            if isinstance(revision, str) and revision:
                return revision
        return None

    def _config_get(self, ep: Endpoint, family: int):
        client = ep.client(self.timeout)
        resp = client.send_command("config-get")
        args = resp.get("arguments")
        if not isinstance(args, dict):
            raise ctrlsocket.ControlSocketError(
                "config-get вернул неожиданный формат arguments")
        rootkey = ROOT_BY_FAMILY[family]
        if rootkey not in args or not isinstance(args[rootkey], dict):
            raise ctrlsocket.ControlSocketError(
                f"В ответе config-get нет секции {rootkey}")
        # config-get добавляет служебные ключи (напр. "hash" — контрольная
        # сумма конфигурации), которые config-set/config-test не принимают
        # ("Unsupported 'hash' parameter"). Отбрасываем их, оставляя только
        # секции-конфигурации служб.
        revision = self._revision(resp)
        args = copy.deepcopy(args)
        for junk in ("hash", "Hash"):
            args.pop(junk, None)
        # args теперь содержит {"Dhcp4": {...}} (+ возможно Logging и т.п.)
        return DhcpConfig(family=family, root=args, configured=True), revision

    def load(self) -> KeaProject:
        dhcp4, rev4 = self._config_get(self.ep_v4, 4)
        snapshots = {4: (copy.deepcopy(dhcp4.root), rev4)}
        dhcp6 = None
        if self.ep_v6 is not None:
            dhcp6, rev6 = self._config_get(self.ep_v6, 6)
            snapshots[6] = (copy.deepcopy(dhcp6.root), rev6)
        # Only replace the baseline once both services have loaded successfully.
        self._server_configs = snapshots
        self._submitted_configs = {family: copy.deepcopy(root)
                                   for family, (root, _rev) in snapshots.items()}
        self._needs_write.clear()
        proj = KeaProject(dhcp4=dhcp4, dhcp6=dhcp6)
        proj.backend = self
        return proj

    # -- применение конфигурации -----------------------------------------

    def _check_unchanged(self, ep, cfg):
        baseline = self._server_configs.get(cfg.family)
        if baseline is None:
            raise ConfigConflictError(
                f"{cfg.rootkey}: сначала загрузите актуальную конфигурацию сервера. "
                "Сохраните локальные правки в файл перед перезагрузкой.")
        current, revision = self._config_get(ep, cfg.family)
        root, expected_revision = baseline
        matches = (revision == expected_revision if revision and expected_revision
                   else current.root == root)
        if not matches:
            raise ConfigConflictError(
                f"{cfg.rootkey}: конфигурация на сервере изменилась после загрузки. "
                "Перезапись отменена. Сохраните локальные правки в файл, "
                "перезагрузите конфигурацию и объедините изменения.")

    def _apply_one(self, ep: Endpoint, cfg: DhcpConfig,
                   write: bool = True, progress=None) -> str:
        client = ep.client(self.timeout)
        # Recheck after config-test, immediately before each mutation. Kea does
        # not offer an atomic compare-and-set; this is optimistic concurrency.
        self._check_unchanged(ep, cfg)
        changed = cfg.root != self._submitted_configs[cfg.family]
        text = f"{cfg.rootkey}: конфигурация без изменений"
        if changed:
            if progress:
                progress(f"{cfg.rootkey}: config-set")
            # A lost response leaves the server state uncertain: require reload
            # instead of retrying a potentially stale configuration blindly.
            self._server_configs.pop(cfg.family)
            response = client.send_command("config-set", cfg.root)
            self._server_configs[cfg.family] = (
                copy.deepcopy(cfg.root), self._revision(response))
            self._submitted_configs[cfg.family] = copy.deepcopy(cfg.root)
            self._needs_write.add(cfg.family)
            text = f"{cfg.rootkey}: конфигурация применена (config-set)"
        if write and cfg.family in self._needs_write:
            # Use the revision returned by config-set, not an arbitrary newer
            # config-get response, as the baseline for persisting/retrying.
            if changed:
                self._check_unchanged(ep, cfg)
            if progress:
                progress(f"{cfg.rootkey}: config-write")
            wresp = client.send_command("config-write")
            self._needs_write.discard(cfg.family)
            wtext = wresp.get("text", "")
            text += f"; сохранена на диск (config-write){': ' + wtext if wtext else ''}"
        return text

    def save(self, project: KeaProject,
             write: bool = True, progress=None) -> List[str]:
        """Применить конфигурацию обеих служб на сервер.

        Сначала проверяются ВСЕ изменённые службы. Ошибка config-test у DHCPv6
        не должна приводить к уже применённым изменениям DHCPv4.
        Применение не является транзакцией: config-set/config-write
        всё ещё могут завершиться ошибкой после успешной проверки.
        Возвращает список текстовых результатов по каждой службе.
        """
        targets = [(self.ep_v4, project.dhcp4)]
        if project.dhcp6_configured:
            if self.ep_v6 is None:
                raise ctrlsocket.ControlSocketError(
                    _("Не задан API-эндпоинт DHCPv6"))
            targets.append((self.ep_v6, project.dhcp6))
        from .hooks import validate_config
        for _ep, cfg in targets:
            validate_config(cfg.dhcp, cfg.family)
        for _ep, cfg in targets:
            if cfg.family not in self._server_configs:
                raise ConfigConflictError(
                    f"{cfg.rootkey}: сначала загрузите актуальную конфигурацию сервера. "
                    "Сохраните локальные правки в файл перед перезагрузкой.")
        targets = [(ep, cfg) for ep, cfg in targets
                   if cfg.root != self._submitted_configs[cfg.family]
                   or (write and cfg.family in self._needs_write)]
        if not targets:
            return ["Изменений для применения нет."]
        # Any conflict in either changed service must stop before the first set.
        for ep, cfg in targets:
            self._check_unchanged(ep, cfg)
        for ep, cfg in targets:
            if cfg.root != self._submitted_configs[cfg.family]:
                if progress:
                    progress(f"{cfg.rootkey}: config-test")
                ep.client(self.timeout).send_command("config-test", cfg.root)
        return [self._apply_one(ep, cfg, write=write, progress=progress)
                for ep, cfg in targets]

    def describe(self) -> str:
        s = f"API: {self.ep_v4.label()}"
        if self.ep_v6 is not None:
            s += f", {self.ep_v6.label()}"
        return s

    # -- аренды через API ------------------------------------------------

    def lease_client(self, family: int) -> ctrlsocket.KeaHttpClient:
        if family not in (4, 6):
            raise ValueError("Unsupported DHCP family: " + str(family))
        ep = self.ep_v4 if family == 4 else self.ep_v6
        if ep is None:
            raise ctrlsocket.ControlSocketError("Не задан API-эндпоинт DHCPv6")
        return ep.client(self.timeout)
