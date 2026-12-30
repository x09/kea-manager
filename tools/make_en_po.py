"""Генерация английского перевода kea-manager.po из карты переводов.

Извлекает все msgid из вызовов _() в исходниках, сопоставляет с
английскими переводами из TRANSLATIONS и пишет
kea_manager/locale/en/LC_MESSAGES/kea-manager.po. Строки без перевода
остаются с пустым msgstr (gettext вернёт оригинал) и печатаются в отчёте.
"""

import ast
import glob
import os

TRANSLATIONS = {
    "Получение статистики…": "Retrieving statistics…",
    "Применение конфигурации": "Applying configuration",
    "Проверка конфигурации…": "Checking configuration\u2026",
    "Ошибка применения": "Apply failed",
    "{}\nЧасть команд могла быть выполнена. Проверьте состояние сервера перед повтором.": "{}\nSome commands may have completed. Check the server state before retrying.",

    "Обязательны: {}": "Required: {}",
    "Обязателен parameters: {}; поля необязательны": "parameters: {} required; fields optional",
    "Требования: см. документацию": "Requirements: see documentation",
    "Необязательны": "Optional",
    "Не требуются": "Not required",
    "parameters должен быть JSON-объектом": "parameters must be a JSON object",
    "Нужен объект parameters: {} (можно пустой)": "parameters: {} is required (may be empty)",
    "Обязательный параметр {}: тип {}": "Required parameter {}: type {}",
    "Параметр {} не должен быть пустым": "Parameter {} must not be empty",
    "Параметр {} должен быть строкой": "Parameter {} must be a string",
    "hooks-libraries должен быть массивом": "hooks-libraries must be an array",
    "Запись hook должна содержать строку library": "A hook entry must contain a library string",
    "Библиотека не поддерживает эту службу DHCP": "This library does not support this DHCP service",
    "DHCP{}: ошибки hook-библиотек:\n{}": "DHCP{}: hook library errors:\n{}",
    "Ошибка: {} ": "Error: {} ",
    "{}: {}\nОткройте «Параметры…». До исправления конфигурация не будет сохранена.": "{}: {}\nOpen Parameters. Configuration cannot be saved until corrected.",
    "high-availability должен содержать объекты HA": "high-availability must contain HA objects",
    "Некорректная структура HA": "Invalid HA structure",

    "Общие TLS-параметры HA…": "HA TLS defaults\u2026",
    "Общие TLS-параметры HA": "HA TLS defaults",
    "Значения для текущей HA-группы. Партнёры наследуют их, если не задали собственное значение. Пути относятся к настраиваемому серверу Kea: его сертификату и закрытому ключу. CA — файл или каталог. Файлы нужно подготовить заранее.": "Defaults for the current HA relationship. Peers inherit them unless overridden. Paths refer to the Kea server being configured: its certificate and private key. CA is a file or directory. Files must already exist.",
    "Пустые поля удаляют общие значения. Настройки отдельных партнёров сохраняются.": "Empty fields remove defaults. Individual peer settings are preserved.",
    "TLS: {}. Не заполнено: {}": "TLS: {}. Missing: {}",

    "TLS для HA": "TLS for HA",
    "CA (trust-anchor):": "CA (trust-anchor):",
    "Сертификат (cert-file):": "Certificate (cert-file):",
    "Закрытый ключ (key-file):": "Private key (key-file):",
    "Наследовать из настроек HA": "Inherit from HA settings",
    "Пути на настраиваемом сервере Kea. Сертификат и ключ — этого сервера, не партнёра. Файлы должны быть созданы заранее; они не загружаются. CA может быть файлом или каталогом.": "Paths on the Kea server being configured. Certificate and key belong to this server, not its partner. Files must already exist; they are not uploaded. CA can be a file or directory.",
    "Общие значения: {}": "Inherited values: {}",
    "Для TLS заполните: {}": "Complete TLS settings: {}",

    "Состояние HA": "HA state",
    "Возраст, с": "Age, s",
    "Обновить состояние": "Refresh status",
    "● Неизвестно": "● Unknown",
    "● Доступен": "● Available",
    "● Нет связи": "● No contact",
    " (последнее)": " (last known)",
    "HA не настроена.": "HA is not configured.",
    "API-эндпоинт этой службы не задан.": "The API endpoint for this service is not configured.",
    "Для состояния HA подключитесь по API или настройте локальный UNIX control-socket.": "For HA status, connect via API or configure a local UNIX control socket.",
    "Получение состояния HA…": "Retrieving HA status…",
    "Состояние HA неизвестно: {}": "HA status unknown: {}",
    "Обновлено {}. Опрос каждые 5 с; связь с партнёром — по данным выбранного сервера.": "Updated {}. Polling every 5 s; partner connectivity is reported by the selected server.",
    "Некорректный ответ status-get.": "Invalid status-get response.",
    "Сервер не сообщил однозначное состояние этой HA-группы.": "The server did not report an unambiguous status for this HA relationship.",
    "Настройки HA отличаются от работающей конфигурации. Сохраните изменения или загрузите конфигурацию заново.": "HA settings differ from the running configuration. Save your changes or reload the configuration.",
    "Адрес {} уже зарезервирован в подсети или глобально.": "Address {} is already reserved in this subnet or globally.",
    "Активные": "Active",
    "В аренде нет MAC. Создание IPv4-резервирования по client-id пока не поддерживается.": "The lease has no MAC address. Creating IPv4 reservations by client-id is not supported yet.",
    "Все подсети": "All subnets",
    "Все состояния": "All states",
    "Выберите действующую активную аренду.": "Select an active, unexpired lease.",
    "Загрузка аренд…": "Loading leases…",
    "Записать файлы": "Write files",
    "Изменений в содержимом конфигурации нет.": "No changes to configuration content.",
    "Источник: API": "Source: API",
    "Источник: файл": "Source: file",
    "Истёкшие": "Expired",
    "Каталог: {}\nСравнение с файлами на диске. Будут записаны только файлы; службы нужно перезагрузить вручную. Комментарии и форматирование JSON не сохраняются.": "Directory: {}\nCompared with files on disk. Only files will be written; reload services manually. JSON comments and formatting are not preserved.",
    "Не найдена единственная подсеть с ID {}.": "Could not find a unique subnet with ID {}.",
    "Нет аренд для экспорта с текущими фильтрами.": "No leases match the current export filters.",
    "Освобождённые (reclaimed)": "Reclaimed",
    "Освобождённые (released)": "Released",
    "Отклонённые": "Declined",
    "Ошибка загрузки аренд: {}": "Could not load leases: {}",
    "Подсеть ID": "Subnet ID",
    "Подсеть ID:": "Subnet ID:",
    "Подсеть больше не существует в конфигурации.": "The subnet no longer exists in the configuration.",
    "Поиск (IP/CIDR, MAC, DUID, client-id, имя):": "Search (IP/CIDR, MAC, DUID, client-id, hostname):",
    "Показано: {} из {}. {}": "Showing {} of {}. {}",
    "Просмотр изменений": "Review changes",
    "Резервирование добавлено в проект (подсеть ID {}). Сохраните, чтобы применить.": "Reservation added to the project (subnet ID {}). Save to apply.",
    "Резервирование с таким идентификатором уже существует в подсети или глобально.": "A reservation with this identifier already exists in this subnet or globally.",
    "Сервер: {}\nСравнение с последней загруженной или успешно применённой конфигурацией.\nconfig-test → config-set → config-write. Изменения вступят в силу немедленно.\nПрименение IPv4 и IPv6 не является общей транзакцией.": "Server: {}\nCompared with the last loaded or successfully applied configuration.\nconfig-test → config-set → config-write. Changes take effect immediately.\nApplying IPv4 and IPv6 is not a single transaction.",
    "Создание резервирования поддерживает IPv6 IA_NA; IA_PD и IA_TA не поддерживаются.": "Reservation creation supports IPv6 IA_NA; IA_PD and IA_TA are not supported.",
    "Создать резервирование…": "Create reservation…",
    "Состояние:": "State:",
    "Тип аренды": "Lease type",
    "Экспорт": "Export",
    "Экспорт CSV…": "Export CSV…",
    "Экспорт аренд": "Export leases",
    "Экспортировано аренд: {}. Файл: {}": "Exported leases: {}. File: {}",
    "DUID (вместо MAC):": "DUID (instead of MAC):",
    "DUID должен содержать hex-октеты через двоеточие":
        "DUID must contain hexadecimal octets separated by colons",
    "ID подсети {} уже используется": "Subnet ID {} is already in use",
    "ID подсети должен быть от 1 до 4294967294": "Subnet ID must be between 1 and 4294967294",
    "IPv6-адреса / префиксы": "IPv6 addresses / prefixes",
    "IPv6-адреса через запятую (ip-addresses):": "IPv6 addresses, comma-separated (ip-addresses):",
    "Для IPv4 используйте MAC и одиночный ip-address": "For IPv4, use a MAC and a single ip-address",
    "Добавить общую сеть…": "Add shared network…",
    "Имя общей сети не задано": "Shared network name is required",
    "Имя общей сети:": "Shared network name:",
    "Не задан API-эндпоинт DHCPv6": "DHCPv6 API endpoint is not configured",
    "Общая сеть": "Shared network",
    "Общая сеть {} уже существует": "Shared network {} already exists",
    "Общая сеть не принадлежит этой службе": "Shared network does not belong to this service",
    "Общая сеть: {}": "Shared network: {}",
    "Переименовать общую сеть…": "Rename shared network…",
    "Сохранённые префиксы: {}": "Existing prefixes: {}",
    "Удалить общую сеть": "Delete shared network",
    "Удалить общую сеть {} со всеми подсетями?": "Delete shared network {} and all its subnets?",
    "Укажите только один идентификатор: MAC или DUID": "Specify only one identifier: MAC or DUID",
    "общая сеть {}": "shared network {}",
    "  ● активен": "  ● active",
    " (есть и lease6)": " (lease6 present too)",
    "(без класса)": "(no class)",
    "(не задано)": "(not set)",
    "DHCP IPv6 не сконфигурирован": "DHCP IPv6 is not configured",
    "DHCP-опции": "DHCP options",
    "DHCP-опции {} — {}": "DHCP options {} — {}",
    "DHCP-опция": "DHCP option",
    "DHCPv4 (обязательно)": "DHCPv4 (required)",
    "DHCPv4 и DHCPv6 должны слушать разные адрес/порт. "
    "Логин/пароль — при включённой аутентификации control-socket.":
        "DHCPv4 and DHCPv6 must listen on different address/port. "
        "Username/password — when control-socket authentication is enabled.",
    "DHCPv6 (необязательно)": "DHCPv6 (optional)",
    "DNS-серверы (dns-servers)": "DNS servers (dns-servers)",
    "DNS-серверы (domain-name-servers)": "DNS servers (domain-name-servers)",
    "HA также требует загруженной библиотеки libdhcp_lease_cmds.so "
    "для обмена арендами.":
        "HA also requires the libdhcp_lease_cmds.so library loaded "
        "for lease sharing.",
    "ID (необязательно):": "ID (optional):",
    "ID должен быть целым": "ID must be an integer",
    "ID подсети должен быть целым числом": "Subnet ID must be an integer",
    "IP-адрес": "IP address",
    "IP-адрес (ip-address):": "IP address (ip-address):",
    "IPv4 через запятую: 192.0.2.1, 192.0.2.2":
        "IPv4, comma-separated: 192.0.2.1, 192.0.2.2",
    "IPv4 через запятую: 192.0.2.10": "IPv4, comma-separated: 192.0.2.10",
    "IPv6 (kea-dhcp6) — не сконфигурировано":
        "IPv6 (kea-dhcp6) — not configured",
    "IPv6 через запятую: 2001:db8::1": "IPv6, comma-separated: 2001:db8::1",
    "IPv6 через запятую: 2001:db8::10": "IPv6, comma-separated: 2001:db8::10",
    "MAC-адрес": "MAC address",
    "MAC-адрес (hw-address):": "MAC address (hw-address):",
    "NTP-серверы (time-servers)": "NTP servers (time-servers)",
    "NTP/SNTP-серверы (sntp-servers)": "NTP/SNTP servers (sntp-servers)",
    "Rebind timer, сек (T2):": "Rebind timer, sec (T2):",
    "Renew timer, сек (T1):": "Renew timer, sec (T1):",
    "always-send (отправлять всегда)": "always-send",
    "kea-manager — редактор конфигурации Kea DHCP":
        "kea-manager — Kea DHCP configuration editor",
    "lease{4,6}-get-page не поддерживается: загрузите hook "
    "libdhcp_lease_cmds.":
        "lease{4,6}-get-page not supported: load the libdhcp_lease_cmds hook.",
    "Адрес": "Address",
    "Адрес {} вне подсети {}": "Address {} is outside subnet {}",
    "Аренд показано: {} (из файла)": "Leases shown: {} (from file)",
    "Аренд показано: {} (по API)": "Leases shown: {} (via API)",
    "Аренда {} не найдена на сервере (возможно, файл устарел). "
    "Обновите список.":
        "Lease {} not found on the server (the file may be stale). "
        "Refresh the list.",
    "Аренда удалена.": "Lease deleted.",
    "Аренды": "Leases",
    "Аренды адресов": "Address leases",
    "Введите имя опции Kea и значение вручную.":
        "Enter the Kea option name and value manually.",
    "Версия {}": "Version {}",
    "Включить HA (libdhcp_ha.so)": "Enable HA (libdhcp_ha.so)",
    "Время аренды, сек (valid-lifetime):":
        "Lease time, sec (valid-lifetime):",
    "Выберите аренду в таблице.": "Select a lease in the table.",
    "Выберите подсеть для удаления.": "Select a subnet to delete.",
    "Выберите узел в дереве слева, чтобы редактировать конфигурацию."
    "\n\nСервер → IPv4 / IPv6 → подсети и пулы.":
        "Select a node in the tree on the left to edit the configuration."
        "\n\nServer → IPv4 / IPv6 → subnets and pools.",
    "Высокая доступность (HA)": "High Availability (HA)",
    "Выход": "Exit",
    "Глобальные DHCP-опции": "Global DHCP options",
    "Готово": "Done",
    "Диапазон 'A - B' или подсеть 'A/prefix':":
        "Range 'A - B' or subnet 'A/prefix':",
    "Для файлового сервера измените каталог удалением и повторным "
    "добавлением.":
        "For a file server, change the directory by removing and re-adding it.",
    "Добавить подсеть": "Add subnet",
    "Добавить пул": "Add pool",
    "Добавить сервер": "Add server",
    "Добавить сервер (API)…": "Add server (API)…",
    "Добавить сервер (каталог)…": "Add server (directory)…",
    "Добавить…": "Add…",
    "Доменное имя (domain-name)": "Domain name (domain-name)",
    "Домены через запятую: a.example.org":
        "Domains, comma-separated: a.example.org",
    "Домены через запятую: a.example.org, b.example.org":
        "Domains, comma-separated: a.example.org, b.example.org",
    "Есть несохранённые изменения. Продолжить без сохранения?":
        "There are unsaved changes. Continue without saving?",
    "Задайте IP-адрес и/или имя хоста":
        "Provide an IP address and/or hostname",
    "Закрыть": "Close",
    "Записаны файлы в {}:\n{}\n\nПерезагрузите службы Kea вручную, "
    "чтобы применить изменения.":
        "Files written to {}:\n{}\n\nReload the Kea services manually "
        "to apply the changes.",
    "Значение": "Value",
    "Значение (data):": "Value (data):",
    "Значение опции не задано": "Option value is not set",
    "Изменение": "Editing",
    "Изменить…": "Edit…",
    "Имя": "Name",
    "Имя (name):": "Name (name):",
    "Имя класса": "Class name",
    "Имя класса (name):": "Class name (name):",
    "Имя не может быть пустым": "Name cannot be empty",
    "Имя опции:": "Option name:",
    "Имя сервера": "Server name",
    "Имя хоста": "Hostname",
    "Имя хоста (hostname):": "Hostname (hostname):",
    "Имя этого сервера (this-server-name):":
        "This server name (this-server-name):",
    "Интерфейсы (через запятую):": "Interfaces (comma-separated):",
    "Использовать HTTPS (TLS)": "Use HTTPS (TLS)",
    "Истекает": "Expires",
    "Каталог с conf-файлами Kea": "Directory with Kea conf files",
    "Класс клиентов": "Client class",
    "Класс клиентов (client-class):": "Client class (client-class):",
    "Классы клиентов": "Client classes",
    "Классы клиентов (client-classes)": "Client classes (client-classes)",
    "Команда удаления аренды не поддерживается сервером.\n"
    "Загрузите hook-библиотеку libdhcp_lease_cmds в Kea.":
        "The lease deletion command is not supported by the server.\n"
        "Load the libdhcp_lease_cmds hook library in Kea.",
    "Куда сохранить conf-файлы": "Where to save conf files",
    "Логин:": "Username:",
    "Маршрут {}: {}": "Route {}: {}",
    "Маршрут {}: шлюз — {}": "Route {}: gateway — {}",
    "Маршрут должен быть в формате 'подсеть - шлюз': {}":
        "Route must be in the format 'subnet - gateway': {}",
    "Название сервера (отображается в дереве):":
        "Server name (shown in the tree):",
    "Не задан путь к control-socket.\nОн берётся из секции control-socket "
    "конфигурации службы.":
        "Control-socket path is not set.\nIt is taken from the control-socket "
        "section of the service configuration.",
    "Не задан хост": "Host is not set",
    "Не задано значение опции": "Option value is not set",
    "Не задано имя peer": "Peer name is not set",
    "Не задано имя опции": "Option name is not set",
    "Не найдено": "Not found",
    "Не удалось подключиться:\n{}": "Failed to connect:\n{}",
    "Недоступно": "Unavailable",
    "Некорректное доменное имя: {}": "Invalid domain name: {}",
    "Некорректный порт: {!r}": "Invalid port: {!r}",
    "Некорректный порт: {}": "Invalid port: {}",
    "Несохранённые изменения": "Unsaved changes",
    "Нет серверов — «Файл → Добавить сервер…»":
        "No servers — “File → Add server…”",
    "Новая подсеть": "New subnet",
    "О программе": "About",
    "Обновить": "Refresh",
    "Общие настройки применены.": "General settings applied.",
    "Общие настройки службы DHCP {}": "General DHCP {} service settings",
    "Один или несколько IPv4 через запятую: 192.0.2.1":
        "One or more IPv4, comma-separated: 192.0.2.1",
    "Опции класса: {}": "Class options: {}",
    "Опции класса…": "Class options…",
    "Опций": "Options",
    "Опция": "Option",
    "Опция:": "Option:",
    "Основной шлюз (routers)": "Default gateway (routers)",
    "Осталось": "Remaining",
    "Отклонено сервером": "Rejected by server",
    "Отключить HA": "Disable HA",
    "Отмена": "Cancel",
    "Ошибка": "Error",
    "Ошибка подключения": "Connection error",
    "Ошибка сервера": "Server error",
    "Ошибка сервера: {}": "Server error: {}",
    "Ошибка соединения": "Connection error",
    "Ошибка соединения: {}": "Connection error: {}",
    "Ошибка сохранения": "Save error",
    "Ошибка чтения файла аренд: {}": "Error reading lease file: {}",
    "Пароль": "Password",
    "Пароль для {}@{}:": "Password for {}@{}:",
    "Пароль:": "Password:",
    "Партнёр HA": "HA peer",
    "Партнёры (peers):": "Peers:",
    "Перезапись": "Overwrite",
    "Подключаться к DHCPv6": "Connect to DHCPv6",
    "Подключение успешно: {}\n\nВерсия Kea: {}\nКоманд доступно: {}\n"
    "Управление арендами (lease_cmds): {}":
        "Connection successful: {}\n\nKea version: {}\nCommands available: {}\n"
        "Lease management (lease_cmds): {}",
    "Подключиться": "Connect",
    "Подключиться к серверу Kea по API": "Connect to Kea server via API",
    "Подсеть": "Subnet",
    "Подсеть (CIDR):": "Subnet (CIDR):",
    "Подсеть IPv{} (CIDR):": "IPv{} subnet (CIDR):",
    "Подсеть сохранена.": "Subnet saved.",
    "Подсеть: {}": "Subnet: {}",
    "Подсеть: {} (id {})": "Subnet: {} (id {})",
    "Подтверждение": "Confirmation",
    "Поисковый домен (domain-search)": "Search domain (domain-search)",
    "Показывать неактивные (отклонённые/освобождённые)":
        "Show inactive (declined/released)",
    "Порт:": "Port:",
    "Применено": "Applied",
    "Применить": "Apply",
    "Применить конфигурацию к работающему серверу Kea?\n\nБудет выполнено: "
    "config-test → config-set → config-write.\nИзменения вступят в силу "
    "немедленно, без перезапуска.":
        "Apply the configuration to the running Kea server?\n\nWill run: "
        "config-test → config-set → config-write.\nChanges take effect "
        "immediately, without a restart.",
    "Применить на сервер": "Apply to server",
    "Применить параметры HA": "Apply HA settings",
    "Пример: option[60].text == 'CiscoIPPhone'":
        "Example: option[60].text == 'CiscoIPPhone'",
    "Принудительно удалить аренду {} ({})?\n\nОперация затрагивает "
    "работающую службу Kea и требует загруженной hook-библиотеки "
    "lease_cmds.":
        "Forcibly delete lease {} ({})?\n\nThis affects the running Kea "
        "service and requires the lease_cmds hook library loaded.",
    "Проверить соединение": "Test connection",
    "Проверка соединения": "Connection test",
    "Проверять сертификат (для HTTPS)": "Verify certificate (for HTTPS)",
    "Пулы": "Pools",
    "Пулы адресов:": "Address pools:",
    "Путь к файлу аренд не задан.": "Lease file path is not set.",
    "Редактор конфигурации Kea DHCP\nПоддерживаемая версия Kea: {}":
        "Kea DHCP configuration editor\nSupported Kea version: {}",
    "Режим:": "Mode:",
    "Режим: API (control-channel)": "Mode: API (control-channel)",
    "Режим: локальные файлы": "Mode: local files",
    "Режим: не подключено": "Mode: not connected",
    "Резервирование": "Reservation",
    "Резервирования": "Reservations",
    "Резервирования адресов": "Address reservations",
    "Роль": "Role",
    "Роль (role):": "Role (role):",
    "Сайт проекта:": "Project website:",
    "Сервер {!r} уже есть. Перезаписать параметры?":
        "Server {!r} already exists. Overwrite its settings?",
    "Сервер вернул ошибку: {}": "Server returned an error: {}",
    "Сервер отверг конфигурацию:\n{}": "Server rejected the configuration:\n{}",
    "Сконфигурировать IPv6": "Configure IPv6",
    "Смена языка": "Language change",
    "Сначала подключитесь к серверу.": "Connect to a server first.",
    "Сначала сконфигурируйте IPv6.": "Configure IPv6 first.",
    "Состояние": "State",
    "Сохранение": "Saving",
    "Сохранено": "Saved",
    "Сохранить": "Save",
    "Сохранить в каталог…": "Save to directory…",
    "Список 'подсеть - шлюз' через запятую: 192.0.5.0/24 - 192.0.2.2":
        "List of 'subnet - gateway', comma-separated: 192.0.5.0/24 - 192.0.2.2",
    "Справка": "Help",
    "Статические маршруты (classless-static-route)":
        "Static routes (classless-static-route)",
    "Строка: example.org": "String: example.org",
    "Транспорт": "Transport",
    "Удаление": "Deletion",
    "Удаление сервера": "Remove server",
    "Удалить": "Delete",
    "Удалить аренду…": "Delete lease…",
    "Удалить класс {!r}?": "Delete class {!r}?",
    "Удалить конфигурацию HA (libdhcp_ha.so)?\nПрочие hook-библиотеки "
    "останутся без изменений.":
        "Remove the HA configuration (libdhcp_ha.so)?\nOther hook libraries "
        "will remain unchanged.",
    "Удалить подсеть": "Delete subnet",
    "Удалить подсеть {}?": "Delete subnet {}?",
    "Удалить сервер": "Remove server",
    "Удалить сервер {!r} из списка?": "Remove server {!r} from the list?",
    "Условие (test)": "Condition (test)",
    "Условие (test):": "Condition (test):",
    "Файл": "File",
    "Файл kea-dhcp6.conf не будет создан при сохранении.\nНажмите кнопку "
    "ниже, чтобы начать конфигурировать IPv6.":
        "The kea-dhcp6.conf file will not be created on save.\nClick the "
        "button below to start configuring IPv6.",
    "Файл аренд (CSV):": "Lease file (CSV):",
    "Файл аренд не найден: {}": "Lease file not found: {}",
    "Хост:": "Host:",
    "Язык": "Language",
    "Язык интерфейса изменится после перезапуска приложения.":
        "The interface language will change after restarting the application.",
    "выберите сервер в дереве или добавьте новый":
        "select a server in the tree or add a new one",
    "глобальные настройки службы": "service global settings",
    "да": "yes",
    "класс {}": "class {}",
    "не подключено": "not connected",
    "нет": "no",
    "новый проект": "new project",
    "подсеть {}": "subnet {}",
    "файлы: {}": "files: {}",
    "— произвольная опция —": "— custom option —",
    "● есть несохранённые изменения": "● unsaved changes",
}

