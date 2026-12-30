"""Local operations on a lease snapshot; these never change a running server."""

from __future__ import annotations

import csv
import ipaddress
import re
import time

from .config import DhcpConfig


def _identifier(value):
    return str(value).lower().replace(":", "").replace("-", "")


def filter_leases(records, query="", subnet_id="", state="all", now=None):
    """Return source indices, preserving identity when sorting/filtering the UI."""
    now = time.time() if now is None else now
    query = query.strip().casefold()
    try:
        network = ipaddress.ip_network(query, strict=False) if "/" in query else None
    except ValueError:
        network = None
    hex_query = _identifier(query)
    is_hex = bool(query and re.fullmatch(r"[0-9a-f:-]+", query))
    result = []
    for index, record in enumerate(records):
        if subnet_id and str(record.subnet_id) != str(subnet_id):
            continue
        if state == "active" and not record.is_active(now):
            continue
        if state == "expired" and not (record.state == 0 and record.expire <= now):
            continue
        if state not in ("all", "active", "expired") and str(record.state) != str(state):
            continue
        values = (record.address, record.hwaddr, record.duid, record.client_id, record.hostname)
        matches = not query or any(query in value.casefold() for value in values)
        if is_hex:
            matches |= any(hex_query in _identifier(value)
                           for value in (record.hwaddr, record.duid, record.client_id))
        if network is not None:
            try:
                matches |= ipaddress.ip_address(record.address) in network
            except ValueError:
                pass
        if matches:
            result.append(index)
    return result


EXPORT_FIELDS = ("address", "hwaddr", "duid", "client_id", "hostname", "subnet_id",
                 "lease_type", "state", "valid_lifetime", "expire", "prefix_len")


def export_leases(path, records):
    """Export an analysis CSV (UTF-8 BOM), not a Kea memfile database."""
    with open(path, "w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(EXPORT_FIELDS)
        for record in records:
            values = []
            for key in EXPORT_FIELDS:
                value = getattr(record, key)
                # Hostnames/identifiers can originate from untrusted clients.
                if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                    value = "'" + value
                values.append(value)
            writer.writerow(values)


def reservation_from_lease(cfg, record):
    """Find exactly the source subnet and prepare a supported address reservation."""
    matches = [sub for sub in cfg.subnets()
               if record.subnet_id and str(sub.get("id")) == str(record.subnet_id)]
    if len(matches) != 1:
        raise ValueError(_("Не найдена единственная подсеть с ID {}.").format(record.subnet_id))
    if not record.is_active():
        raise ValueError(_("Выберите действующую активную аренду."))
    if cfg.family == 6 and str(record.lease_type) not in ("", "0", "IA_NA", "2", "IA_PD"):
        raise ValueError(_("Создание резервирования поддерживает IPv6 IA_NA и IA_PD; IA_TA не поддерживается."))
    subnet = matches[0]
    if cfg.family == 4:
        if not record.hwaddr and not record.client_id:
            raise ValueError(_("В аренде нет MAC или client-id"))
        values = dict(hw_address=record.hwaddr, client_id=record.client_id if not record.hwaddr else None,
                      ip_address=record.address, hostname=record.hostname)
    else:
        values = dict(hw_address="" if record.duid else record.hwaddr,
                      duid=record.duid, hostname=record.hostname)
        if str(record.lease_type) in ("2", "IA_PD"):
            from .prefix_delegation import length, network
            if record.prefix_len is None:
                raise ValueError(_("В аренде IA_PD отсутствует длина префикса"))
            length(record.prefix_len, "prefix-len")
            values['prefixes'] = [str(network(f"{record.address}/{record.prefix_len}"))]
        else:
            values['ip_addresses'] = [record.address]
    fields = DhcpConfig.reservation_fields(subnet, **values)
    # A client may already be reserved under a different identifier type.
    identities = dict(fields)
    for key, value in (("hw-address", record.hwaddr), ("duid", record.duid),
                       ("client-id", record.client_id)):
        if value:
            identities[key] = value
    check_reservation_conflicts(cfg, subnet, identities)
    return subnet, {key: value for key, value in fields.items() if value is not None}


def check_reservation_conflicts(cfg, subnet, fields):
    """Check target subnet and global config; external host databases are not read."""
    from .reservations import identifier, unique_addresses
    unique = unique_addresses(cfg)
    addresses = fields.get("ip-addresses") or [fields.get("ip-address")]
    addresses = {ipaddress.ip_address(value) for value in addresses if value}
    existing = list(subnet.get("reservations", [])) + list(cfg.dhcp.get("reservations", []))
    for reservation in existing:
        from .prefix_delegation import network
        if unique and fields.get('prefixes') and reservation.get('prefixes'):
            if {network(p) for p in fields['prefixes']} & {network(p) for p in reservation['prefixes']}:
                raise ValueError(_('IPv6-префикс уже зарезервирован в подсети или глобально'))
        for key in ("hw-address", "duid", "client-id"):
            if fields.get(key) and reservation.get(key) and identifier(fields[key]) == identifier(reservation[key]):
                raise ValueError(_("Резервирование с таким идентификатором уже существует в подсети или глобально."))
        old_addresses = reservation.get("ip-addresses") or [reservation.get("ip-address")]
        for value in old_addresses:
            try:
                conflict = value and ipaddress.ip_address(value) in addresses
            except ValueError:
                continue
            if unique and conflict:
                raise ValueError(_("Адрес {} уже зарезервирован в подсети или глобально.").format(value))


def add_lease_reservation(cfg, subnet, values):
    if not any(candidate is subnet for candidate in cfg.subnets()):
        raise ValueError(_("Подсеть больше не существует в конфигурации."))
    fields = DhcpConfig.reservation_fields(subnet, **values)
    check_reservation_conflicts(cfg, subnet, fields)
    return cfg.add_reservation(subnet, **values)
