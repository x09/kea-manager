"""Scoped Kea 3.2 settings. Explicit values stay in their original scope."""
import copy
import ipaddress
import math

TIMERS = ('min-valid-lifetime', 'valid-lifetime', 'max-valid-lifetime',
          'renew-timer', 'rebind-timer')
PREFERRED = ('min-preferred-lifetime', 'preferred-lifetime', 'max-preferred-lifetime')
BOOLS = ('calculate-tee-times', 'reservations-global', 'reservations-in-subnet',
         'reservations-out-of-pool')
RATIOS = ('t1-percent', 't2-percent', 'adaptive-lease-time-threshold')


def defaults(family):
    """Defaults from Kea 3.2 SimpleParser4/6, used without writing them out."""
    values = {'valid-lifetime': 7200, 'allocator': 'iterative',
              'adaptive-lease-time-threshold': 1.0,
              'calculate-tee-times': family == 6, 't1-percent': .5,
              't2-percent': .875 if family == 4 else .8,
              'reservations-global': False, 'reservations-in-subnet': True,
              'reservations-out-of-pool': False, 'ip-reservations-unique': True}
    if family == 6:
        values['pd-allocator'] = 'iterative'
    return values


def fields(family, scope):
    result = dict.fromkeys(TIMERS, 'int')
    if family == 6:
        result.update(dict.fromkeys(PREFERRED, 'int'))
    result.update(dict.fromkeys(BOOLS, 'bool'))
    result.update(dict.fromkeys(RATIOS, 'ratio'))
    result['allocator'] = ('iterative', 'random', 'flq', 'shared-flq') if family == 4 else ('iterative', 'random', 'shared-flq')
    if family == 6:
        result['pd-allocator'] = ('iterative', 'random', 'flq', 'shared-flq')
    if scope != 'global':
        result.update({'interface': 'text', 'relay': 'relay'})
        if family == 6:
            result['interface-id'] = 'text'
    else:
        result['host-reservation-identifiers'] = 'identifiers'
        result['ip-reservations-unique'] = 'bool'
    return result


def scopes(cfg):
    yield cfg.dhcp, 'global', []
    for network in cfg.shared_networks():
        yield network, 'shared', [cfg.dhcp]
        for subnet in cfg.subnets_in(network):
            yield subnet, 'subnet', [network, cfg.dhcp]
    for subnet in cfg.subnets_in():
        yield subnet, 'subnet', [cfg.dhcp]


def context(cfg, target):
    for node, scope, parents in scopes(cfg):
        if node is target:
            return scope, parents
    raise ValueError(_('Настройки не принадлежат этой службе'))


def inherited(key, parents, family=4):
    for parent in parents:
        if key in parent:
            return parent[key], parent.get('name', _('служба'))
    return defaults(family).get(key), _('по умолчанию Kea')


def parse(raw, kind, key, family):
    raw = raw.strip()
    if not raw:
        return None
    try:
        if kind == 'int':
            value = int(raw)
            if not 0 <= value <= 4294967295:
                raise ValueError()
            return value
        if kind == 'ratio':
            value = float(raw)
            if not math.isfinite(value) or not 0 < value <= 1 or (key != 'adaptive-lease-time-threshold' and value == 1):
                raise ValueError()
            return value
        if kind == 'bool':
            if raw not in ('true', 'false'):
                raise ValueError()
            return raw == 'true'
        if isinstance(kind, tuple):
            if raw not in kind:
                raise ValueError()
        if kind == 'relay':
            values = [str(ipaddress.ip_address(x)) for x in raw.replace(',', ' ').split()]
            if any(ipaddress.ip_address(x).version != family for x in values):
                raise ValueError()
            if len(values) != len(set(values)):
                raise ValueError()
            return {'ip-addresses': values}
        if kind == 'identifiers':
            values = raw.replace(',', ' ').split()
            allowed = ('hw-address', 'duid', 'flex-id') if family == 6 else ('hw-address', 'duid', 'client-id', 'circuit-id', 'flex-id')
            if any(x not in allowed for x in values) or len(values) != len(set(values)):
                raise ValueError()
            return values
        return raw
    except (ValueError, OverflowError):
        raise ValueError(_('Некорректное значение параметра {}').format(key)) from None


def effective(node, parents, family=4):
    result = defaults(family)
    for ancestor in reversed(parents):
        result.update(ancestor)
    result.update(node)
    return result


def lifetime_triplet(values, stem):
    """Match Kea's triplet rules after defaults and field inheritance."""
    value = values.get(stem)
    low, high = values.get('min-' + stem), values.get('max-' + stem)
    if value is None:
        if low is not None and high is not None:
            raise ValueError(_('Для min/max требуется значение {}').format(stem))
        value = low if low is not None else high
    if value is None:
        return None  # preferred-lifetime may remain unspecified in Kea.
    low = value if low is None else low
    high = value if high is None else high
    if not low <= value <= high:
        raise ValueError(_('Должно выполняться min ≤ значение ≤ max: {}').format(stem))
    return low, value, high


def configuration_warnings(cfg):
    """Advisory timer checks for an already validated configuration."""
    messages = []
    for node, scope, parents in scopes(cfg):
        e = effective(node, parents, cfg.family)
        t1, t2 = e.get('renew-timer', 0), e.get('rebind-timer', 0)
        lifetime = lifetime_triplet(e, 'valid-lifetime')[1]
        if ((t1 and t2 and t1 >= t2) or (t1 and t1 >= lifetime) or
                (t2 and t2 >= lifetime)):
            label = node.get('subnet') if scope == 'subnet' else node.get('name', _('служба'))
            messages.append(_('DHCP{} — {}: проверьте T1={}, T2={}, valid-lifetime={}. '
                              'Kea может скорректировать таймеры или не передать их клиенту.').format(
                                  cfg.family, label, t1, t2, lifetime))
    return messages


