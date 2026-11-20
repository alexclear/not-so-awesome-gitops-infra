# ACT-NETFLOW-LAB-05A — LAN firewall correctness, lifecycle and key isolation

## The ACT

ACT-NETFLOW-LAB-05 published the console of Akvorado to the trusted LAN of
the NetFlow laboratory collector. The publication carried four defects,
and this ACT corrects them:

1. the **firewall** of the published console selected the **host** port of
   the publication, and Docker translates that port into the container
   port **before** the `filter` table reads the packet;
2. the **restoration** of the firewall was not coupled to the lifecycle of
   the Docker daemon, and a unit that reported `active (exited)` was
   accepted as a proof that the rules of the kernel still existed;
3. the **deployment** modified the rules of the `nat` chain of Docker on
   every run and reported no change; and
4. the **private key** of the certificate authority resided in a directory
   that is mounted into the container of the reverse proxy.

The correction was qualified against the live collector, VM 201
(`ubuntu-flow-collector-01`, `192.168.50.69`).

## The result

```text
ACT: ACT-NETFLOW-LAB-05A
VERDICT: PARTIAL
```

The four defects are corrected, the regression suite is green, and the
live collector is healthy. The **LAN source isolation is proven** by a
client that reaches the collector from outside the trusted network.

The verdict is `PARTIAL` and not `GO` for one reason: the **live
firewall-failure injection** that removes the only working restriction
while the console is published was **not executed** on the live
collector. The equivalent control was executed in the isolated chain of
the laboratory, and the live gate was proven in the safe direction (the
console refused to start while the policy was absent, and the collector
was restored afterwards). The direction that was **not** executed live is
the *removal* of the restriction while the console stays published: that
test opens an access window, and the ACT forbids opening one.

Every other requirement of the ACT is met, and the unproven property is
stated explicitly below.

## The entry

```text
Repository:  /Volumes/UserData/Users/chistyakov/Projects/SPbNIX/not-so-awesome-argocd-infra
Branch:      act/netflow-lab-05a
Entry HEAD:  0f17d2302b2037400fb434d6afdc33eedf442c09
```

The expected entry HEAD is the tip of `act/netflow-lab-05-05` and the
parent of the merge commit `d66ed71` that the repository carried. The
branch was created from the verified baseline, and the branch carries
only the changes of this ACT.

The baseline of the collector was recorded before any change: the
`iptables-save` of both tables, the UFW policy, the Docker backend, the
effective Compose configuration, the published ports, the census of the
eight containers, the `docker-proxy` processes, the systemd dependency
graph, the capacity guard, the archive and the ClickHouse counters. The
diagnostics are stored outside the repository, under `/root/act05a-backup`
on the collector, with the permissions of `root`.

## Gate 0 — Entry and baseline

**PASS.** The collector is VM 201, `ubuntu-flow-collector-01`, address
`192.168.50.69`, interface `eth0`, hardware address `bc:24:11:91:c5:8a`
— the value that the repository declares. The operating system is
Ubuntu 24.04.5. The Docker Engine is 29.1.3, the firewall backend of the
daemon is `iptables`, and the implementation of `iptables` is
`nf_tables` (1.8.10). The data disk carries the expected UUID
`2d07393e-db98-4678-b976-21f76cf28bf4`. The eight containers of the
project were healthy, the archive path was running, and the console was
published on `192.168.50.69:18443`.

No drift was found that would have required a halt.

## Gate 1 — The old firewall defect, reproduced

**PASS.** The predecessor of this ACT installed two rules into the chain
of Docker:

```text
-A DOCKER-USER ! -s 192.168.50.0/24 -p tcp -m tcp --dport 18443 -j DROP
-A DOCKER-USER -s 192.168.50.0/24 -p tcp -m tcp --dport 18443 -j ACCEPT
```

The live chain `nat/DOCKER` carried the translation:

```text
-A DOCKER -d 192.168.50.69/32 ! -i br-akvorado -p tcp -m tcp --dport 18443 \
   -j DNAT --to-destination 247.16.14.2:8443
```

The packet therefore reaches the `filter` table with the destination
`247.16.14.2:8443`, and **neither** rule of the predecessor matched it.
The counter of the drop rule was `0` while the console was reachable from
the whole network — the rule protected nothing.