TRANSLATIONS.update({'DHCP-опции резервирования': 'Reservation DHCP options',
 'DHCP-опции…': 'DHCP options…',
 'Relay и резервирования': 'Relay and reservations',
 'SFLQ: пул не может содержать более 16777216 адресов': 'SFLQ: a pool cannot contain more than 16777216 '
                                                        'addresses',
 'T1/T2: явные и унаследованные таймеры имеют приоритет над процентами.\nАдаптивная аренда: порог (0; 1), 1 — выключено; требуется FLQ и min-valid-lifetime < valid-lifetime.\nIPv6: адаптация относится к PD. FLQ не подходит для общей БД аренд нескольких серверов.\nГлобальные резервирования действуют при reservations-global=true в выбранной подсети.': 'T1/T2: '
                                                                                                                                                                                                                                                                                                                                                                'explicit '
                                                                                                                                                                                                                                                                                                                                                                'and '
                                                                                                                                                                                                                                                                                                                                                                'inherited '
                                                                                                                                                                                                                                                                                                                                                                'timers '
                                                                                                                                                                                                                                                                                                                                                                'take '
                                                                                                                                                                                                                                                                                                                                                                'precedence '
                                                                                                                                                                                                                                                                                                                                                                'over '
                                                                                                                                                                                                                                                                                                                                                                'percentages.\n'
                                                                                                                                                                                                                                                                                                                                                                'Adaptive '
                                                                                                                                                                                                                                                                                                                                                                'lease '
                                                                                                                                                                                                                                                                                                                                                                'time: '
                                                                                                                                                                                                                                                                                                                                                                'threshold '
                                                                                                                                                                                                                                                                                                                                                                '(0, '
                                                                                                                                                                                                                                                                                                                                                                '1), '
                                                                                                                                                                                                                                                                                                                                                                '1 '
                                                                                                                                                                                                                                                                                                                                                                'disables '
                                                                                                                                                                                                                                                                                                                                                                'it; '
                                                                                                                                                                                                                                                                                                                                                                'requires '
                                                                                                                                                                                                                                                                                                                                                                'FLQ '
                                                                                                                                                                                                                                                                                                                                                                'and '
                                                                                                                                                                                                                                                                                                                                                                'min-valid-lifetime '
                                                                                                                                                                                                                                                                                                                                                                '< '
                                                                                                                                                                                                                                                                                                                                                                'valid-lifetime.\n'
                                                                                                                                                                                                                                                                                                                                                                'IPv6: '
                                                                                                                                                                                                                                                                                                                                                                'applies '
                                                                                                                                                                                                                                                                                                                                                                'to '
                                                                                                                                                                                                                                                                                                                                                                'PD. '
                                                                                                                                                                                                                                                                                                                                                                'FLQ '
                                                                                                                                                                                                                                                                                                                                                                'is '
                                                                                                                                                                                                                                                                                                                                                                'unsuitable '
                                                                                                                                                                                                                                                                                                                                                                'for '
                                                                                                                                                                                                                                                                                                                                                                'a '
                                                                                                                                                                                                                                                                                                                                                                'lease '
                                                                                                                                                                                                                                                                                                                                                                'database '
                                                                                                                                                                                                                                                                                                                                                                'shared '
                                                                                                                                                                                                                                                                                                                                                                'by '
                                                                                                                                                                                                                                                                                                                                                                'multiple '
                                                                                                                                                                                                                                                                                                                                                                'servers.\n'
                                                                                                                                                                                                                                                                                                                                                                'Global '
                                                                                                                                                                                                                                                                                                                                                                'reservations '
                                                                                                                                                                                                                                                                                                                                                                'apply '
                                                                                                                                                                                                                                                                                                                                                                'when '
                                                                                                                                                                                                                                                                                                                                                                'reservations-global=true '
                                                                                                                                                                                                                                                                                                                                                                'in '
                                                                                                                                                                                                                                                                                                                                                                'the '
                                                                                                                                                                                                                                                                                                                                                                'selected '
                                                                                                                                                                                                                                                                                                                                                                'subnet.',
 'next-server должен быть IPv4-адресом': 'next-server must be an IPv4 address',
 'preferred-lifetime не может превышать valid-lifetime': 'preferred-lifetime must not exceed valid-lifetime',
 'renew-timer должен быть меньше rebind-timer': 'renew-timer must be less than rebind-timer',
 't1-percent должен быть меньше t2-percent': 't1-percent must be less than t2-percent',
 'Адаптивная аренда требует FLQ (IPv6: pd-allocator) в подсети {}': 'Adaptive lease time requires FLQ (IPv6: '
                                                                    'pd-allocator) in subnet {}',
 'Адреса резервирования не должны повторяться': 'Reservation addresses must be unique',
 'Аллокаторы': 'Allocators',
 'Аренда и таймеры': 'Lease lifetime and timers',
 'В аренде нет MAC или client-id': 'The lease has neither a MAC address nor a client-id',
 'Глобальные резервирования': 'Global reservations',
 'Глобальные резервирования: включите reservations-global в настройках службы или подсети': 'Global '
                                                                                            'reservations: '
                                                                                            'enable '
                                                                                            'reservations-global '
                                                                                            'in service or '
                                                                                            'subnet settings',
 'Для IPv4 используется одиночный ip-address': 'IPv4 uses a single ip-address',
 'Для сокращения аренды min-valid-lifetime должен быть меньше valid-lifetime': 'To shorten leases, '
                                                                               'min-valid-lifetime must be '
                                                                               'less than valid-lifetime',
 'Должно выполняться min ≤ значение ≤ max: {}': 'Required: min ≤ value ≤ max: {}',
 'Идентификатор клиента *': 'Client identifier *',
 '* Обязательно: заполните одно из этих полей.\nДля выбора другого поля очистите заполненное.': '* Required: fill in one of these fields.\nTo choose another field, clear the filled-in field.',
 "DUID и другие ID: hex 01:ab:cd или текст 'client'.": "DUID and other IDs: hex 01:ab:cd or text 'client'.",
 'Необязательные параметры': 'Optional parameters',
 'Для закрепления конкретного IP-адреса укажите его ниже.': 'To reserve a specific IP address, enter it below.',
 'Для закрепления IPv6-адресов или префиксов укажите их ниже.': 'To reserve IPv6 addresses or prefixes, specify them below.',
 'Идентификатор': 'Identifier',
 'Идентификатор: байты hex через двоеточие или строка в одинарных кавычках': 'Identifier: hexadecimal bytes '
                                                                             'or a string in single quotes',
 'Классы должны быть непустыми строками': 'Classes must be nonempty strings',
 'Настройки не принадлежат этой службе': 'These settings do not belong to this service',
 'Неверное семейство IP-адреса': 'Incorrect IP address family',
 'Некорректное значение параметра {}': 'Invalid value for {}',
 'Параметры наследуются подсетями этой общей сети.': 'Settings are inherited by subnets in this shared '
                                                     'network.',
 'Поле {}: максимум {} байт': 'Field {}: maximum {} bytes',
 'Поля PXE доступны только для DHCPv4': 'PXE fields are available only for DHCPv4',
 'Пустое поле: наследовать; на уровне службы — использовать значение Kea.': 'Empty field: inherit; at '
                                                                            'service level, use the Kea '
                                                                            'default.',
 'Расширенные настройки сети': 'Advanced network settings',
 'Расширенные настройки…': 'Advanced settings…',
 'Резервирование с таким идентификатором уже существует': 'A reservation with this identifier already exists',
 'Таймеры T1/T2 должны быть меньше valid-lifetime': 'T1/T2 timers must be less than valid-lifetime',
 'Укажите ровно один идентификатор резервирования': 'Specify exactly one reservation identifier',
 'Укажите семейство для глобального резервирования': 'Specify the family for a global reservation',
 'Этот идентификатор доступен только для DHCPv4': 'This identifier is available only for DHCPv4',
 'по умолчанию Kea': 'Kea default',
 'резервирование': 'reservation',
 'служба': 'service'})

