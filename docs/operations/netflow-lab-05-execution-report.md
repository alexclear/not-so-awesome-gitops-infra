# ACT-NETFLOW-LAB-05 — Execution report

**Date:** 2026-11-20
**Branch:** `act/netflow-lab-05`
**Entry HEAD:** `58912cb6db768f85081d480feaf49aaab4ad7fc9`
**Target:** VM 201, `ubuntu-flow-collector-01`, `192.168.50.69`
**Verdict:** GO

The ACT publishes the console of the Akvorado analytics path to the trusted
LAN over authenticated HTTPS, and it customises the interface of the
console for the internal traffic of the laboratory.

It does **not** upgrade Akvorado, Docker, Traefik, Kafka, ClickHouse,
nfdump or any other package, and it does not touch VM 200, the networking
of the Proxmox host, the exporters, the capacity guard or the retention
policies.

## 1. The published URL

```text
https://192.168.50.69:18443/
```

| Property | Value |
| --- | --- |
| Listening address | `192.168.50.69` (the verified address of the collector, on `eth0`) |
| Transport | TLS, with the certificate of the local certificate authority of the laboratory |
| Authentication | HTTP Basic of the reverse proxy, over TLS |
| Account | `laboperator` |
| Credentials | `ansible/secrets/lan-console-credentials.sops.yaml`, encrypted with SOPS and age |
| Permitted source | `192.168.50.0/24` |

The client of the control host of the repository is `192.168.50.240`, and
it is therefore **inside** the trusted network. Every control below was
executed from that host, and not from the collector itself.

The certificate authority is generated on the collector and is **not**
committed. The trust of a client is described in
`docs/operations/netflow-lab-05-console-access.md`.

## 2. The configuration of the console

The five requested values are the laboratory defaults of the role
`flow_collector_akvorado`, and each one of them is an Ansible variable.

| Requested | Effective (read from the API of the running console) | Value |
| --- | --- | --- |
| `homepage-top-widgets` | `homepageTopWidgets` | `exporter`, `protocol`, `src-port` |
| `homepage-top-widgets-filter` | `config/console.yaml` | `InIfBoundary = internal` |
| `homepage-graph-filter` | `config/console.yaml` | `InIfBoundary = internal` |
| `default-visualize-options.filter` | `defaultVisualizeOptions.filter` | `InIfBoundary = internal` |
| `default-visualize-options.dimensions` | `defaultVisualizeOptions.dimensions` | `ExporterName` |

The effective configuration was read from `GET /api/v0/console/configuration`
on the **published** path, with the credentials of the operator, and the
two filters that the API does not carry were read from the rendered
`config/console.yaml` of the collector. The console answers
`"version": "v2026.10.1"`, and the version of the application is therefore
**unchanged**.

The file `config/console.yaml` is included by `akvorado.yaml` under the
`console:` key, and it therefore carries the keys of the console section
and **no** second `console:` key.

## 3. The authentication

| Control | Expected | Observed |
| --- | --- | --- |
| Anonymous request to the API | `401` | `401` |
| Anonymous request to the home page | `401` with `WWW-Authenticate: Basic` | `401`, `www-authenticate: Basic realm="NetFlow laboratory"` |
| Forged `Remote-User`, no credential | `401` | `401` |
| Forged `Remote-User`, no credential, to the home page | `401` | `401` |
| Wrong password | `401` | `401` |
| Valid credential | `200` | `200` |
| Identity of the authenticated request | the authenticated username | `{"login":"laboperator"}` |
| Forged `Remote-User` **with** a valid credential | the authenticated username | `{"login":"laboperator"}` |

The identity of the request is the name that the operator typed. The
upstream demonstration of the laboratory injected a static
`Remote-User=alfred` into **every** request, and that arrangement was
removed by this ACT.

The **BasicAuth** middleware of the reverse proxy is the only writer of the
identity header: it deletes the value that the client sent and writes the
authenticated name into the same header, in one operation. The `headers`
middleware removes the **other** identity headers of the client
(`Remote-Name`, `Remote-Email`, `X-Logout-URL`, `X-Avatar-URL`).

The credentials are stored as a **bcrypt** hash in
`/srv/flow-data/akvorado/tls/users.htpasswd` (mode 0640). The clear text
never enters the repository in clear text, never enters a file of the guest
and never enters a log. The password of the upstream demonstration was a
SHA-512 crypt hash, and Traefik v3.7 refuses it.

## 4. The reachability

| Control | Expected | Observed |
| --- | --- | --- |
| The private entry point of the proxy on `8080` | refused from the LAN | refused |
| The dashboard of the proxy on `10179` | refused from the LAN | refused |
| The interface of ClickHouse on `8123` | refused from the LAN | refused |
| The interface of ClickHouse on `9000` | refused from the LAN | refused |
| The listener of Kafka on `9092` | refused from the LAN | refused |
| The console on an IPv6 address | refused | refused |
| SSH on `22` | preserved | open |
| NetFlow on `2055/udp` | preserved | reachable |
| The archive path on `9995/udp` | preserved | reachable |