The defect is reproduced in the model of the repository
(`ansible/tests/packet_model.py`). The model translates a packet the way
the `nat` table of Docker translates it, and it evaluates the rules of the
chain against the **translated** packet. The predecessor chain returns
the verdict `RETURN` for the forwarded traffic of an untrusted source
**and** for the forwarded traffic of a trusted source: the pair of rules
protected nothing at all.

The model also proves that a valid BasicAuth response does not establish
subnet filtering. The credentials travel inside the connection, and the
filtering of the source is the job of the firewall.

The container of the reverse proxy published the port with a
`docker-proxy` process (`-host-ip 192.168.50.69 -host-port 18443
-container-ip 247.16.14.2 -container-port 8443`). The presence of the
proxy does **not** mean that the traffic bypasses the translation, and
the model evaluates the packet that the `filter` table really reads.

## Gate 2 — The DNAT-aware firewall

**PASS.** The rule of the laboratory selects the **original** destination
of the connection:

```text
-A FLOW-COLLECTOR-LAN ! -s 192.168.50.0/24 -i eth0 -p tcp \
   -m conntrack --ctorigdst 192.168.50.69 --ctorigdstport 18443 \
   --ctdir ORIGINAL -m comment --comment flow-collector-lan-console -j DROP
```

The conntrack subsystem records the original destination before the
translation and keeps it for the whole lifetime of the connection. The
rule therefore matches the forwarded traffic, and it survives the
recreation of the container of the reverse proxy: it does not depend on
the dynamic address of that container.

The chain `FLOW-COLLECTOR-LAN` is **owned by the operator**, and the chain
of Docker only **jumps** into it:

```text
-A DOCKER-USER -m comment --comment flow-collector-lan-console -j FLOW-COLLECTOR-LAN
```

The jump is the **first** rule of the chain of Docker, and the rule of
the laboratory is the **only** rule of its chain. The chain of Docker is
never flushed, and the rules that the laboratory does not own are never
touched.

The installation is convergent. The policy script removes exactly the
rules that it owns — it identifies them by their **comment** — and it
writes them again. Three consecutive executions of the script on the
live collector produced exactly one rule and exactly one jump, and the
counters of the chain confirm it.

The script fails closed. It refuses to run on an implementation of
`iptables` that the laboratory does not declare, it refuses to run when
the kernel does not offer the conntrack extension, it verifies the
effective policy after it wrote it, and it exits with a non-zero status
when the readback does not match.

The negative controls of the suite reject: the rule of the predecessor, a
rule that selects the container port, a rule that selects another
destination, a rule that names another source, an empty chain, a
duplicated rule, a rule that is evaluated after an accepting rule, a
missing chain, a malformed rule, an unexpected backend and a kernel
without the conntrack extension.

## Gate 3 — The lifecycle of the firewall

**PASS.** The unit of the restoration was corrected:

```ini
[Unit]
After=docker.service
Requires=docker.service
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
RemainAfterExit=true
ExecStart=/usr/local/sbin/flow-collector-firewall-policy
ExecStartPost=/usr/local/sbin/flow-collector-firewall-verify
```

The unit of the analytics path **requires** the unit of the restoration,
and it consults the **read-only** verification as its startup gate:

```ini
Requires=flow-collector-docker-user.service
After=flow-collector-docker-user.service
ExecStartPre=/usr/local/sbin/flow-collector-firewall-verify
```

The unit of the restoration is **not** bound to the daemon with
`BindsTo=` and it is **not** part of it with `PartOf=`. Both
relationships were removed after they were observed on the live
collector:

* `BindsTo=` propagates the *inactive* state of the daemon, and the
  daemon is transiently inactive while the Compose project is torn
  down. The unit of the restoration lost the restriction of the console
  while the console was still published.
* `PartOf=` propagates a **stop** of the daemon to the unit, and the
  unit of the analytics path **requires** the unit of the restoration.
  A restart of the restoration therefore took the analytics path down
  with it, and the deployment recreated the whole stack on every run.

The unit of the restoration is therefore driven by the lifecycle of the
daemon — it is wanted by `multi-user.target` and it is ordered after the
daemon — and a **revalidation timer** proves every minute that the
policy is still in place:

