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
                 "lease_type", "state", "valid_lifetime", "expire")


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
    if cfg.family == 6 and str(record.lease_type) not in ("", "0", "IA_NA"):
        raise ValueError(_("Создание резервирования поддерживает IPv6 IA_NA; IA_PD и IA_TA не поддерживаются."))
    subnet = matches[0]
    if cfg.family == 4:
        if not record.hwaddr:
            raise ValueError(_("В аренде нет MAC. Создание IPv4-резервирования по client-id пока не поддерживается."))
        values = dict(hw_address=record.hwaddr, ip_address=record.address, hostname=record.hostname)
    else:
        values = dict(hw_address="" if record.duid else record.hwaddr,
                      duid=record.duid, ip_addresses=[record.address], hostname=record.hostname)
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
    addresses = fields.get("ip-addresses") or [fields.get("ip-address")]
    addresses = {ipaddress.ip_address(value) for value in addresses if value}
    existing = list(subnet.get("reservations", [])) + list(cfg.dhcp.get("reservations", []))
    for reservation in existing:
        for key in ("hw-address", "duid", "client-id"):
            if fields.get(key) and reservation.get(key) and _identifier(fields[key]) == _identifier(reservation[key]):
                raise ValueError(_("Резервирование с таким идентификатором уже существует в подсети или глобально."))
        old_addresses = reservation.get("ip-addresses") or [reservation.get("ip-address")]
        for value in old_addresses:
            try:
                conflict = value and ipaddress.ip_address(value) in addresses
            except ValueError:
                continue
            if conflict:
                raise ValueError(_("Адрес {} уже зарезервирован в подсети или глобально.").format(value))


def add_lease_reservation(cfg, subnet, values):
    if not any(candidate is subnet for candidate in cfg.subnets()):
        raise ValueError(_("Подсеть больше не существует в конфигурации."))
    fields = DhcpConfig.reservation_fields(subnet, **values)
    check_reservation_conflicts(cfg, subnet, fields)
    return DhcpConfig.add_reservation(subnet, **values)
