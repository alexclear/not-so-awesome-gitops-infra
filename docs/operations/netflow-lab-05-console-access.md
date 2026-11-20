# ACT-NETFLOW-LAB-05 — The LAN console of the NetFlow laboratory

**Date:** 2026-11-20
**Branch:** `act/netflow-lab-05`
**Collector:** VM 201, `ubuntu-flow-collector-01`, `192.168.50.69`

This ACT publishes the console of the Akvorado analytics path to the
trusted LAN and customises the interface of the console for the internal
traffic of the laboratory.

It does **not** upgrade Akvorado, Docker, Traefik, Kafka, ClickHouse,
nfdump or any other package, and it does not touch VM 200, the networking
of the Proxmox host, the exporters, the capacity guard or the retention
policies.

## 1. The URL of the console

```text
https://192.168.50.69:18443/
```

The listener is bound **explicitly** to the verified address of the
collector. It is not bound to `0.0.0.0`, it is not published on IPv6, and
it is not published on the loopback.

The port is an alternative port, because the upstream configuration of the
laboratory already uses `8081` inside the Compose network and `18080` for
the private entry point of the laboratory.

### The trust of the client

The console terminates TLS with a certificate that is issued by the
**local certificate authority of the laboratory**. The certificate carries
the alternative names `flow-collector.lab.local` and `192.168.50.69`, so
that a client reaches the console by its address or by its name.

The certificate authority is generated on the collector, and it is **not**
committed to the repository. The client needs the authority of the
laboratory in its trust store:

```bash
# On the LAN client, as root:
sudo install -m 0644 flow-collector-ca.crt \
  /usr/local/share/ca-certificates/flow-collector-lab.crt
sudo update-ca-certificates
```

The authority is read from the collector with:

```bash
ssh ubuntu@192.168.50.69 \
  'sudo cat /srv/flow-data/akvorado/tls/ca.crt' > flow-collector-ca.crt
```

The certificate of the console itself is **not** trusted by default. A
client that does not trust the authority sees a warning, and the
connection is refused by the browser.

## 2. The authentication

The console of the laboratory is protected by the **BasicAuth** middleware
of the reverse proxy.

| Property | Value |
| --- | --- |
| Mechanism | HTTP Basic over TLS |
| Account | `laboperator` |
| Credentials | `ansible/secrets/lan-console-credentials.sops.yaml`, encrypted with SOPS and age |
| Password on the collector | the **bcrypt hash** only, in `/srv/flow-data/akvorado/tls/users.htpasswd` (mode 0640) |
| Identity of the request | the **authenticated username**, written into `Remote-User` |

The identity of the request is the name that the operator authenticated
with. It is **not** a static placeholder: the upstream configuration of
the laboratory injected `Remote-User=alfred` into **every** request, and
that arrangement was removed by this ACT.

The clear text of the password never enters the repository in clear text,
never enters a file of the guest, and never enters a log.

To read the password of the operator account:

```bash
cd ansible
SOPS_AGE_KEY_FILE=~/.config/sops/age/keys.txt \
  sops -d secrets/lan-console-credentials.sops.yaml
```

## 3. The interface of the console

The console shows the **internal** traffic of the laboratory.

| Setting | Value |
| --- | --- |
| `homepage-top-widgets` | `exporter`, `protocol`, `src-port` |
| `homepage-top-widgets-filter` | `InIfBoundary = internal` |
| `homepage-graph-filter` | `InIfBoundary = internal` |
| `default-visualize-options.filter` | `InIfBoundary = internal` |
| `default-visualize-options.dimensions` | `ExporterName` |

The five values are the laboratory defaults of the role
`flow_collector_akvorado`, and every one of them is an Ansible variable,
so that the interface can be changed without editing a template.

The settings live in the file `config/console.yaml` of the analytics path,
which the main configuration includes under the `console:` key. There is
therefore **no** second `console:` key: the file carries the keys of the
console section and nothing else.

## 4. The published ports of the collector

| Port | Protocol | Address | Service |
| --- | --- | --- | --- |
| 22 | TCP | `0.0.0.0`, `[::]` | SSH of the guest |
| 9995 | UDP | `0.0.0.0` | the archive path (`nfcapd`) |
| 2055 | UDP | `0.0.0.0`, `[::]` | the analytics path (Akvorado inlet) |
| 18443 | TCP | `192.168.50.69` | **the console of the LAN** |

The ports that stay on the loopback:

| Port | Service |
| --- | --- |
| 8080 | the private entry point of the laboratory (Traefik) |
| 18080 | the private entry point of the laboratory (the same, on the host) |
| 18081 | the loopback copy of the console |

The **administrative dashboard of Traefik** is **not** published. The
upstream configuration published it on the port `10179` of the outlet, on
every interface, and the baseline that the role prepares removes it.

The ClickHouse interface, the Kafka listener, the Valkey cache and the
internal Akvorado management endpoints are **not** published at all.

## 5. The firewall

The port of the console is restricted by the **`DOCKER-USER`** chain of
Docker, which carries two rules:

```text
-A DOCKER-USER ! -s 192.168.50.0/24 -p tcp -m tcp --dport 18443 -j DROP
-A DOCKER-USER -s 192.168.50.0/24 -p tcp -m tcp --dport 18443 -j ACCEPT
```

The chain is the only place where the source of a published port can be
filtered. A Docker-published port bypasses the ordinary rules of UFW,
because Docker inserts its own rules into the `FORWARD` chain and evaluates
them first.

The chain is rebuilt by the Docker daemon every time it starts, and the
rules are therefore restored by the unit
`flow-collector-docker-user.service`, which runs after the daemon and
which saves them into `/etc/iptables/rules.v4` with `iptables-save`.