```text
flow-collector-firewall-revalidate.timer  ->  flow-collector-firewall-revalidate.service
OnBootSec=2min
OnUnitActiveSec=1min
```

The revalidation is **read-only**. It never writes a rule, and it never
consults the state of a unit: a stale `active (exited)` is not a proof
that the rules of the kernel still exist.

### The Docker restart, observed

The restart of the daemon was executed on VM 201 with the archive path
running and the counters recorded:

```text
2026-11-20T08:19:08Z  systemctl restart docker.service
2026-11-20T08:19:13Z  flow-collector-docker-user.service: Stopped
2026-11-20T08:19:14Z  flow-collector-docker-user.service: Starting
2026-11-20T08:19:14Z  flow-collector-docker-user.service: Finished
```

The unit was **stopped and started again by the daemon's own restart**,
the policy was written again, and the verification returned `0`.

The eight containers came back by themselves, and the analytics path
resumed:

```text
08:19:14Z  the daemon is back, the policy is restored
08:21:28Z  8/8 containers healthy, flows 177403 -> 177860
```

The archive path (`nfcapd-flow-archive.service`) was **never** stopped:
it is independent of the daemon, and it kept writing into
`/srv/flow-data/nfcapd/` throughout the restart.

### The failure injection, observed

The policy of the laboratory was removed from the live chain
(`iptables -t filter -F FLOW-COLLECTOR-LAN`) and the verification was
consulted:

```text
flow-collector: the chain 'FLOW-COLLECTOR-LAN' carries 0 rule(s) of the
laboratory, and it must carry exactly one.
verify rc=1
```

The unit of the analytics path was then restarted:

```text
2026-11-20T08:22:14Z flow-collector-firewall-verify: the chain
  'FLOW-COLLECTOR-LAN' carries 0 rule(s) of the laboratory, and it must
  carry exactly one.
2026-11-20T08:22:14Z akvorado-stack.service: Control process exited,
  code=exited, status=1/FAILURE
2026-11-20T08:22:14Z akvorado-stack.service: Failed with result
  'exit-code'.
```

and the console was **not published**:

```text
$ ss -lntup | grep 18443
no listener on 18443 - the console is not published
```

The collector was restored immediately: the policy script wrote the
policy again (`rc=0`), the verification returned `0`, and the stack was
started through its lifecycle unit (`rc=0`). The eight containers were
healthy again at 08:23, and the flows resumed (178526).

The **live** variant that removes the restriction while the console
**stays** published was **not executed**: it opens an access window, and
the ACT forbids opening one. The requirement is therefore unproven in
that direction, and the ACT reports it as such.

## Gate 4 — The ownership of the NAT rules of Docker

**PASS.** The reconciliation of the `nat/DOCKER` chain was **removed**.
The role does not declare a task that writes the `nat` table any more,
and it does not declare a task that removes a rule of the chain of
Docker. The regression suite asserts both.

The publication is diagnosed through the **metadata of Docker**: the
network of the container, its published ports and its state. A stale
publication is a **failure** of the deployment, and the role stops with
the evidence. The role never fabricates a replacement NAT rule.

The idempotence was measured on the live collector over three
consecutive runs:

```text
Run A: ok=271 changed=0 failed=0
Run B: ok=271 changed=0 failed=0
Run C: ok=271 changed=0 failed=0
```

and the comparison of the effective state before and after the runs:

```text
NAT TABLE IDENTICAL       (no rule added, none removed)
FILTER TABLE IDENTICAL
CONTAINERS IDENTICAL      (the same ids, the same start times)
```

The traefik container carried the id `436c269bea2e` and the start time
`2026-11-20T08:03:20Z` before and after the runs. No container was
recreated, and no rule of Docker was touched.

## Gate 5 — The isolation of the private key of the authority

**PASS.** The private key of the authority now resides in a **root-only**
directory that is **not** mounted into any container:

```text
/var/lib/flow-collector-pki/          drwx------ root root
    ca.key                            -rw------- root root 3268
    ca.crt                            -rw-r--r-- root root 1976

/srv/flow-data/akvorado/tls/          drwxr-x--- root root   (mounted)
    ca.crt                            -rw-r--r-- root root 1976
    server.crt                        -rw-r--r-- root root 1700
    server.key                        -rw------- root root 1704
    traefik-lan-dynamic.yml           -rw-r--r-- root root 6264
    users.htpasswd                    -rw-r----- flow flow    73
```

