"""Validation of editable reservation fields without rebuilding unknown data."""
import ipaddress
import re
from ..util import validators as V

IDENTIFIERS = ('hw-address', 'duid', 'client-id', 'circuit-id', 'flex-id')


def identifier(value):
    # Quoted identifiers are case-sensitive text; unquoted ones are hex bytes.
    if value.startswith("'") and value.endswith("'"):
        return value[1:-1].encode('utf-8').hex()
    return value.lower().replace(':', '').replace('-', '')


def reservation_fields(subnet, hw_address='', ip_address=None, hostname=None, *,
                       duid=None, ip_addresses=None, client_id=None, circuit_id=None,
                       flex_id=None, family=None, next_server=None,
                       server_hostname=None, boot_file_name=None, client_classes=None,
                       prefixes=None, excluded_prefixes=None):
    net = ipaddress.ip_network(subnet['subnet'], strict=False) if subnet.get('subnet') else None
    family = net.version if net else family
    if family not in (4, 6):
        raise ValueError(_('Укажите семейство для глобального резервирования'))
    values = dict(zip(IDENTIFIERS, (hw_address, duid, client_id, circuit_id, flex_id)))
    values = {k: (v or '').strip() for k, v in values.items()}
    present = [(k, v) for k, v in values.items() if v]
    if len(present) != 1:
        raise ValueError(_('Укажите ровно один идентификатор резервирования'))
    key, value = present[0]
    if family == 6 and key in ('client-id', 'circuit-id'):
        raise ValueError(_('Этот идентификатор доступен только для DHCPv4'))
    if key == 'hw-address':
        ok, msg = V.validate_hw_address(value)
        if not ok:
            raise ValueError(msg)
    elif not (len(value) > 2 and value.startswith("'") and value.endswith("'")):
        if not re.fullmatch(r'(?:[0-9a-fA-F]{2})+|[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2})+', value):
            raise ValueError(_('Идентификатор: байты hex через двоеточие или строка в одинарных кавычках'))
    size = len(identifier(value)) // 2
    limit = 255 if key == 'client-id' else 128
    if key != 'hw-address' and size > limit:
        raise ValueError(_('Поле {}: максимум {} байт').format(key, limit))
    if family == 4 and ip_addresses is not None:
        raise ValueError(_('Для IPv4 используется одиночный ip-address'))
    addresses = list(ip_addresses) if ip_addresses is not None else [ip_address] if ip_address else []
    normalized = []
    for address in addresses:
        parsed = ipaddress.ip_address(address.strip())
        if parsed.version != family:
            raise ValueError(_('Неверное семейство IP-адреса'))
        if (family == 4 and str(parsed) in ('0.0.0.0', '255.255.255.255')) or (family == 6 and parsed.is_multicast):
            raise ValueError(_('Недопустимый адрес резервирования: {}').format(address))
        if net and parsed not in net:
            raise ValueError(_('Адрес {} вне подсети {}').format(address, str(net)))
        normalized.append(str(parsed))
    if len(set(normalized)) != len(normalized):
        raise ValueError(_('Адреса резервирования не должны повторяться'))
    fields = {k: v or None for k, v in values.items()}
    fields['hostname'] = (hostname or '').strip() or None
    if family == 6:
        fields.update({'ip-address': None, 'ip-addresses': normalized or None})
    else:
        fields['ip-address'] = normalized[0] if normalized else None
    for key, value, limit in (('next-server', next_server, None),
                              ('server-hostname', server_hostname, 63),
                              ('boot-file-name', boot_file_name, 127)):
        if value is None:
            continue  # old callers preserve PXE fields
        if family != 4:
            if value:
                raise ValueError(_('Поля PXE доступны только для DHCPv4'))
            continue
        value = value.strip()
        if key == 'next-server' and value:
            if ipaddress.ip_address(value).version != 4 or value == '255.255.255.255':
                raise ValueError(_('next-server должен быть IPv4-адресом'))
        if limit and len(value.encode('utf-8')) > limit:
            raise ValueError(_('Поле {}: максимум {} байт').format(key, limit))
        fields[key] = value or None
    if client_classes is not None:
        if not isinstance(client_classes, list) or any(not isinstance(x, str) or not x.strip() for x in client_classes):
            raise ValueError(_('Классы должны быть непустыми строками'))
        fields['client-classes'] = list(dict.fromkeys(client_classes)) or None
    if prefixes is not None or excluded_prefixes is not None:
        if family != 6:
            raise ValueError(_('Делегирование префиксов доступно только для DHCPv6'))
        from .prefix_delegation import reservation_fields as prefix_fields
        fields.update(prefix_fields(prefixes if prefixes is not None else [],
                                    excluded_prefixes if excluded_prefixes is not None else []))
    return fields


def entries(container):
    result = container.get('reservations', [])
    if not isinstance(result, list) or any(not isinstance(r, dict) for r in result):
        raise ValueError(_('reservations должен быть массивом объектов'))
    return result


def unique_addresses(cfg):
    value = cfg.dhcp.get('ip-reservations-unique', True)
    if type(value) is not bool:
        raise ValueError(_('Некорректное значение параметра {}').format('ip-reservations-unique'))
    return value


def resource_keys(entry):
    from .prefix_delegation import network
    addresses = entry.get('ip-addresses', [])
    prefixes = entry.get('prefixes', [])
    if not isinstance(addresses, list) or not isinstance(prefixes, list):
        raise ValueError(_('ip-addresses и prefixes должны быть массивами'))
    addresses = addresses + ([entry['ip-address']] if entry.get('ip-address') else [])
    keys = set()
    for address in addresses:
        if not isinstance(address, str):
            raise ValueError(_('Неверное семейство IP-адреса'))
        parsed = ipaddress.ip_address(address)
        # Kea uses IPv4 0.0.0.0 for an identifier-only reservation.
        if parsed != ipaddress.IPv4Address('0.0.0.0'):
            keys.add(('address', parsed))
    keys.update(('prefix', network(prefix)) for prefix in prefixes)
    return keys


def identity_keys(entry):
    keys = set()
    for key in IDENTIFIERS:
        value = entry.get(key)
        if value:
            if not isinstance(value, str):
                raise ValueError(_('Идентификатор резервирования должен быть строкой'))
            keys.add((key, identifier(value)))
    return keys


def check_duplicates(container, fields, ignore=None, *, ip_reservations_unique=True):
    identities = identity_keys(fields)
    resources = resource_keys(fields) if ip_reservations_unique else set()
    for existing in entries(container):
        if existing is ignore:
            continue
        if identities & identity_keys(existing):
            raise ValueError(_('Резервирование с таким идентификатором уже существует'))
        if ip_reservations_unique and resources & resource_keys(existing):
            raise ValueError(_('Адрес или префикс уже зарезервирован в выбранном разделе'))


def validate_configuration(cfg):
    unique = unique_addresses(cfg)
    for container in [cfg.dhcp, *cfg.subnets()]:
        identities, resources = set(), set()
        for entry in entries(container):
            ids, keys = identity_keys(entry), resource_keys(entry)
            if identities & ids:
                raise ValueError(_('Резервирование с таким идентификатором уже существует'))
            if unique and resources & keys:
                raise ValueError(_('Адрес или префикс уже зарезервирован в выбранном разделе'))
            identities.update(ids)
            resources.update(keys)