TRANSLATIONS.update({
    'Недопустимый адрес резервирования: {}': 'Invalid reservation address: {}',
    'SFLQ: пул не может содержать более 16777216 префиксов': 'SFLQ: a pool cannot contain more than 16777216 prefixes',
    'SFLQ (shared-flq) в Kea 3.2.1 — экспериментальный; не поддерживается для production.': 'SFLQ (shared-flq) in Kea 3.2.1 is experimental and unsupported for production.',
})

TRANSLATIONS.update({'1 ≤ prefix-len ≤ delegated-len ≤ 128.\nИсключение — более узкий префикс внутри первого выдаваемого префикса.\nОставьте оба поля excluded-* пустыми, чтобы отключить исключение.': '1 '
                                                                                                                                                                                    '≤ '
                                                                                                                                                                                    'prefix-len '
                                                                                                                                                                                    '≤ '
                                                                                                                                                                                    'delegated-len '
                                                                                                                                                                                    '≤ '
                                                                                                                                                                                    '128.\n'
                                                                                                                                                                                    'The '
                                                                                                                                                                                    'exclusion '
                                                                                                                                                                                    'must '
                                                                                                                                                                                    'be '
                                                                                                                                                                                    'a '
                                                                                                                                                                                    'narrower '
                                                                                                                                                                                    'prefix '
                                                                                                                                                                                    'within '
                                                                                                                                                                                    'the '
                                                                                                                                                                                    'first '
                                                                                                                                                                                    'delegated '
                                                                                                                                                                                    'prefix.\n'
                                                                                                                                                                                    'Leave '
                                                                                                                                                                                    'both '
                                                                                                                                                                                    'excluded-* '
                                                                                                                                                                                    'fields '
                                                                                                                                                                                    'empty '
                                                                                                                                                                                    'to '
                                                                                                                                                                                    'disable '
                                                                                                                                                                                    'exclusion.',
 'IPv6-префикс уже зарезервирован в подсети или глобально': 'The IPv6 prefix is already reserved in this '
                                                            'subnet or globally',
 'PD-префиксы могут находиться вне клиентской подсети. Пересечения внутри одной подсети запрещены.': 'PD '
                                                                                                     'prefixes '
                                                                                                     'may be '
                                                                                                     'outside '
                                                                                                     'the '
                                                                                                     'client '
                                                                                                     'subnet. '
                                                                                                     'PD '
                                                                                                     'pools '
                                                                                                     'must '
                                                                                                     'not '
                                                                                                     'overlap '
                                                                                                     'within '
                                                                                                     'a '
                                                                                                     'subnet.',
 'PD-пул IPv6': 'IPv6 PD pool',
 'PD-пул больше не существует': 'The PD pool no longer exists',
 'PD-пул должен быть объектом': 'A PD pool must be an object',
 'PD-пулы {} и {} пересекаются': 'PD pools {} and {} overlap',
 'delegated-len должен быть не меньше prefix-len': 'delegated-len must be greater than or equal to '
                                                   'prefix-len',
 'pd-pools должен быть массивом': 'pd-pools must be an array',
 'prefix должен содержать IPv6-адрес без /длины': 'prefix must contain an IPv6 address without /length',
 'prefixes и excluded-prefixes должны быть массивами': 'prefixes and excluded-prefixes must be arrays',
 '{}: длина должна быть целым числом от {} до 128': '{}: length must be an integer from {} to 128',
 '{}: требуется целое число': '{}: an integer is required',
 'В аренде IA_PD отсутствует длина префикса': 'The IA_PD lease has no prefix length',
 'Выберите подсеть DHCPv6 для PD-пула': 'Select a DHCPv6 subnet for the PD pool',
 'Выдаваемая длина': 'Delegated length',
 'Делегирование префиксов доступно только для DHCPv6': 'Prefix delegation is available only for DHCPv6',
 'Задайте excluded-prefix и excluded-prefix-len вместе': 'Set excluded-prefix and excluded-prefix-len '
                                                         'together',
 'Исключаемый префикс {} должен быть строго внутри {}': 'Excluded prefix {} must be strictly within {}',
 'Исключение': 'Exclusion',
 'Исключение CIDR (необязательно):': 'Excluded CIDR (optional):',
 'Исключение должно быть строкой IPv6 CIDR или пустой строкой': 'An exclusion must be an IPv6 CIDR string or '
                                                                'an empty string',
 'Каждая строка: резервируемый префикс и его необязательное исключение.\nПрефикс не обязан входить в клиентскую подсеть или динамический PD-пул.': 'Each '
                                                                                                                                                   'row '
                                                                                                                                                   'contains '
                                                                                                                                                   'a '
                                                                                                                                                   'reserved '
                                                                                                                                                   'prefix '
                                                                                                                                                   'and '
                                                                                                                                                   'its '
                                                                                                                                                   'optional '
                                                                                                                                                   'exclusion.\n'
                                                                                                                                                   'The '
                                                                                                                                                   'prefix '
                                                                                                                                                   'need '
                                                                                                                                                   'not '
                                                                                                                                                   'belong '
                                                                                                                                                   'to '
                                                                                                                                                   'the '
                                                                                                                                                   'client '
                                                                                                                                                   'subnet '
                                                                                                                                                   'or '
                                                                                                                                                   'a '
                                                                                                                                                   'dynamic '
                                                                                                                                                   'PD '
                                                                                                                                                   'pool.',
 'Каждому префиксу должна соответствовать строка исключения (можно пустая)': 'Each prefix must have a '
                                                                             'corresponding exclusion string '
                                                                             '(which may be empty)',
 'Некорректный IPv6-префикс CIDR (адрес должен быть началом сети): {}': 'Invalid IPv6 CIDR prefix (the '
                                                                        'address must be the network '
                                                                        'address): {}',
 'Префикс': 'Prefix',
 'Префикс CIDR:': 'Prefix CIDR:',
 'Префикс пула': 'Pool prefix',
 'Префикс пула (IPv6-адрес):': 'Pool prefix (IPv6 address):',
 'Префиксов: {}': 'Prefixes: {}',
 'Префиксы IPv6 и исключения': 'IPv6 prefixes and exclusions',
 'Префиксы IPv6…': 'IPv6 prefixes…',
 'Префиксы резервирования не должны повторяться': 'Reserved prefixes must not be duplicated',
 'Пулы делегирования IPv6-префиксов (PD)': 'IPv6 prefix delegation pools (PD)',
 'Пулы префиксов (PD)': 'Prefix pools (PD)',
 'Резервирование IPv6-префикса': 'IPv6 prefix reservation',
 'Создание резервирования поддерживает IPv6 IA_NA и IA_PD; IA_TA не поддерживается.': 'Reservation creation '
                                                                                      'supports IPv6 IA_NA '
                                                                                      'and IA_PD; IA_TA is '
                                                                                      'not supported.',
 'Удалить выбранный PD-пул из конфигурации?': 'Delete the selected PD pool from the configuration?',
 'Число префиксов': 'Prefix count',
 'Этот IPv6-префикс уже зарезервирован в выбранном разделе': 'This IPv6 prefix is already reserved in the '
                                                             'selected scope'})