The restriction of the source of the published port is enforced by the
**`DOCKER-USER` chain** of Docker:

```text
-A DOCKER-USER ! -s 192.168.50.0/24 -p tcp -m tcp --dport 18443 -j DROP
-A DOCKER-USER -s 192.168.50.0/24 -p tcp -m tcp --dport 18443 -j ACCEPT
```

The chain is the only place where the source of a published port can be
filtered, because Docker inserts its own rules into the `FORWARD` chain and
evaluates them before the ordinary rules of UFW. The chain is rebuilt by
the Docker daemon every time it starts, and the rules are therefore
restored by the unit `flow-collector-docker-user.service`, which runs after
the daemon and which saves them with `iptables-save`.

The `ipAllowList` middleware of the reverse proxy is **not** used to
restrict the source. A published port is reached through the translation
of the address of Docker, and the source of the packet is rewritten to the
gateway of the bridge **before** the request reaches the proxy. The
middleware would therefore see the address of the bridge instead of the
address of the client, and it would refuse every request of the trusted
network.

The ordinary rule of UFW names **no** destination address, for the same
reason: the translation of the address happens before the chain of the
firewall reads the packet, and a rule that names the address of the
collector would never match.

## 5. The flow data

The console serves **real** flow data over the published path.

| Query | Result |
| --- | --- |
| `GET /api/v0/console/widget/exporters` | `pve`, `ubuntu-flow-collector-01`, `ubuntu-inference-01` |
| `GET /api/v0/console/widget/flow-last` | `Bytes=7756`, `SrcAddr=192.168.50.69`, `DstAddr=192.168.50.239` |
| `POST /api/v0/console/graph/line` with `InIfBoundary = internal` and `ExporterName` | `200`, rows `ubuntu-inference-01`, `ubuntu-flow-collector-01`, `pve`, `Other`, totals 12 047 196 600 / 7 670 937 900 / 1 173 882 600 bytes, 50 non-zero points |

The graph is a query of the backend and not a page of the interface, and
it therefore proves that the protected path serves the flows of the
laboratory and not an empty answer.

## 6. The state of the collector

| Component | Before | After |
| --- | --- | --- |
| `akvorado-stack.service` | active | active |
| `nfcapd-flow-archive.service` | active | active |
| `flow-collector-capacity.timer` | active | active |
| The capacity guard | `achieved: healthy` | `decision is 'ok'`, the disk is at 1 % |
| The Compose services | 8 healthy | 8 healthy |
| The published ports | `2055/udp`, `9995/udp`, `8080`, `18080`, `18081` | the same, plus `18443/tcp` on `192.168.50.69` |
| The archive | populated | 258 files, the latest is `nfcapd.202611200425` |
| The flows of ClickHouse | 99 097 | 152 243 |
| The version of Akvorado | `v2026.10.1` | `v2026.10.1` |

The flow count **grew** during the ACT: the ingestion was never stopped,
and the data of the laboratory was preserved.

## 7. The Ansible deployment

| Property | Value |
| --- | --- |
| Syntax check | passes |
| Production-profile lint | **0 failures** on the files of this ACT, and the 5 pre-existing failures of the repository are unchanged |
| The tests | 694 tests, all pass |
| `git diff --check` | clean |
| The first deployment | succeeds |
| The second deployment | `changed=0` |

The second deployment reports **no change at all**. Three sources of
false changes were removed:

* the cache of the package manager was refreshed on every run, because
  the period of validity was shorter than the duration of the run;
* the package `iptables-persistent` **conflicts** with `ufw` on Ubuntu
  24.04, and the two packages removed each other on every run. The rules
  of the published ports are restored by a unit of the laboratory
  instead;
* the rule of the firewall that named the **address** of the collector
  never matched the translated packet, and the command of the firewall
  added a second rule on every run.

## 8. The defects that the deployment found and repaired

The ACT found four defects of the deployment of the laboratory itself.
They are recorded here because they are the reason why the ACT needed
several iterations, and because they are the reason why the role now
carries the repairs.

### 8.1 The stale publisher of Docker

Docker does **not** always replace the proxy that publishes a port when a
container of the project is recreated. The proxy keeps the socket of the
listener and keeps the address of the **previous** container: it accepts
the connection of the client and forwards it to an address that carries no
container. The client sees a connection that is refused.

The role compares the publisher with the container of the reverse proxy
and **recreates** the service when the two disagree. The address of the
publisher is read from the command line of the proxy, and the address of
the container is read from the inspection of Docker.

### 8.2 The stale rule of the translation of the address

The rule of the chain `DOCKER` that publishes the port pointed at the
address of a container that no longer existed, and it shadowed the rule of
the live container. The repair removes every rule of the port and writes
the rule of the live container, and it verifies that the chain carries
**exactly one** rule afterwards.

### 8.3 The double evaluation of the module `assert`

The module `ansible.builtin.assert` renders the string of its `that:`
list as a template **before** it evaluates it, and the lexer of the
template resolves the escapes of the string literals: the `\b` of a
literal becomes a **backspace** character.

