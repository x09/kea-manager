"""Read-only HA monitoring through the selected DHCP service's control API."""

from dataclasses import dataclass
from typing import Optional

from . import ha


@dataclass(frozen=True)
class PeerStatus:
    online: Optional[bool] = None
    state: str = ""
    age: Optional[int] = None
    historical: bool = False


def identity(config):
    """Compare the edited relationship with the running one before naming peers."""
    return (config.get("this-server-name"), config.get("mode"),
            sorted((p.get("name", ""), p.get("url", ""), p.get("role", ""))
                   for p in config.get("peers", [])))


def parse_status(response, config):
    if not isinstance(response, dict) or response.get("result") != 0:
        raise ValueError(_("Некорректный ответ status-get."))
    args = response.get("arguments")
    if not isinstance(args, dict):
        raise ValueError(_("Некорректный ответ status-get."))
    relationships = args.get("high-availability", [])
    if not isinstance(relationships, list):
        raise ValueError(_("Некорректный ответ status-get."))
    matches = []
    for relation in relationships:
        if not isinstance(relation, dict):
            continue
        servers = relation.get("ha-servers", {})
        if not isinstance(servers, dict) or not isinstance(servers.get("local"), dict):
            continue
        if (servers["local"].get("server-name") == config.get("this-server-name")
                and relation.get("ha-mode") == config.get("mode")):
            matches.append(servers)
    if len(matches) != 1:
        raise ValueError(_("Сервер не сообщил однозначное состояние этой HA-группы."))
    peers = config.get("peers", [])
    result = {}
    for side in ("local", "remote"):
        entry = matches[0].get(side)
        if not isinstance(entry, dict):
            continue
        name = entry.get("server-name")
        candidates = [p for p in peers if p.get("name") == name]
        if len(candidates) != 1 or candidates[0].get("role") != entry.get("role"):
            continue
        if side == "remote" and name == config.get("this-server-name"):
            continue
        if side == "local":
            state = entry.get("state", "")
            result[name] = PeerStatus(True, state if isinstance(state, str) else "")
        else:
            contact = entry.get("in-touch") is True
            interrupted = entry.get("communication-interrupted")
            online = False if interrupted is True else True if contact and interrupted is False else None
            state = entry.get("last-state", "") if contact else ""
            age = entry.get("age") if contact else None
            if type(age) is not int or age < 0:
                age = None
            result[name] = PeerStatus(online, state if isinstance(state, str) else "", age, True)
    return result


def read_status(client, family, config, cancelled=lambda: False):
    # Resolve against the running configuration, including after unsaved edits.
    if cancelled():
        return {}
    response = client.send_command("config-get")
    body = response.get("arguments", {}).get("Dhcp" + str(family), {})
    entry = ha.find_ha_entry(body)
    running = (entry or {}).get("parameters", {}).get("high-availability", [])
    matches = [r for r in running if isinstance(r, dict) and identity(r) == identity(config)]
    if len(matches) != 1:
        raise ValueError(_("Настройки HA отличаются от работающей конфигурации. Сохраните изменения или загрузите конфигурацию заново."))
    if cancelled():
        return {}
    return parse_status(client.send_command("status-get"), config)
