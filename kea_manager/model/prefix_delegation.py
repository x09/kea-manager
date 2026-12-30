"""IPv6 prefix delegation validation and transactional pool editing (Kea 3.2)."""
import copy
import ipaddress

POOL_KEYS = ('prefix', 'prefix-len', 'delegated-len', 'excluded-prefix',
             'excluded-prefix-len', 'client-classes')


def network(value):
    try:
        if not isinstance(value, str) or '/' not in value or '%' in value:
            raise ValueError()
        net = ipaddress.IPv6Network(value.strip(), strict=True)
        if net.prefixlen == 0 or net.network_address.is_multicast:
            raise ValueError()
        return net
    except ValueError:
        raise ValueError(_('Некорректный IPv6-префикс CIDR (адрес должен быть началом сети): {}').format(value)) from None


def length(value, key, minimum=0):
    if type(value) is not int or not minimum <= value <= 128:
        raise ValueError(_('{}: длина должна быть целым числом от {} до 128').format(key, minimum))
    return value


def exclusion(parent, value):
    excluded = network(value)
    if excluded.prefixlen <= parent.prefixlen or not excluded.subnet_of(parent):
        raise ValueError(_('Исключаемый префикс {} должен быть строго внутри {}').format(value, parent))
    return excluded


def pool_network(pool):
    if not isinstance(pool, dict):
        raise ValueError(_('PD-пул должен быть объектом'))
    pool_classes(pool)
    prefix_len = length(pool.get('prefix-len'), 'prefix-len', 1)
    delegated_len = length(pool.get('delegated-len'), 'delegated-len', 1)
    if delegated_len < prefix_len:
        raise ValueError(_('delegated-len должен быть не меньше prefix-len'))
    prefix = pool.get('prefix')
    if not isinstance(prefix, str) or '/' in prefix:
        raise ValueError(_('prefix должен содержать IPv6-адрес без /длины'))
    net = network(f'{prefix}/{prefix_len}')
    excluded = pool.get('excluded-prefix', '::')
    excluded_len = length(pool.get('excluded-prefix-len', 0), 'excluded-prefix-len')
    # Kea represents a disabled exclusion as :: / 0, or omits both keys.
    if excluded_len == 0 and excluded == '::':
        return net
    if not isinstance(excluded, str) or '/' in excluded or excluded == '::' or excluded_len == 0:
        raise ValueError(_('Задайте excluded-prefix и excluded-prefix-len вместе'))
    # Kea derives the subnet-id bits of the exclusion relative to the first
    # delegated prefix, then applies them to each prefix allocated from the pool.
    first = ipaddress.IPv6Network((net.network_address, delegated_len))
    exclusion(first, f'{excluded}/{excluded_len}')
    return net


def pool_classes(pool):
    """Read either Kea class format; never silently combine both formats."""
    if 'client-class' in pool and 'client-classes' in pool:
        raise ValueError(_('Нельзя задавать client-class и client-classes одновременно'))
    if 'client-class' in pool:
        value = pool['client-class']
        if not isinstance(value, str):
            raise ValueError(_('Классы должны быть непустыми строками'))
        return [value] if value else []
    values = pool.get('client-classes', [])
    if not isinstance(values, list) or any(not isinstance(x, str) or not x.strip() for x in values):
        raise ValueError(_('Классы должны быть непустыми строками'))
    return values.copy()


def validate_pools(subnet):
    pools = subnet.get('pd-pools', [])
    if not isinstance(pools, list):
        raise ValueError(_('pd-pools должен быть массивом'))
    networks = []
    for pool in pools:
        net = pool_network(pool)
        for previous in networks:
            if net.overlaps(previous):
                raise ValueError(_('PD-пулы {} и {} пересекаются').format(previous, net))
        networks.append(net)


