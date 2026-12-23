"""Модель конфигурации Kea с сохранением неизвестных ключей (round-trip).

Философия round-trip
--------------------
Редактор НЕ строит собственную типизированную модель поверх конфигурации.
Вместо этого он хранит полный распарсенный ``dict`` ровно так, как он был
прочитан из файла, и предоставляет удобные методы доступа к отдельным
секциям (subnet4, pools, таймеры и т.д.). Любые ключи, которые редактор
не знает, остаются в словаре нетронутыми и записываются обратно при
сохранении. Это защищает реальные конфигурации от потери ручных настроек.

Классы
------
- ``DhcpConfig``  — одна служба (Dhcp4 или Dhcp6), обёртка над её dict.
- ``KeaProject``  — проект целиком: две службы + пути к файлам.
"""

from __future__ import annotations

import copy
import ipaddress
import os
from typing import Any, Dict, List, Optional

from ..util import jsonc
from ..util import validators as V


# Корневой ключ службы -> имя семейства
FAMILY_BY_ROOT = {"Dhcp4": 4, "Dhcp6": 6}
ROOT_BY_FAMILY = {4: "Dhcp4", 6: "Dhcp6"}
SUBNET_KEY = {4: "subnet4", 6: "subnet6"}


class DhcpConfig:
    """Обёртка над конфигурацией одной службы (kea-dhcp4 или kea-dhcp6).

    Хранит:
      - ``root``: полный dict файла, например {"Dhcp4": {...}} плюс, возможно,
        соседние секции верхнего уровня (Logging и т.п.), которые нужно
        сохранить как есть.
      - ``family``: 4 или 6.
      - ``path``: путь к файлу (может быть None для новой конфигурации).
      - ``configured``: считается ли служба «настроенной» (для отметки в дереве).
    """

    def __init__(self, family: int, root: Optional[Dict[str, Any]] = None,
                 path: Optional[str] = None, configured: bool = False):
        if family not in ROOT_BY_FAMILY:
            raise ValueError(f"family должен быть 4 или 6, получен {family!r}")
        self.family = family
        self.path = path
        self.configured = configured
        self.root: Dict[str, Any] = root if root is not None else self._empty_root()

    # -- построение / загрузка -------------------------------------------

    def _empty_root(self) -> Dict[str, Any]:
        rootkey = ROOT_BY_FAMILY[self.family]
        return {rootkey: {SUBNET_KEY[self.family]: []}}

    @classmethod
    def new(cls, family: int) -> "DhcpConfig":
        """Создать пустую, но помеченную как настроенную конфигурацию."""
        return cls(family=family, configured=True)

    @classmethod
    def load(cls, path: str, family: int) -> "DhcpConfig":
        """Загрузить конфигурацию из файла (round-trip)."""
        data = jsonc.load(path)
        if not isinstance(data, dict):
            raise ValueError("Ожидался JSON-объект на верхнем уровне")
        rootkey = ROOT_BY_FAMILY[family]
        if rootkey not in data:
            raise ValueError(
                f"В файле {path!r} отсутствует секция {rootkey!r}"
            )
        return cls(family=family, root=data, path=path, configured=True)

    # -- сохранение -------------------------------------------------------

    def save(self, path: Optional[str] = None) -> str:
        """Сохранить конфигурацию в файл в формате JSON."""
        from .hooks import validate_config
        validate_config(self.dhcp, self.family)
        target = path or self.path
        if not target:
            raise ValueError("Не задан путь для сохранения")
        jsonc.dump(self.root, target)
        self.path = target
        return target

    def to_json(self) -> str:
        return jsonc.dumps(self.root)

    # -- доступ к телу службы --------------------------------------------

    @property
    def rootkey(self) -> str:
        return ROOT_BY_FAMILY[self.family]

    @property
    def dhcp(self) -> Dict[str, Any]:
        """Тело секции Dhcp4/Dhcp6 (создаётся при отсутствии)."""
        body = self.root.setdefault(self.rootkey, {})
        if not isinstance(body, dict):
            raise ValueError(f"Секция {self.rootkey} должна быть объектом")
        return body

    # -- глобальные таймеры аренды ---------------------------------------

    def get_global(self, key: str, default: Any = None) -> Any:
        return self.dhcp.get(key, default)

    def set_global(self, key: str, value: Any) -> None:
        if value is None:
            self.dhcp.pop(key, None)
        else:
            self.dhcp[key] = value

    # -- подсети ----------------------------------------------------------

    @property
    def subnet_key(self) -> str:
        return SUBNET_KEY[self.family]

    def shared_networks(self) -> List[Dict[str, Any]]:
        return self.dhcp.get("shared-networks", [])

    def _subnet_container(self, shared_network=None) -> Dict[str, Any]:
        if shared_network is None:
            return self.dhcp
        if not any(n is shared_network for n in self.shared_networks()):
            raise ValueError(_("Общая сеть не принадлежит этой службе"))
        return shared_network

    def subnets_in(self, shared_network=None) -> List[Dict[str, Any]]:
        """Подсети одного контейнера; None означает уровень службы."""
        return self._subnet_container(shared_network).get(self.subnet_key, [])

    def subnets(self) -> List[Dict[str, Any]]:
        """Все подсети службы, включая shared-networks (ссылки на исходные dict).

        Результат предназначен для обхода; добавление и удаление выполняются
        методами модели, чтобы не потерять контейнер исходной подсети.
        """
        return [sub for network in [None, *self.shared_networks()]
                for sub in self.subnets_in(network)]

    def validate_subnet_id(self, subnet_id: int, current=None) -> None:
        if type(subnet_id) is not int or not 1 <= subnet_id <= 4294967294:
            raise ValueError(_("ID подсети должен быть от 1 до 4294967294"))
        if any(s is not current and s.get("id") == subnet_id
               for s in self.subnets()):
            raise ValueError(_("ID подсети {} уже используется").format(subnet_id))

    def add_shared_network(self, name: str) -> Dict[str, Any]:
        entry: Dict[str, Any] = {}
        self.rename_shared_network(entry, name)
        self.dhcp.setdefault("shared-networks", []).append(entry)
        return entry

    def rename_shared_network(self, network: Dict[str, Any], name: str) -> None:
        name = name.strip()
        if not name:
            raise ValueError(_("Имя общей сети не задано"))
        if any(n is not network and n.get("name") == name
               for n in self.shared_networks()):
            raise ValueError(_("Общая сеть {} уже существует").format(name))
        network["name"] = name

    def remove_shared_network(self, network: Dict[str, Any]) -> None:
        for i, candidate in enumerate(self.shared_networks()):
            if candidate is network:
                del self.dhcp["shared-networks"][i]
                return
        raise ValueError(_("Общая сеть не принадлежит этой службе"))

    def next_subnet_id(self) -> int:
        """Вернуть свободный числовой id для новой подсети."""
        used = {s.get("id") for s in self.subnets() if isinstance(s.get("id"), int)}
        i = 1
        while i in used:
            i += 1
        return i

    def add_subnet(self, subnet_cidr: str, subnet_id: Optional[int] = None,
                   pools: Optional[List[str]] = None,
                   shared_network=None) -> Dict[str, Any]:
        """Добавить новую подсеть. Возвращает созданный dict подсети."""
        if subnet_id is None:
            subnet_id = self.next_subnet_id()
        self.validate_subnet_id(subnet_id)
        entry: Dict[str, Any] = {"id": subnet_id, "subnet": subnet_cidr}
        if pools:
            entry["pools"] = [{"pool": p} for p in pools]
        container = self._subnet_container(shared_network)
        container.setdefault(self.subnet_key, []).append(entry)
        return entry

    def remove_subnet(self, index: int) -> None:
        subs = self.subnets()
        if 0 <= index < len(subs):
            target = subs[index]
            for network in [None, *self.shared_networks()]:
                siblings = self.subnets_in(network)
                for i, sub in enumerate(siblings):
                    if sub is target:
                        del siblings[i]
                        return
        else:
            raise IndexError(f"Нет подсети с индексом {index}")

    # -- пулы конкретной подсети -----------------------------------------

    @staticmethod
    def pools_of(subnet: Dict[str, Any]) -> List[Dict[str, Any]]:
        return subnet.setdefault("pools", [])

    @staticmethod
    def add_pool(subnet: Dict[str, Any], pool: str,
                 client_class: Optional[str] = None) -> Dict[str, Any]:
        entry: Dict[str, Any] = {"pool": pool}
        if client_class:
            entry["client-class"] = client_class
        DhcpConfig.pools_of(subnet).append(entry)
        return entry

    @staticmethod
    def remove_pool(subnet: Dict[str, Any], index: int) -> None:
        pools = DhcpConfig.pools_of(subnet)
        if 0 <= index < len(pools):
            del pools[index]
        else:
            raise IndexError(f"Нет пула с индексом {index}")

    # -- резервирования конкретной подсети (этап 2) ----------------------

    @staticmethod
    def reservations_of(subnet: Dict[str, Any]) -> List[Dict[str, Any]]:
        return subnet.setdefault("reservations", [])

    @staticmethod
    def reservation_fields(subnet: Dict[str, Any], hw_address: str = "",
                           ip_address: Optional[str] = None,
                           hostname: Optional[str] = None, *,
                           duid: Optional[str] = None,
                           ip_addresses: Optional[List[str]] = None) -> Dict[str, Any]:
        """Проверить редактируемые поля; None означает удаление ключа.

        Семейство берётся из подсети, поэтому даже старый вызов с одиночным
        адресом для subnet6 создаёт ip-addresses, а не ip-address.
        """
        net = ipaddress.ip_network(subnet["subnet"], strict=False)
        hw_address = (hw_address or "").strip()
        duid = (duid or "").strip()
        if net.version == 6 and duid:
            if hw_address:
                raise ValueError(_("Укажите только один идентификатор: MAC или DUID"))
            ok, msg = V.validate_duid(duid)
        else:
            ok, msg = V.validate_hw_address(hw_address)
        if not ok:
            raise ValueError(msg)
        if net.version == 4 and (duid or ip_addresses is not None):
            raise ValueError(_("Для IPv4 используйте MAC и одиночный ip-address"))
        addresses = (list(ip_addresses) if ip_addresses is not None
                     else [ip_address] if ip_address else [])
        addresses = [a.strip() for a in addresses]
        for value in addresses:
            ok, msg = V.validate_ip(value, net.version)
            if not ok:
                raise ValueError(msg)
            if ipaddress.ip_address(value) not in net:
                raise ValueError(_("Адрес {} вне подсети {}").format(value, subnet["subnet"]))
        fields = {"hw-address": hw_address or None,
                  "hostname": (hostname or "").strip() or None}
        if net.version == 6:
            fields.update({"duid": duid or None, "ip-address": None,
                           "ip-addresses": addresses or None})
        else:
            fields["ip-address"] = addresses[0] if addresses else None
        return fields

    @staticmethod
    def add_reservation(subnet: Dict[str, Any], hw_address: str = "",
                        ip_address: Optional[str] = None,
                        hostname: Optional[str] = None, *,
                        duid: Optional[str] = None,
                        ip_addresses: Optional[List[str]] = None) -> Dict[str, Any]:
        fields = DhcpConfig.reservation_fields(
            subnet, hw_address, ip_address, hostname,
            duid=duid, ip_addresses=ip_addresses)
        entry = {k: v for k, v in fields.items() if v is not None}
        DhcpConfig.reservations_of(subnet).append(entry)
        return entry

    @staticmethod
    def update_reservation(subnet: Dict[str, Any], index: int,
                           hw_address: str = "",
                           ip_address: Optional[str] = None,
                           hostname: Optional[str] = None, *,
                           duid: Optional[str] = None,
                           ip_addresses: Optional[List[str]] = None) -> Dict[str, Any]:
        res = DhcpConfig.reservations_of(subnet)
        if not (0 <= index < len(res)):
            raise IndexError(f"Нет резервирования с индексом {index}")
        fields = DhcpConfig.reservation_fields(
            subnet, hw_address, ip_address, hostname,
            duid=duid, ip_addresses=ip_addresses)
        entry = res[index]
        for key, value in fields.items():
            if value is None:
                entry.pop(key, None)
            else:
                entry[key] = value
        return entry

    @staticmethod
    def remove_reservation(subnet: Dict[str, Any], index: int) -> None:
        res = DhcpConfig.reservations_of(subnet)
        if 0 <= index < len(res):
            del res[index]
        else:
            raise IndexError(f"Нет резервирования с индексом {index}")

    # -- DHCP-опции (этап 3): option-data на уровне службы и подсети ------

    def global_options(self) -> List[Dict[str, Any]]:
        """option-data в теле службы (глобальные опции)."""
        return self.dhcp.setdefault("option-data", [])

    @staticmethod
    def options_of(container: Dict[str, Any]) -> List[Dict[str, Any]]:
        """option-data произвольного контейнера (подсеть, пул, класс)."""
        return container.setdefault("option-data", [])

    @staticmethod
    def set_option(container: Dict[str, Any], name: str, data: str,
                   always_send: Optional[bool] = None, *,
                   family: int = 4) -> Dict[str, Any]:
        """Добавить/обновить опцию без class-tags в пространстве службы."""
        if not name:
            raise ValueError("Не задано имя опции")
        if family not in (4, 6):
            raise ValueError("Unsupported DHCP family: " + str(family))
        space = f"dhcp{family}"
        opts = DhcpConfig.options_of(container)
        matches = [i for i, o in enumerate(opts)
                   if o.get("name") == name
                   and (o.get("space") or space) == space
                   and not o.get("client-classes")]
        if len(matches) > 1:
            raise ValueError("Найдено несколько одинаковых опций. Выберите запись для редактирования.")
        if matches:
            index = matches[0]
        else:
            opts.append({"name": name})
            index = len(opts) - 1
        return DhcpConfig.update_option(container, index, name, data, always_send)

    @staticmethod
    def update_option(container: Dict[str, Any], index: int, name: str, data: str,
                      always_send: Optional[bool] = None) -> Dict[str, Any]:
        """Изменить выбранную запись, сохранив space/code и неизвестные поля."""
        opts = DhcpConfig.options_of(container)
        if not 0 <= index < len(opts):
            raise IndexError(f"Нет опции с индексом {index}")
        entry = opts[index]
        if not name and "code" not in entry:
            raise ValueError("Не задано имя или код опции")
        if name:
            entry["name"] = name
        else:
            entry.pop("name", None)
        entry["data"] = data
        if always_send is not None:
            if always_send:
                entry["always-send"] = True
            else:
                entry.pop("always-send", None)
        return entry

    @staticmethod
    def remove_option(container: Dict[str, Any], index: int) -> None:
        opts = DhcpConfig.options_of(container)
        if 0 <= index < len(opts):
            del opts[index]
        else:
            raise IndexError(f"Нет опции с индексом {index}")

    # -- служебное --------------------------------------------------------

    def clone(self) -> "DhcpConfig":
        return DhcpConfig(
            family=self.family,
            root=copy.deepcopy(self.root),
            path=self.path,
            configured=self.configured,
        )