def validate_configuration(cfg):
    from .reservations import validate_configuration as validate_reservations
    from .prefix_delegation import validate_configuration as validate_pd
    validate_reservations(cfg)
    validate_pd(cfg)
    for node, scope, parents in scopes(cfg):
        schema = fields(cfg.family, scope)
        for key, kind in schema.items():
            if key not in node:
                continue
            value = node[key]
            valid = True
            if kind == 'int':
                valid = type(value) is int and 0 <= value <= 4294967295
            elif kind == 'ratio':
                valid = type(value) in (int, float) and math.isfinite(value) and 0 < value <= 1
                if key != 'adaptive-lease-time-threshold':
                    valid = valid and value < 1
            elif kind == 'bool':
                valid = type(value) is bool
            elif isinstance(kind, tuple):
                valid = value in kind
            elif kind == 'relay':
                valid = isinstance(value, dict) and isinstance(value.get('ip-addresses'), list)
                if valid:
                    try:
                        valid = all(isinstance(a, str) and ipaddress.ip_address(a).version == cfg.family for a in value['ip-addresses'])
                    except ValueError:
                        valid = False
            elif kind == 'text':
                valid = isinstance(value, str)
            elif kind == 'identifiers':
                valid = isinstance(value, list) and all(isinstance(x, str) for x in value)
                if valid:
                    parse(','.join(value), kind, key, cfg.family)
            if not valid:
                raise ValueError(_('Некорректное значение параметра {}').format(key))
        e = effective(node, parents, cfg.family)
        valid_lifetime = lifetime_triplet(e, 'valid-lifetime')
        preferred = lifetime_triplet(e, 'preferred-lifetime') if cfg.family == 6 else None
        if preferred and preferred[1] > valid_lifetime[1]:
            raise ValueError(_('preferred-lifetime не может превышать valid-lifetime'))
        if cfg.family == 6 and e.get('interface') and e.get('interface-id'):
            raise ValueError(_('Нельзя задавать interface и interface-id одновременно'))
        if e.get('t1-percent', .5) >= e.get('t2-percent', .875 if cfg.family == 4 else .8):
            raise ValueError(_('t1-percent должен быть меньше t2-percent'))
        # Only effective subnet settings constrain allocation. Parent defaults can
        # legitimately be overridden by every child (including allocator).
        if scope == 'subnet':
            allocator = e.get('allocator' if cfg.family == 4 else 'pd-allocator', 'iterative')
            if e.get('adaptive-lease-time-threshold', 1) < 1 and allocator != 'flq':
                raise ValueError(_('Адаптивная аренда требует FLQ (IPv6: pd-allocator) в подсети {}').format(node.get('subnet', '?')))
            if e['adaptive-lease-time-threshold'] < 1 and valid_lifetime[0] >= valid_lifetime[1]:
                raise ValueError(_('Для сокращения аренды min-valid-lifetime должен быть меньше valid-lifetime'))
            if cfg.family == 6 and e.get('pd-allocator') == 'shared-flq':
                for pool in node.get('pd-pools', []):
                    if pool['delegated-len'] - pool['prefix-len'] > 24:
                        raise ValueError(_('SFLQ: пул не может содержать более 16777216 префиксов'))
            if e.get('allocator') == 'shared-flq':
                for pool in node.get('pools', []):
                    raw = pool['pool']
                    if '/' in raw:
                        size = ipaddress.ip_network(raw, strict=False).num_addresses
                    else:
                        first, last = raw.split('-')
                        size = int(ipaddress.ip_address(last.strip())) - int(ipaddress.ip_address(first.strip())) + 1
                    if size > 16777216:
                        raise ValueError(_('SFLQ: пул не может содержать более 16777216 адресов'))
    for shared in cfg.shared_networks():
        interfaces = {shared.get('interface', '')}
        for subnet in cfg.subnets_in(shared):
            interfaces.add(effective(subnet, [shared, cfg.dhcp], cfg.family).get('interface', ''))
        interfaces.discard('')
        if len(interfaces) > 1:
            raise ValueError(_('Подсети общей сети {} должны использовать одинаковый interface').format(shared.get('name', '?')))


def apply_settings(cfg, target, raw):
    scope, _parents = context(cfg, target)
    schema = fields(cfg.family, scope)
    updates = {key: parse(value, schema[key], key, cfg.family) for key, value in raw.items()}
    candidate = copy.deepcopy(cfg)
    nodes = list(scopes(cfg))
    index = next(i for i, (node, _, _) in enumerate(nodes) if node is target)
    proposed = list(scopes(candidate))[index][0]
    for key, value in updates.items():
        if value is None:
            proposed.pop(key, None)
        elif key == 'relay':
            relay = copy.deepcopy(proposed.get('relay', {}))
            relay.update(value)
            proposed[key] = relay
        else:
            proposed[key] = value
    validate_configuration(candidate)
    warnings = configuration_warnings(candidate)
    # Commit only owned keys, preserving object identity of subnets and peers.
    for key in updates:
        if key in proposed:
            target[key] = proposed[key]
        else:
            target.pop(key, None)
    return warnings