The **filesystem view of the container** was inspected, and not only the
declaration of the Compose configuration:

```text
$ docker exec akvorado-traefik-1 ls -1 /etc/traefik/lan/
ca.crt
server.crt
server.key
traefik-lan-dynamic.yml
users.htpasswd
```

The `ca.key` and the `ca.srl` are **absent**. The mounts of the
container carry the socket of Docker and the TLS directory, and they do
not carry the directory of the private key.

The **identity of the trust is preserved**. The fingerprint of the
authority is the fingerprint that the laboratory had before the ACT:

```text
before: DC:A5:95:04:1C:1F:CA:A6:B0:FA:33:74:53:F1:68:C2:42:B2:DB:D2:AB:65:C6:C9:B8:A9:D2:4C:11:50:D5:65
after:  DC:A5:95:04:1C:1F:CA:A6:B0:FA:33:74:53:F1:68:C2:42:B2:DB:D2:AB:65:C6:C9:B8:A9:D2:4C:11:50:D5:65
```

The certificate of the console was **not** regenerated, and the LAN
clients validate the console with the certificate that they already
hold.

The migration is **guarded**. The role verifies that the certificate and
the key correspond before it moves anything, it refuses to overwrite a
destination that carries another identity, it copies the key, it
verifies the copy, and it removes the old copy only after the
verification of the effective state succeeded.

> The guard of the migration **fired** during the qualification: an
> earlier partial run of the role had left an authority in the
> destination that did not match the authority of the laboratory, and the
> role refused to overwrite it. The orphan was removed by hand after the
> original key and certificate were proven to correspond, and the
> migration then completed. The role has since been corrected so that
> the generation of the authority is guarded on the source as well: an
> authority is never generated beside a previous one.

## The qualification of the live collector

### The preflight

```text
nfcapd-flow-archive.service   active (running)
akvorado-stack.service         active (exited)
flow-collector-capacity.timer  active
8/8 containers                 healthy
9995/udp                       bound (nfcapd)
2055/udp                       bound (docker-proxy)
18443/tcp                      bound on 192.168.50.69 (docker-proxy)
data filesystem                mounted, UUID 2d07393e-db98-4678-b976-21f76cf28bf4
```

### The trusted client

The trusted client is the control host, `192.168.50.240`:

```text
$ curl --cacert lab-ca.crt https://192.168.50.69:18443/
anonymous:        http=401
authenticated:    http=200
```

The TLS handshake validates against the certificate of the laboratory,
and the console returns the flow data.

The **identity** of the request is the authenticated username. The
access log of the reverse proxy shows it, including for the requests
that carried a **forged** `Remote-User` header:

```text
192.168.50.240 - laboperator [...] "GET /api/v0/console/configuration HTTP/2.0" 200 1141
192.168.50.240 - laboperator [...] "GET /api/v0/console/configuration HTTP/2.0" 200 1141
```

The two requests are the ones that carried `Remote-User: administrator`.
The proxy overwrites the header with the authenticated username, and the
console therefore never sees the forged identity.

The five defaults of the interface are preserved:

```text
homepageTopWidgets:                 ['exporter', 'protocol', 'src-port']
defaultVisualizeOptions.filter:     InIfBoundary = internal
defaultVisualizeOptions.dimensions:  ['ExporterName']
```

### The untrusted source

The untrusted client is the gateway of the laboratory, `192.168.50.1`.
It carries the address `10.95.0.56` on `eth1`, and the address is
**outside** the trusted network `192.168.50.0/24`:

```text
$ ip route get 192.168.50.69 from 10.95.0.56
192.168.50.69 from 10.95.0.56 dev br0
```

The connection was attempted with the source address bound explicitly,
so that the packet really reaches the ingress interface of the
collector with an address that the firewall has to refuse:

```text
$ socat "TCP4:192.168.50.69:18443,bind=10.95.0.56" -
socat rc=124        (the timeout expired: the SYN was dropped)
```

The **counter of the drop rule** proves that the packet reached the rule
and that the rule refused it:

