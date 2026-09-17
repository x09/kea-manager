# kea-manager

Configuration editor for **kea-dhcp4** and **kea-dhcp6** services (Kea DHCP) styled
after the Microsoft DHCP management console. On the left — the tree “Server → IPv4 / IPv6 → subnets”,
on the right — the editing panel for the selected node.

Target Kea version: **3.2.0**.

The `kea-dhcp-ddns` service (d2) is not configured or supported in this version.

<img width="1273" height="769" alt="kea-manager" src="https://github.com/user-attachments/assets/c01934d5-615d-4d7d-bab7-bff1cbbbcd5b" />
<img width="1266" height="771" alt="kea-manager HA" src="https://github.com/user-attachments/assets/7d1bd8d1-d54a-4a02-933e-6d6ff462792e" />

<img width="1266" height="771" alt="kea-manager DHCP options" src="https://github.com/user-attachments/assets/8ab65e09-06d7-41ed-a2d5-4ec57f833d26" />
<img width="1919" height="1047" alt="kea-manager monitoring" src="https://github.com/user-attachments/assets/ed1d8f36-42e9-4220-8592-80e8d17e379a" />
## Features

MS DHCP-style tree with icons: `Server → IPv4 / IPv6 → subnets`, and under
each subnet — `Pools`, `Reservations`, `DHCP options` nodes; under the service —
`Global DHCP options`. If DHCPv6 is not configured, its node is marked with a
“not configured” icon, and the `kea-dhcp6.conf` file is not created.

Core:
- Creating and deleting subnets (`subnet4` / `subnet6`), setting CIDR and `id`.
- Managing address pools inside a subnet (range `A - B` or `A/prefix`)
  with subnet membership validation.
- Common service settings: lease time (`valid-lifetime`), `renew-timer` / `rebind-timer`
  timers, interface list.
- Loading and saving `kea-dhcp4.conf` / `kea-dhcp6.conf`.

Reservations (`reservations`):
- Assigning static addresses to devices: `hw-address` (MAC),
  `ip-address`, `hostname`. MAC and subnet address membership validation.

DHCP options (`option-data`):

- Options at service level (global) and subnet level.
- Catalog of known options with format validation: `routers`,
  `domain-name-servers`, `domain-name`, `domain-search`,
  `classless-static-route`, `time-servers` (for IPv6 — `dns-servers`,
  `domain-search`, `sntp-servers`), plus arbitrary option input.

Lease management:
- “Leases” node under each service. Reads the memfile lease file
  (`kea-leases4.csv` / `kea-leases6.csv`) with deduplication using “last record wins”,
  merging LFC files (`.2`) and excluding deleted leases (`valid_lifetime = 0`). The path is taken from
  `lease-database.name` and can be overridden manually.
- Table: address, MAC/DUID, hostname, expiration time, remaining time,
  state. Optional display of inactive (declined/released) leases.
- Forced lease deletion through a Unix control socket using the `lease4-del` / `lease6-del` command,
  with mandatory confirmation. The socket path is taken from `control-socket` / `control-sockets`.
  Important: deletion requires the `libdhcp_lease_cmds` hook library to be
  loaded into Kea. If it is not loaded, the server returns the error
  “command not supported”.

High availability (HA):
- “High Availability (HA)” node under each service. Enabling it creates a
  `libdhcp_ha.so` entry in `hooks-libraries` (other hook libraries are not
  modified). Three modes: `load-balancing`, `hot-standby`,
  `passive-backup`.
- Setting `this-server-name` and partner tables (`peers`): name, URL,
  role, `auto-failover`. Validation of allowed roles for the selected mode
  and URL correctness.

  Important: HA lease synchronization also requires the
  `libdhcp_lease_cmds` library.

Policies (`client-classes`):
- “Client Classes” node under each service. Creating classes with a name and
  `test` expression (e.g. `option[60].text == 'CiscoIPPhone'`),
  editing `option-data` inside the class.
- Assigning a class to a pool through the `client-class` field in the pool dialog.

Hook libraries:
- “Hook Libraries” node under each service. List = built-in Kea 3.2.0 hook catalog + user-defined names
  (stored in ini). The “Load” checkbox adds/removes an entry in `hooks-libraries`; hook
  parameters are edited as JSON (the “Parameters…” button).
- The library directory is configurable (by default `/usr/lib64/kea/hooks`,
  varies between systems) and is saved in ini; custom `.so` names can be added
  and removed.
- `libddns_gss_tsig.so` is inactive (it is a D2 service hook, not a DHCP server hook).
  HA (`libdhcp_ha.so`) is shown as loaded, but is configured on a separate
  “High Availability (HA)” tab.
- The presence of `.so` files on the system is not checked (this is impossible through the API)
  — the libraries must be installed on the server.