TRANSLATIONS.update({
    'DHCP{} — {}: проверьте T1={}, T2={}, valid-lifetime={}. Kea может скорректировать таймеры или не передать их клиенту.':
        'DHCP{} — {}: check T1={}, T2={}, valid-lifetime={}. Kea may adjust the timers or omit them from the client response.',
    'PD-пул {}: {}': 'PD pool {}: {}',
    'ip-addresses и prefixes должны быть массивами': 'ip-addresses and prefixes must be arrays',
    'reservations должен быть массивом объектов': 'reservations must be an array of objects',
    'Адрес или префикс уже зарезервирован в выбранном разделе': 'The address or prefix is already reserved in the selected scope',
    'Для min/max требуется значение {}': 'Specifying both min and max requires a value for {}',
    'Идентификатор резервирования должен быть строкой': 'The reservation identifier must be a string',
    'Исправьте или удалите некорректные строки. Сохранение заблокировано.': 'Edit or delete the invalid rows. Saving is blocked.',
    'Классы клиентов (через запятую):': 'Client classes (comma-separated):',
    'Некорректный PD-пул': 'Invalid PD pool',
    'Нельзя задавать client-class и client-classes одновременно': 'client-class and client-classes cannot be specified together',
    'Нельзя задавать interface и interface-id одновременно': 'interface and interface-id cannot be specified together',
    'Подсети общей сети {} должны использовать одинаковый interface': 'Subnets in shared network {} must use the same interface',
    'Предупреждение': 'Warning',
    'Резервирование не принадлежит этой службе': 'The reservation does not belong to this service',
    'Сбросить некорректный список…': 'Reset invalid list…',
    'Удалить некорректное значение pd-pools? Затем можно добавить пулы заново.': 'Remove the invalid pd-pools value? Pools can then be added again.',
})