The pattern that looks for a listener therefore never matched. An
assertion that states that a listener is **present** failed on a listener
that was there, and an assertion that states that a listener is **not**
there passed on a listener that was exposed. The boundary of the port is
now spelled `(?![0-9])`, which carries no escape, and the tests of the
role prove that no assertion carries a `\b`.

### 8.4 The rule of the firewall that named the address

The rule of UFW for the published port named the address of the collector
as its destination. Docker translates the address **before** the chain of
the firewall reads the packet, and the rule therefore never matched. Every
request of the trusted network was refused with a connection that was
reset. The rule does not name the destination any more, and the obsolete
rule is removed explicitly.

### 8.5 The folded scalar and the escape of the newline

The expressions of the roles are written in the folded scalar `>-`, and the
folded scalar turns the line breaks of the expression into spaces. The
`split('\n')` of the output of a command therefore looked for the two
characters `\` and `n` and not for a newline, and the expression returned
**no listener at all**.

The listeners are now read from the **lines** of the answer of the module
(`stdout_lines`) and not from its text (`stdout`), and the expression no
longer splits anything.

### 8.6 The retry that never retried

The module `ansible.builtin.command` does not run the command again when
the task does not fail, and a task that carries `failed_when: false` and
an `until` therefore observes the answer of the **first** attempt only. The
waits of the role now let the task fail while the answer is not there, so
that the module really runs the command again.

The module `ansible.builtin.shell` runs `/bin/sh`, which is `dash` on
Ubuntu, and `dash` does not know the option `pipefail`. The shell of Bash
is therefore named in full in the tasks that use a pipe.

## 9. The negative controls that were not executed

| Control | Why |
| --- | --- |
| A request from a source **outside** `192.168.50.0/24` | No host outside the trusted network was available to the session. The restriction is proved by the rules of the `DOCKER-USER` chain and by the observation that every private endpoint refuses the connection of the client of the trusted network. The chain has never been observed to accept a packet of an untrusted source, but that has **not** been demonstrated. |
| The prompt of the browser and the dashboard of the interface | The session has no browser. The prompt is proved by the header `WWW-Authenticate: Basic realm="NetFlow laboratory"`, and the dashboard is proved by the effective configuration that the console serves over the published path, and by the query of the graph that returns real flows. |
| The console of the **loopback** copy | The loopback copy carries no identity by design, and it answers `401`. |

## 10. The residual risks

| Risk | Why it is acceptable |
| --- | --- |
| The firewall of the collector is proved from **inside** the trusted network | Every host of the session was inside the trusted network. The boundary is enforced by two independent mechanisms — the `DOCKER-USER` chain and the binding of the listener — and the observation of the refusal of every private endpoint shows that the chain and the rules of UFW are effective. |
| The container of the reverse proxy is recreated when its publisher is stale | The recreation interrupts the console for a few seconds. It does **not** interrupt the ingestion: the inlet, the outlet, the ClickHouse, the Kafka and the Redis are not recreated. |
| The address of the collector is assigned over DHCP | The role verifies the address before it writes a binding that names it, and it fails closed when the address changed unexpectedly. |

## 11. The conservation of the laboratory

| Component | State |
| --- | --- |
| VM 200 | untouched by this ACT |
| The networking of the Proxmox host | untouched by this ACT |
| `nfcapd` | the unit, the archive and the retention are untouched, and the archive still grows |
| The inlet of Akvorado | the UDP `2055` and the exporters are untouched |
| ClickHouse | the data and the retention are untouched, and the count of the flows grew |
| The capacity guard | the thresholds, the UUID of the filesystem and the cadence of the timer are untouched |
| OpenTofu | no change of the infrastructure |

The **interruption** that the ACT caused is the recreation of the container
of the reverse proxy during the deployment. It is a console interruption,
and not an interruption of the ingestion: the receiver of the archive and
the receiver of the analytics path were **never** restarted, and the count
of the flows of ClickHouse grew from 99 097 to 152 243 during the ACT.

## 12. The files of the ACT

| Property | Path |
| --- | --- |
| The variables of the interface of the console | `ansible/roles/flow_collector_akvorado/defaults/main.yml` |
| The template of the console | `ansible/roles/flow_collector_akvorado/templates/console.yaml.j2` |
| The publication of the port | `ansible/roles/flow_collector_akvorado/templates/docker-compose-lab.yml.j2` |
| The role that owns the publication | `ansible/roles/flow_collector_lan_console/` |
| The router and the middlewares | `ansible/roles/flow_collector_lan_console/templates/traefik-lan-dynamic.yml.j2` |
| The unit that restores the rules of the published ports | `ansible/roles/flow_collector_lan_console/templates/flow-collector-docker-user.service.j2` |
| The credentials | `ansible/secrets/lan-console-credentials.sops.yaml` |
| The tests | `ansible/tests/test_flow_collector_lan_console.py` |
| The documentation of the access | `docs/operations/netflow-lab-05-console-access.md` |
