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

The port of the console is restricted by an **operator-owned** chain of
the firewall, `FLOW-COLLECTOR-LAN`, and the chain of Docker reaches it
through a **jump**:

```text
-A DOCKER-USER -m comment --comment flow-collector-lan-console -j FLOW-COLLECTOR-LAN

-A FLOW-COLLECTOR-LAN ! -s 192.168.50.0/24 -i eth0 -p tcp \
   -m conntrack --ctorigdst 192.168.50.69 --ctorigdstport 18443 \
   --ctdir ORIGINAL -m comment --comment flow-collector-lan-console -j DROP
```

The chain of Docker is the only place where the source of a published
port can be filtered. A Docker-published port bypasses the ordinary
rules of UFW, because Docker inserts its own rules into the `FORWARD`
chain and evaluates them first.

### Why the rule selects the **original** destination

The rule selects `--ctorigdst 192.168.50.69 --ctorigdstport 18443`, and
not `--dport 18443`.

Docker translates the published port in `nat/PREROUTING`, **before** the
`filter` table reads the packet: the destination of the packet becomes
the address of the container of the reverse proxy and the container port
`8443`. A rule that selects the **host** port therefore never matches
the forwarded traffic, and the console is reachable from every source
that can reach the host.

The conntrack subsystem records the original destination before the
translation and keeps it for the whole lifetime of the connection. The
rule of the laboratory therefore matches the forwarded traffic, and it
survives the recreation of the container of the reverse proxy: it does
not depend on the dynamic address of that container.

The rule of the trusted source is **absent**: the ordinary forwarding of
Docker already permits the clients of the trusted network, and a rule
that accepts the traffic would only make the policy harder to read.

### The lifecycle of the policy

The chain of Docker is rebuilt by the Docker daemon every time it
starts, and the rules are therefore restored by the unit
`flow-collector-docker-user.service`, which runs after the daemon:

```ini
[Unit]
After=docker.service
Requires=docker.service

[Service]
Type=oneshot
RemainAfterExit=true
ExecStart=/usr/local/sbin/flow-collector-firewall-policy
ExecStartPost=/usr/local/sbin/flow-collector-firewall-verify
```

The unit of the analytics path **requires** the unit of the restoration
and consults the **read-only** verification as its startup gate, so that
a console whose source restriction is absent never starts:

```ini
Requires=flow-collector-docker-user.service
ExecStartPre=/usr/local/sbin/flow-collector-firewall-verify
```

A timer revalidates the effective policy every minute, because the
state of the unit is `active (exited)` for the whole lifetime of the
boot and says **nothing** about the rules of the kernel:

```text
flow-collector-firewall-revalidate.timer -> flow-collector-firewall-revalidate.service
```

The unit of the revalidation is **transient**. It carries
`Type=oneshot` and it deliberately does **not** carry
`RemainAfterExit=`, and the reason is the interaction that
`systemd.timer(5)` documents: "services with `RemainAfterExit=yes` set
... are usually not suitable for activation via repetitive timers, as
they will only be activated once, and then stay around forever", and a
timer does not restart a unit that is already active.

A unit that stays active after its first run is therefore activated
**once**, and a guard that runs once proves nothing. The defect was
observed on the live collector: the service stayed `active (exited)`,
the timer reported `Trigger: n/a` and an empty
`NextElapseUSecRealtime`, and the guard never detected a vanished
restriction again. The timer measures the interval from the
**completion** of the previous run:

```ini
[Timer]
OnBootSec=2min
OnUnitInactiveSec=1min
```

### The containment of a vanished restriction

The revalidation is **read-only**: it detects a policy that disappeared
and it reports it. A detection that does not close the exposure leaves
the console published without its restriction, and the window between the
disappearance and the repair is exactly the window that has to be
bounded.

The unit of the revalidation therefore carries an `OnFailure=` handler
that starts the **containment**:

```ini
[Unit]
OnFailure=flow-collector-firewall-containment.service
```