PO_HEADER = '''msgid ""
msgstr ""
"Project-Id-Version: kea-manager 1.0\\n"
"Content-Type: text/plain; charset=UTF-8\\n"
"Content-Transfer-Encoding: 8bit\\n"
"Language: en\\n"

'''


def _po_escape(s):
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def collect_msgids(root):
    ids = set()
    for f in glob.glob(os.path.join(root, "**", "*.py"), recursive=True):
        tree = ast.parse(open(f, encoding="utf-8").read())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                    and node.func.id == "_" and node.args:
                a = node.args[0]
                if isinstance(a, ast.Constant) and isinstance(a.value, str):
                    ids.add(a.value)
    return sorted(ids)


def main():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    pkg = os.path.join(here, "kea_manager")
    ids = collect_msgids(pkg)
    out_dir = os.path.join(pkg, "locale", "en", "LC_MESSAGES")
    os.makedirs(out_dir, exist_ok=True)
    po_path = os.path.join(out_dir, "kea-manager.po")

    missing = []
    with open(po_path, "w", encoding="utf-8") as fh:
        fh.write(PO_HEADER)
        for mid in ids:
            tr = TRANSLATIONS.get(mid, "")
            if not tr:
                missing.append(mid)
            fh.write(f'msgid "{_po_escape(mid)}"\n')
            fh.write(f'msgstr "{_po_escape(tr)}"\n\n')

    print(f"Записан {po_path}: {len(ids)} строк, без перевода: {len(missing)}")
    for m in missing:
        print("  НЕТ ПЕРЕВОДА:", repr(m))


if __name__ == "__main__":
    main()