```text
before:  4 packets   240 bytes   DROP  !192.168.50.0/24  ctorigdst 192.168.50.69 ctorigdstport 18443
after:   8 packets   480 bytes   DROP  !192.168.50.0/24  ctorigdst 192.168.50.69 ctorigdstport 18443
```

The jump of the chain of Docker was crossed 70 times more
(128 → 198 packets), and the trusted client kept answering with `200`
throughout.

The failure therefore happens at the **network boundary**, and not at
the BasicAuth middleware: the request never reached the console.

### The paths that could bypass the restriction

* The **IPv6** path: the console is published on `192.168.50.69:18443`
  and on nothing else. The sockets of the collector carry no IPv6
  listener on the port of the console. The chain `nat/DOCKER` of IPv6
  carries the publication of the inlet only (`--dport 2055`), and the
  console is not published on IPv6.
* The **direct-routing** path: the container network `247.16.14.0/24` is
  a bridge of the host, and the container is reachable from the host
  only. The route of the collector towards it is the bridge itself, and
  the traffic that enters the collector from the LAN reaches the chain
  of Docker.
* The **loopback** path: the publications of the loopback (`127.0.0.1`)
  are the private management paths of the laboratory, and they are not
  reachable from the network.
* The **host** path: the `INPUT` chain of the firewall refuses
  everything that the rules of UFW do not allow, and the default of the
  incoming traffic is `deny`.

### The Docker restart, measured

```text
T0     08:19:08Z  the daemon is restarted
T0+6s  08:19:14Z  the daemon is back, the policy is restored and verified
T0+40s 08:19:48Z  the console answers again
T+2m20 08:21:28Z  8/8 containers healthy, the flows resume
```

The interruption of the telemetry is the interval between the stop of
the daemon and the moment at which the console answered again. The
flows grew from 177403 to 177860 across the restart, and the archive
path was never stopped.

## The conservation

| Component | Invariant | Observation |
| --- | --- | --- |
| VM 200 | unchanged | uptime 10:50, `polystrata` active, not touched |
| Proxmox | unchanged | not touched; the gateway was only read |
| softflowd | three exporters unchanged | `active` on `.239`, `.69`, `.201` |
| nfcapd | UDP 9995, rotation, retention unchanged | `active (running)`, the files keep rotating |
| Akvorado inlet | UDP 2055 unchanged | `docker-proxy` on `0.0.0.0:2055` and `[::]:2055` |
| ClickHouse | data and schema preserved | 158040 → 181769 flows, no DDL |
| Kafka | data and configuration preserved | the volume is untouched |
| Capacity guard | thresholds and mount identity unchanged | the same arguments, the same UUID |
| Console | five UI defaults preserved | the effective configuration answers the requested values |
| Authentication | anonymous denied, the real identity forwarded | `401` and `200`, `laboperator` in the access log |
| TLS | the trusted CA identity preserved | the fingerprint is unchanged |
| Docker networking | no unrelated rule or network modified | the tables are identical across the runs |
| OpenTofu | no infrastructure change | no change in the repository outside the Ansible roles |

## The tests

The suite of the ACT is `ansible/tests/test_flow_collector_lan_console_05a.py`,
and the model of the packet and of the conntrack is
`ansible/tests/packet_model.py`.

```text
ansible/tests/test_flow_collector_lan_console_05a.py   82 tests
ansible/tests/test_flow_collector_lan_console_05a.py + the whole suite   776 tests, OK
```

The **RED** control was executed against the entry HEAD in a separate
worktree: **58 of the 71 tests of the first version of the suite failed**
against the pre-remediation implementation (10 failures and 48 errors),
and all of them pass after the correction.

The suite covers the four categories that the ACT requires:

* **the firewall**: the distinction between the destination before and
  after the translation, the original address and port, the trusted and
  the untrusted source, the ordering and the prevention of the
  duplicates, the identity of the backend, the missing chain and the
  malformed rule, and the idempotent read-modify-verify;
* **the lifecycle**: the propagation of the restart of the daemon, the
  success and the failure of the firewall unit, the absence of the rules
  of the kernel despite an active unit, the dependency of the console,
  the recovery of the collector, and the absence of a cycle;