def reservation_fields(prefixes, excluded_prefixes):
    if not isinstance(prefixes, list) or not isinstance(excluded_prefixes, list):
        raise ValueError(_('prefixes и excluded-prefixes должны быть массивами'))
    nets = [network(value) for value in prefixes]
    if len(nets) != len(set(nets)):
        raise ValueError(_('Префиксы резервирования не должны повторяться'))
    if excluded_prefixes and len(excluded_prefixes) != len(prefixes):
        raise ValueError(_('Каждому префиксу должна соответствовать строка исключения (можно пустая)'))
    exclusions = []
    for parent, value in zip(nets, excluded_prefixes):
        if not isinstance(value, str):
            raise ValueError(_('Исключение должно быть строкой IPv6 CIDR или пустой строкой'))
        exclusions.append(str(exclusion(parent, value)) if value.strip() else '')
    return {'prefixes': [str(n) for n in nets] or None,
            'excluded-prefixes': exclusions if any(exclusions) else None}


def validate_reservations(container):
    for entry in container.get('reservations', []):
        if 'prefixes' in entry or 'excluded-prefixes' in entry:
            reservation_fields(entry.get('prefixes', []), entry.get('excluded-prefixes', []))
            # Editors normalize an empty exclusion list by removing the key.
            # Raw configurations must already match Kea's positional format.
            if 'excluded-prefixes' in entry and ('prefixes' not in entry or
                    len(entry['excluded-prefixes']) != len(entry['prefixes'])):
                raise ValueError(_('Каждому префиксу должна соответствовать строка исключения (можно пустая)'))


def validate_configuration(cfg):
    containers = [cfg.dhcp, *cfg.subnets()]
    if cfg.family != 6:
        if any('pd-pools' in c or any('prefixes' in r or 'excluded-prefixes' in r
                                    for r in c.get('reservations', [])) for c in containers):
            raise ValueError(_('Делегирование префиксов доступно только для DHCPv6'))
        return
    validate_reservations(cfg.dhcp)
    for subnet in cfg.subnets():
        validate_pools(subnet)
        validate_reservations(subnet)


def edit_pool(cfg, subnet, values, index=None, *, commit=True):
    if cfg.family != 6 or not any(s is subnet for s in cfg.subnets()):
        raise ValueError(_('Выберите подсеть DHCPv6 для PD-пула'))
    entries = subnet.get('pd-pools', [])
    if not isinstance(entries, list):
        raise ValueError(_('pd-pools должен быть массивом'))
    if index is not None and not 0 <= index < len(entries):
        raise ValueError(_('PD-пул больше не существует'))
    candidate = copy.deepcopy(cfg)
    position = next(i for i, s in enumerate(cfg.subnets()) if s is subnet)
    proposed_subnet = candidate.subnets()[position]
    proposed = proposed_subnet.setdefault('pd-pools', [])
    original = entries[index] if index is not None else None
    # A malformed imported row can be explicitly repaired by the editor.
    entry = copy.deepcopy(original) if isinstance(original, dict) else {}
    for key in POOL_KEYS[:-1]:
        if key not in values:
            continue
        if values[key] is None:
            entry.pop(key, None)
        else:
            entry[key] = values[key]
    if 'client-class' in values or 'client-classes' in values:
        classes = pool_classes({k: v for k, v in values.items()
                                if k in ('client-class', 'client-classes') and v is not None})
        entry.pop('client-class', None)
        entry.pop('client-classes', None)
        if classes:
            entry['client-classes'] = list(dict.fromkeys(classes))
    if index is None:
        proposed.append(entry)
    else:
        proposed[index] = entry
    # Includes overlap, prefix syntax and effective SFLQ pool size checks.
    candidate.validate()
    if not commit:
        return entry
    if index is None:
        subnet.setdefault('pd-pools', []).append(entry)
    elif isinstance(original, dict):
        entries[index].clear()
        entries[index].update(entry)
    else:
        entries[index] = entry
    return entry


def remove_pool(cfg, subnet, index):
    if cfg.family != 6 or not any(s is subnet for s in cfg.subnets()):
        raise ValueError(_('Выберите подсеть DHCPv6 для PD-пула'))
    entries = subnet.get('pd-pools', [])
    if not isinstance(entries, list):
        raise ValueError(_('pd-pools должен быть массивом'))
    if not 0 <= index < len(entries):
        raise ValueError(_('PD-пул больше не существует'))
    del entries[index]