class KeaProject:
    """Проект целиком: обе службы DHCPv4 и DHCPv6.

    Служба DHCPv6 может быть «не сконфигурирована» — в этом случае её файл
    не создаётся, а в дереве UI узел IPv6 помечается особой пиктограммой.
    """

    DEFAULT_V4_NAME = "kea-dhcp4.conf"
    DEFAULT_V6_NAME = "kea-dhcp6.conf"

    def __init__(self, dhcp4: Optional[DhcpConfig] = None,
                 dhcp6: Optional[DhcpConfig] = None,
                 directory: Optional[str] = None):
        # DHCPv4 существует всегда (базовый сценарий проекта)
        self.dhcp4 = dhcp4 or DhcpConfig.new(4)
        # DHCPv6 может быть None -> не сконфигурирована
        self.dhcp6 = dhcp6
        self.directory = directory
        # Активный бэкенд (FileBackend или ApiBackend). Для офлайн-режима,
        # загруженного через load_dir, остаётся None до явной установки.
        self.backend = None

    # -- признаки состояния ----------------------------------------------

    @property
    def dhcp6_configured(self) -> bool:
        return self.dhcp6 is not None and self.dhcp6.configured

    def enable_dhcp6(self) -> DhcpConfig:
        """Включить конфигурирование DHCPv6 (создать пустую конфигурацию)."""
        if self.dhcp6 is None:
            self.dhcp6 = DhcpConfig.new(6)
        else:
            self.dhcp6.configured = True
        return self.dhcp6

    def disable_dhcp6(self) -> None:
        """Пометить DHCPv6 как не конфигурируемую (файл не будет записан)."""
        if self.dhcp6 is not None:
            self.dhcp6.configured = False

    # -- загрузка / сохранение -------------------------------------------

    @classmethod
    def load_dir(cls, directory: str,
                 v4_name: Optional[str] = None,
                 v6_name: Optional[str] = None) -> "KeaProject":
        """Загрузить проект из каталога с conf-файлами."""
        v4_name = v4_name or cls.DEFAULT_V4_NAME
        v6_name = v6_name or cls.DEFAULT_V6_NAME
        v4_path = os.path.join(directory, v4_name)
        v6_path = os.path.join(directory, v6_name)

        dhcp4 = (DhcpConfig.load(v4_path, 4)
                 if os.path.isfile(v4_path) else DhcpConfig.new(4))
        dhcp6 = DhcpConfig.load(v6_path, 6) if os.path.isfile(v6_path) else None
        return cls(dhcp4=dhcp4, dhcp6=dhcp6, directory=directory)

    def save_targets(self, directory: Optional[str] = None):
        """Resolve destinations without modifying the project (also used by preview)."""
        directory = directory or self.directory
        if not directory:
            raise ValueError("Не задан каталог для сохранения")
        targets = []
        for cfg, default_name in ((self.dhcp4, self.DEFAULT_V4_NAME),
                                  (self.dhcp6, self.DEFAULT_V6_NAME)):
            if cfg is not None and (cfg.family == 4 or cfg.configured):
                name = os.path.basename(cfg.path) if cfg.path else default_name
                targets.append((cfg, os.path.join(directory, name)))
        return targets

    def save_dir(self, directory: Optional[str] = None) -> List[str]:
        """Сохранить обе службы. DHCPv6 записывается только если настроена.

        Возвращает список записанных путей.
        """
        directory = directory or self.directory
        if not directory:
            raise ValueError("Не задан каталог для сохранения")
        from .hooks import validate_config
        for cfg, _path in self.save_targets(directory):
            validate_config(cfg.dhcp, cfg.family)
        os.makedirs(directory, exist_ok=True)
        targets = self.save_targets(directory)
        jsonc.dump_many([(cfg.root, path) for cfg, path in targets])
        written = []
        for cfg, path in targets:
            cfg.path = path
            written.append(path)

        self.directory = directory
        return written

    def service(self, family: int) -> Optional[DhcpConfig]:
        return self.dhcp4 if family == 4 else self.dhcp6