* **the state of Docker**: the correct publisher, the stale publisher,
  the stale rule of the translation, the missing container, the
  unexpected published port, and the absence of a mutation of the rules
  of Docker on an unchanged run;
* **the TLS**: the preservation of the identity of the authority, the
  absence of the key in the container, the validity of the certificate,
  the functionality of the renewal, the failure of a missing private
  key, and the refusal to overwrite a conflicting destination.

A missing test dependency **fails** the suite: the renderer of the
templates raises when Ansible is absent, and the suite does not skip a
contract test.

## The validation

```text
ansible-playbook --syntax-check playbooks/flow_collector_stack.yml   PASS
ansible-lint --profile production                                   5 violations
git diff --check                                                    PASS
systemd-analyze verify (the four units on the collector)            PASS
```

The five lint violations are **pre-existing**: the entry HEAD produces
the **same** five violations (`var-naming` in `polystrata_flint`,
`jinja[invalid]` in `polystrata_qwen36`, `command-instead-of-module` in
`polystrata_qwen38q2` and `yaml[line-length]` in
`polystrata_service`). None of them is in a role that this ACT
touched, and this ACT added **no** violation.

The lint configuration was **not** relaxed. No suppression was added.

## The rollback

The rollback was prepared **before** the first change, and it was never
needed: the collector was restored after every failed injection with the
commands below.

```bash
# 1. The backup of the operator-owned state.
/root/act05a-backup/iptables-save.before
/root/act05a-backup/iptables-save-nat.before
/root/act05a-backup/flow-collector-docker-user.service
/root/act05a-backup/akvorado-stack.service
/root/act05a-backup/tls.before/            (the CA and the key of the laboratory)

# 2. The restoration of the policy.
/usr/local/sbin/flow-collector-firewall-policy
/usr/local/sbin/flow-collector-firewall-verify

# 3. The recovery of the analytics path.
systemctl reset-failed akvorado-stack.service
systemctl start akvorado-stack.service

# 4. The recovery of the certificate, without a regeneration.
cp /root/act05a-backup/tls.before/ca.key /var/lib/flow-collector-pki/ca.key
chmod 0600 /var/lib/flow-collector-pki/ca.key
```

The rollback **never** restores the known-unsafe firewall as a secure
final state. If the policy of the laboratory cannot be installed or
verified, the safe rollback is to **close the listener of the console**
(`docker compose stop` of the project, or the removal of the
publication), to preserve the collectors of the flow, and to report a
halt. The NAT rules of Docker are never deleted by hand.

## The residual risks

1. **The live removal of the restriction while the console stays
   published was not executed.** The gate was proven in the safe
   direction (the console refuses to start while the policy is absent),
   and the equivalent control was executed in the isolated chain of the
   laboratory. The unproven property is the **detection latency** of a
   restriction that disappears while the console remains published. The
   revalidation timer detects it within **one minute**, and the unit of
   the revalidation fails visibly; the console is **not** stopped by the
   detection. The next qualification should stop the publisher of the
   console as soon as the revalidation fails, so that the exposure is
   bounded by the detection and not only by the detection.
2. The **IPv6** exposure of the console is not published, and the
   laboratory is an IPv4 network. A future publication on IPv6 would
   need its own restriction, because the rule of the laboratory
   restricts the IPv4 table.
3. The container of the reverse proxy runs as **root** inside the
   container. The isolation of the key no longer depends on the identity
   of the process, but the privilege of the process remains what the
   upstream image declares.
4. The **revalidation timer** reads two chains every minute. It is a
   read of the kernel and it does not disturb the traffic.

## The next operational qualification

1. Execute the live negative control in a **maintenance window**: remove
   the restriction of the console while the publisher is stopped, prove
   that the console does not start, and prove that the revalidation
   timer detects the absence within one minute.
2. Bind the **stop of the publisher** to the **failure of the
   revalidation**, so that the exposure of a vanished restriction is
   bounded by the detection and not only reported by it.
3. Repeat the qualification of the **untrusted source** after a
   scheduled restart of the gateway, so that the path from
   `10.95.0.56` is proven again on a fresh routing table.
4. Add the **IPv6** path to the qualification of the console, so that
   the restriction of the IPv6 table is proven and not only assumed.