The package `iptables-persistent` is **not** used: it **conflicts** with
`ufw` on Ubuntu 24.04, and the two packages would remove each other on
every run of the deployment.

### Why the `ipAllowList` middleware is not used

The middleware of the reverse proxy that restricts the source of a request
(`ipAllowList`) is deliberately **absent**.

A published port of Docker is reached through the translation of the
address of the `DNAT` chain, and the source of the packet is rewritten to
the gateway of the bridge of the project **before** the request reaches the
proxy. The middleware would therefore see the address of the bridge
instead of the address of the client, and it would refuse every request of
the trusted network — including the requests of a client of
`192.168.50.0/24`.

The same reason applies to the ordinary rule of UFW: the rule does **not**
name the address of the collector as its destination, because the packet
carries the address of the container of the reverse proxy by the time the
chain of the firewall reads it.

The restriction of the source is therefore enforced **once**, by the
`DOCKER-USER` chain, which filters the packet **before** the translation
of its address and which therefore sees the real address of the client.

## 6. The negative controls

The controls below were executed from the control host of the repository,
whose address is `192.168.50.240` and which is therefore **inside** the
trusted network.

| Control | Expected | Observed |
| --- | --- | --- |
| Anonymous request to the console | `401` | `401` |
| Anonymous request to the home page | `401` with `WWW-Authenticate: Basic` | `401`, `realm="NetFlow laboratory"` |
| Forged `Remote-User` header, no credential | `401` | `401` |
| Wrong password | `401` | `401` |
| Correct credential | `200` | `200` |
| The identity of the authenticated request | the authenticated username | `{"login":"laboperator"}` |
| A forged `Remote-User` **with** a correct credential | the authenticated username | `{"login":"laboperator"}` |
| The loopback copy of the console, no identity | `401` | `401` |
| The private entry point on the LAN | refused | refused |
| The dashboard of Traefik on the LAN | refused | refused |
| The ClickHouse interface on the LAN | refused | refused |
| The Kafka listener on the LAN | refused | refused |
| The console on an IPv6 address | refused | refused |
| SSH on the LAN | preserved | open |
| The NetFlow port on the LAN | preserved | reachable |
| The archive port on the LAN | preserved | reachable |

The evidence of the controls is in the execution report of the ACT:
`docs/operations/netflow-lab-05-execution-report.md`.

## 7. The configuration of the reverse proxy

The reverse proxy is configured through the **environment** of the
container, the same way the upstream configuration of the laboratory is
configured. The laboratory **adds** a third entry point, the `lan` one,
and a second provider of the dynamic configuration, the **file** provider.

The file provider reads `/etc/traefik/lan/traefik-lan-dynamic.yml`, and
that file carries:

* the **certificate store** of the console. Traefik v3 removed the plain
  TLS resolver, and the certificate of a router is attached through the
  default certificate store of the dynamic configuration;
* the **router** of the console, with an empty `tls:` section, which
  enables TLS;
* the chain of middlewares that protects it.

The chain of middlewares is the security of the path:

```text
console-lan-auth      the BasicAuth middleware
console-lan-identity  the removal of the identity headers of the client
```

The **BasicAuth** middleware is the only writer of the identity header.
Its `headerField` option makes the middleware delete the value that the
client sent and write the **authenticated username** into the same
header, in one operation. A client that sends a forged `Remote-User`
header therefore cannot become another user.

The `headers` middleware removes the **other** identity headers of the
client (`Remote-Name`, `Remote-Email`, `X-Logout-URL`, `X-Avatar-URL`),
which the console of Akvorado reads and which the BasicAuth middleware
does **not** write.

A **third** middleware that writes the identity header would be a
constant, because the middleware of the headers of Traefik v3 does **not**
render the value of `customRequestHeaders` as a template: it writes the
value as it stands. Such a middleware would replace the authenticated
name with a constant, and the console would see the constant instead of
the name of the operator.

## 8. The aliasing of the header names

Traefik v3.7 knows an aliasing header name — a name that contains a
character that is neither a letter, nor a digit, nor a dash — and it
aliases another header name. A client could therefore send
`Remote_User` and reach the console with an identity that the proxy did
not write.

The laboratory **rejects** the aliasing names on every entry point:

```text
TRAEFIK_GLOBAL_ALIASHEADERSSTRATEGY: reject
```

A request that carries an aliasing name is refused with a `400` instead
of being forwarded with an ambiguous identity.

## 9. The deployment

```bash
cd ansible
export SSH_AUTH_SOCK=...
export SOPS_AGE_KEY_FILE=~/.config/sops/age/keys.txt
ansible-playbook playbooks/flow_collector_stack.yml
```

The role `flow_collector_lan_console` owns the publication, and it runs
**after** the role that deploys the analytics path, because the Compose
override that publishes the port is written by that role.

The role reconciles the **running** stack with the **declared**
configuration. A stack that was started from an older configuration — for
example because a previous run was interrupted between the write of the
file and the restart — keeps the old configuration, and the handler of a
rerun does not fire, because nothing changed. The reconciliation
compares the published ports of the running stack with the ports that the
merged configuration declares, and it restarts the stack through its
lifecycle unit when they disagree.

## 10. The sources of the truth

| Property | Source |
| --- | --- |
| the interface of the console | `roles/flow_collector_akvorado/defaults/main.yml` |
| the console configuration | `roles/flow_collector_akvorado/templates/console.yaml.j2` |
| the published ports | `roles/flow_collector_akvorado/templates/docker-compose-lab.yml.j2` |
| the router and the middlewares | `roles/flow_collector_lan_console/templates/traefik-lan-dynamic.yml.j2` |
| the address, the certificate and the firewall | `roles/flow_collector_lan_console/defaults/main.yml` |
| the credentials | `secrets/lan-console-credentials.sops.yaml` |