The containment stops the **publisher** of the console, and it proves
that the stop succeeded:

```ini
[Service]
Type=oneshot
ExecStart=/usr/bin/systemctl stop akvorado-stack.service
ExecStartPost=/bin/sh -c 'systemctl is-active akvorado-stack.service >/dev/null 2>&1 && { echo "flow-collector: the publisher of the console is still active." >&2; exit 1; }; echo "flow-collector: the publisher of the console is stopped."'
```

The unit is **transient**: it carries no `RemainAfterExit=`, exactly
like the unit of the revalidation. A unit that stays active is not
started again by the manager of systemd, and the containment would
therefore contain the **first** incident only. The second incident — a
restriction that vanishes after a recovery — would be detected and
reported, and it would **not** be contained, and the console would stay
published without its restriction.

The `ExecStop` of the unit of the analytics path runs
`docker compose down`, and the container of the reverse proxy — the one
that holds the published port — is removed with it. The listener on the
port of the console disappears, and an untrusted source has nothing to
reach.

The containment is **durable**, and not only a moment of safety: the
unit of the analytics path consults the **read-only** verification as
its startup gate, so that a start that the capacity guard attempts
while the policy is absent **fails**. The Compose project never starts,
and the console is never published.

The containment is deliberately **not** a repair: it does not write a
rule and it does not restart the analytics path. The restoration of the
policy is the job of the unit of the restoration, and the analytics
path is started again by the operator or by the next run of the
deployment.

### The idempotence of the installation

The script of the policy is a genuine **no-op** when the effective
policy is already the policy that the laboratory declares: it reads the
rules of the kernel, it compares them with the expectation, and it
writes **nothing** when the two are the same. The rule of the
laboratory is therefore never removed and reinserted, and its counters
are never reset.

When a repair **is** necessary, the replacement is installed **before**
the stale rule is removed, so that the chain of the laboratory carries
an effective restriction **throughout** the transaction.

The comparison is **exact**. The kernel normalises the order of the
clauses of a rule when it prints it, and the comparison is therefore a
comparison of the **canonical** forms — the sorted sets of the clauses
of the rules — and not a comparison of substrings. A comparison of
substrings accepts a rule that carries the expected clauses **and** an
additional clause that changes its meaning.

The verification compares the **first effective rule** of the chain, and
not a rule that is found **among** the rules of the chain. A rule that
is preceded by a rule that accepts the traffic protects nothing, and it
is rejected.

### The conservation of the rules that the laboratory does not own

A repair of the policy **never** erases the firewall policy of another
application. The invariant of the writer is a simple one:

> The writer may add, reorder and remove only the rules that belong to
> the NetFlow laboratory. It never deletes the rules of another
> application.

The chain `DOCKER-USER` belongs to Docker and to **every other
application** of the host, and the chain `FLOW-COLLECTOR-LAN` belongs to
the operator. The laboratory owns **one** rule in the first chain and
**one** in the second, and every other rule of both chains survives a
repair — whether it accepts the traffic, refuses it, or jumps into the
chain of another application.

The writer performs **no** removal of the rules that precede the
restriction, and the absence is deliberate. The removal was
**unnecessary** as well as destructive: the rule of the laboratory and
the jump into its chain are inserted at the **first** position of their
chain, and the kernel evaluates the rules of a chain in their order. The
restriction is therefore the first rule that the packet meets, and the
rules that follow it cannot weaken it.

The **only** rules that the writer removes are the **obsolete** rules
that the laboratory owns — a duplicate of the restriction, or a stale
copy of the jump. They are removed **after** the installation of the
replacement, so that the effective restriction of the console survives
the transaction.

The ownership of a rule is decided by an **exact** comparison of the
**value** of its comment with the comment of the laboratory. A
**substring** search would claim the rules whose comment merely
contains the comment of the laboratory:

```text
-A DOCKER-USER -s 10.40.0.0/16 -m comment \
    --comment not-flow-collector-lan-console -j ACCEPT
```