Monitoring:
- “Monitoring” node under each service (IPv4/IPv6). Displays Kea metrics in real time via the
  `statistic-get-all` command.
- Dashboard (top): cards with key metrics (packets received +
  rate/sec, addresses assigned/total, NAK errors, top subnet by load) and a
  mini-chart of packets/sec dynamics (matplotlib, last 30 points).
- Detailed table (bottom): all metrics grouped (packets, addresses,
  subnets) with a name filter.
- Auto-refresh interval: 5 sec / 10 sec / 30 sec / 1 min / manual
  (default: 10 sec). Polling works **only** while the monitoring panel
  is active — when switching the tree node, it stops automatically.
- Available only in API mode (file mode displays an explanatory placeholder).
Multi-server mode:

The top level of the tree is a list of servers, saved in
`~/.config/kea-manager/kea-manager.ini` and loaded at startup.
Each server is either an API connection or a local directory.
- “File → Add Server (API)…” or “Add Server (Directory)…” —
  adds an entry to the list (server name is requested).
- Double-clicking a server node — connects to it: the active server
  expands into the IPv4/IPv6 service tree. For API, a password is requested
  (it is not stored in the file).
- Right-clicking a server — “Connect”, “Edit…”, “Remove Server”.
- Only one server is active at a time; when switching, if there are
  unsaved changes, a warning is displayed.

Two server types (backends):
- **Local directory (files)** — reads/writes `kea-dhcp4.conf` /
  `kea-dhcp6.conf` on disk. Works even when the service is stopped,
  preserves unknown keys round-trip.
- **API** — manages a live Kea server through the control channel (HTTP/HTTPS)
  with basic authentication. In Kea 3.2.0, DHCP servers accept commands
  directly; a separate `kea-ctrl-agent` is not required.

In API mode:
- Configuration is loaded using the `config-get` command; each service
  (DHCPv4/DHCPv6) has a separate HTTP endpoint (different address/port).
- “Save” performs `config-test` → `config-set` → `config-write`:
  validation, application to memory without restart, and writing to the server's disk.
- Leases are read using `lease4-get-page` / `lease6-get-page` commands
  (page by page), deletion — `lease4-del` / `lease6-del`.
  API mode limitations: `config-get` does not return comments;
  a running server and a configured HTTP control socket are required; HTTPS is recommended
  for remote access.
### Round-trip loading

The editor preserves **all** keys from the source file, including those it cannot yet edit
(`control-socket`, `lease-database`, `hooks-libraries`,
etc.). When rewriting, these sections remain untouched.

The parser understands Kea comments (`//`, `#`, `/* */`) and trailing commas.
Limitation: the comment text itself is not preserved when rewriting to JSON.
### Applying changes

The editor **only writes** configuration files. Reload services manually, for example:

```
systemctl reload kea-dhcp4     # or restart
systemctl reload kea-dhcp6
```
## Interface language (i18n)

Russian and English are supported; switching is done through the “Language” menu. The selected
language is saved in `~/.config/kea-manager/kea-manager.ini` and applied on the
next launch (language changes require a restart, the standard gettext approach).

The technology is gettext, domain `kea-manager`. Source strings (`msgid`) are in Russian; for English,
the compiled catalog `locale/en/LC_MESSAGES/kea-manager.mo` is used. Translation files are searched
in several directories in priority order:
```
<package>/locale                     (in the distribution)
/usr/share/kea-manager/locale        (system)
/usr/share/locale                     (system-wide)
```

Rebuilding the translation without gettext-utils (pure Python):

```
python3 tools/make_en_po.py      # update en .po from strings in the code
python3 tools/pocompile.py --all # compile all .po -> .mo
```
## Window state persistence

The size and position of the main window are saved on exit (the `[ui]
geometry` section in `~/.config/kea-manager/kea-manager.ini`) and restored on
the next launch. On first launch, the default size is `960x600`. Note: some
window managers do not preserve maximized state — the last normal size is restored.
## Dependencies

Python 3 standard library, `tkinter`, and **`matplotlib`** (for monitoring charts;
optional — if unavailable, monitoring works without charts).

On AltLinux:

```
apt-get install python3-module-tkinter python3-module-matplotlib
```

## Running

The easiest way is through the launcher (can be started from any directory):

```
./kea-manager.py                 # empty project
./kea-manager.py /etc/kea        # load conf files from the directory
```

Servers are added through the “File → Add Server…” menu and saved in
the list; double-clicking a server in the tree connects to it. The directory
passed on the command line is registered as a file server and connected
automatically.

Or as a module:

```
python3 -m kea_manager /etc/kea
```
## Tests

```
python3 -m unittest discover -s tests -v
```

Tests do not require tkinter and verify the JSONC parser, validators, and round-trip
configuration model.