That rule belongs to another application, and a substring search would
delete it. The defect was found by the live qualification
ACT-NETFLOW-LAB-05A-LIVE-QUAL-01.

The error of a deletion is **not** suppressed. The script fails closed:
a deletion that fails reports the rule that it could not remove and
stops with a non-zero status, instead of leaving an obsolete rule in
place while it reports a success.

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
chain of the laboratory, which filters the packet on the **original**
destination and therefore sees the real address of the client.

### The private key of the certificate authority

The private key of the certificate authority does **not** live in the
directory that is mounted into the container of the reverse proxy:

```text
/var/lib/flow-collector-pki/   drwx------ root root
    ca.key                     -rw------- root root
    ca.crt                     -rw-r--r-- root root

/srv/flow-data/akvorado/tls/   (the directory that is mounted)
    ca.crt                     -rw-r--r-- root root
    server.crt                 -rw-r--r-- root root
    server.key                 -rw------- root root
    users.htpasswd             -rw-r----- flow flow
```

The reverse proxy terminates TLS with the certificate of the console and
presents the certificate of the authority as its chain. It never signs
anything, and it has no reason to read the signing key.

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

### The controls of the source isolation

ACT-NETFLOW-LAB-05A added the control of the **source** of the request,
and it was executed from a client that is **outside** the trusted
network. The untrusted client is the gateway of the laboratory, and it
binds the address `10.95.0.56` explicitly:

```bash
socat "TCP4:192.168.50.69:18443,bind=10.95.0.56" -
```

| Control | Expected | Observed |
| --- | --- | --- |
| The console from an untrusted source | blocked | the connection times out |
| The counter of the drop rule | increases | 4 → 8 packets |
| The jump of the chain of Docker | is crossed | 128 → 198 packets |
| The console from the trusted source, in parallel | `200` | `200` |

The connection of the untrusted client never reaches the console, and the
counter of the rule proves that the packet reached the rule and that the
rule refused it. The failure therefore happens at the **network
boundary**, and not at the BasicAuth middleware.

The controls of the **lifecycle** of the restriction were executed on
the live collector:

| Control | Expected | Observed |
| --- | --- | --- |
| The policy is removed from the chain | the verification fails | `rc=1` |
| The stack is started without the policy | the console does not start | `status=1/FAILURE` |
| The listener of the console | absent | absent |
| The collector is restored | healthy | 8/8 containers, the flows resume |
| The daemon is restarted | the policy is written again | the unit restarts at `+0s` |
| The console after the restart of the daemon | `200` | `200` |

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
| the policy of the firewall | `roles/flow_collector_lifecycle/templates/firewall-policy.sh.j2` |
| the verification of the policy | `roles/flow_collector_lifecycle/templates/firewall-verify.sh.j2` |
| the restoration of the policy | `roles/flow_collector_lifecycle/templates/flow-collector-docker-user.service.j2` |
| the revalidation of the policy | `roles/flow_collector_lifecycle/templates/flow-collector-firewall-revalidate.timer.j2` |
| the containment of a vanished restriction | `roles/flow_collector_lifecycle/templates/flow-collector-firewall-containment.service.j2` |
| the private key of the authority | `roles/flow_collector_lan_console/defaults/main.yml` |
| the credentials | `secrets/lan-console-credentials.sops.yaml` |

## 11. The renewal of the certificate of the console

The certificate of the console is issued by the authority of the
laboratory, and the renewal reads the **isolated** private key:

```text
openssl x509 -req -sha256 -days 825 \
  -in /srv/flow-data/akvorado/tls/server.csr \
  -CA /var/lib/flow-collector-pki/ca.crt \
  -CAkey /var/lib/flow-collector-pki/ca.key \
  -CAcreateserial \
  -out /srv/flow-data/akvorado/tls/server.crt
```

The key is read from the **root-only** directory, and it is never read
from the directory that is mounted into the container. The authority is
generated **once**: the generation is guarded on the isolated directory
**and** on the directory that is mounted, so that an authority is never
generated beside a previous one.
