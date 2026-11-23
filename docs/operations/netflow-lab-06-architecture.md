# ACT-NETFLOW-LAB-06 — The architecture of NetBox in the laboratory

## The purpose of this document

This document describes the deployment of NetBox on the collector
`ubuntu-flow-collector-01` (`192.168.50.69`, VMID 201): the services,
the storage, the isolation, the lifecycle and the integration with the
analytics path of Akvorado.

Every statement that describes the **running** system is a live
observation on the collector. Every statement that describes a
**decision** is a decision of this ACT and it names its reason.

## The place of NetBox in the laboratory

NetBox is the IPAM of the laboratory: it is the source of truth of the
addresses, of the prefixes and of the virtual machines. It is **not** a
monitoring system, it is **not** a metrics database and it is **not**
part of the ingestion path of the flows.

The laboratory keeps two independent systems on one collector:

```text
                 +-------------------------------------------+
                 |              collector 201                  |
                 |                                           |
  UDP 2055 --->  |  inlet ---> kafka ---> outlet ---> click-  |
  UDP 9995 --->  |                  |            house      |
                 |                  |                         |
                 |                  +---> enrichment ---> +  |
                 |                          |            |  |
                 |                     netbox (read-only) |  |
                 |                                           |
                 |  netbox-stack.service                       |
                 |    netbox / worker / postgres / valkey x2   |
                 +-------------------------------------------+
```

The lifecycle of the two systems is **separate**. The unit
`akvorado-stack.service` owns the analytics path, the unit
`netbox-stack.service` owns the stack of NetBox, and neither of them
touches the containers of the other. The capacity guard of the
laboratory suspends the analytics path when the data disk fills, and it
never suspends NetBox. The firewall containment of the laboratory stops
the publisher of the console, and it never stops NetBox.

## The services of the stack of NetBox

The stack is a **separate Compose project**, named `netbox`, and it is
deployed in `/srv/flow-data/netbox` with the override
`docker-compose-lab.yml` of this repository.

| Service | Image | Role |
| --- | --- | --- |
| `netbox` | `netboxcommunity/netbox:v4.7.5-5.1.2` | the web interface and the REST API |
| `netbox-worker` | the same image | the background jobs of the application |
| `postgres` | `postgres:18-alpine` | the database of the application |
| `redis` | `valkey:9.1-alpine` | the queue and the store of the background jobs |
| `redis-cache` | the same image | the cache of the application |

The images are pinned by their **immutable digest**, and a mutable tag
never reaches the Compose file:

```text
netbox   sha256:a521748a89c8966565bbf7832fd01caef2a122f46a21ccf7a7b7682dd3428839
postgres sha256:0115267ab5a509022df9319c77be365cef335adb71556c75f60f5360ee247e71
valkey   sha256:56729e68bdda139cbd3f6a2538683dc3523325fc5711ea1a379938f1b37893f0
```

### The versions and their compatibility

NetBox 4.7 requires PostgreSQL 15 or later, the extension `ltree` and a
Redis-compatible store of the version 6 or later. The deployed versions
are PostgreSQL 18.7, Valkey 9.1.4 and NetBox 4.7.5 in the packaging of
Docker 5.1.2, and the migrations of the application number 815.

### The known regression of the packaging 5.1.2

The release of the packaging 5.1.2 carries a reported regression of the
pool of the database: it answers with the status 500 and the message
`RecursionError` under a repeated load. The deployment therefore sets
`DB_POOL=False` for the web interface and for the worker, through the
supported mechanism of the environment of the application.

The setting is **effective** and not merely present: the verification
reads the value out of the running container and out of the effective
configuration of the application. The sustained API test of Gate 10
answers with the status 200 and with **no** occurrence of the status 500
and of `RecursionError`.

The vendor packages inside the running container are **not** patched.

### The publication on the loopback

The web interface is published on the loopback of the collector only:

```yaml
ports:
  - "127.0.0.1:18082:8080/tcp"
```

The address is named in full, and the address of the collector is
therefore never answered. The IPv6 address is **not** published: the
laboratory is an IPv4 network, and an unintended IPv6 listener would be
a listener that the firewall of the collector does not describe.

The PostgreSQL cluster and the two Valkey instances carry **no**
published port at all, and the verification proves that no listener of
the host answers on their port.

## The storage

All the persistent data of NetBox lives on the data disk of the
collector, and the preflight proves the identity of the filesystem
before anything is created:

```text
/srv/flow-data/netbox/
  postgres/        the cluster of PostgreSQL 18
  redis/           the queue of the background jobs
  redis-cache/     the cache of the application
  media/           the attachments of the objects
  reports/         the reports of the application
  scripts/         the scripts of the application
  config/          the configuration of the application
  backup-staging/  the staging of the backups
```

The identity of the filesystem is the UUID
`2d07393e-db98-4678-b976-21f76cf28bf4` and the mountpoint is
`/srv/flow-data`. The preflight refuses to continue when the UUID does
not match, when the mountpoint is absent or when the mountpoint is not
a mountpoint.

The data directory of PostgreSQL 18 follows the layout of the image:
`PGDATA=/var/lib/postgresql/18/docker` under the volume
`/var/lib/postgresql`. The whole tree of the volume therefore belongs
to the account of the image, `uid 70`, and the deployment proves that
ownership before the first start. A pre-existing directory of data with
unknown contents is **never** overwritten: the role refuses to continue
and reports it.

## The lifecycle

The stack of NetBox is owned by the unit `netbox-stack.service`:

```ini
RequiresMountsFor=/srv/flow-data
AssertPathIsMountPoint=/srv/flow-data
```

The unit checks the UUID of the filesystem with a **read-only**
preflight before it starts the Compose project, and it depends on
`docker.service`. The unit does **not** mark itself successful before
the containers are up: it waits for the health check of every container
of the project, and it fails when a container does not become healthy.

The command `docker compose down --volumes` is **forbidden** and does
not appear anywhere in the deployment. The stop of the unit removes the
containers of the project and **not** the volumes of the data.

## The security of the deployment

### The secrets

The secrets of the deployment live in the SOPS-encrypted file
`ansible/secrets/netbox-credentials.sops.yaml`. The file carries the
application key, the pepper of the API tokens, the credentials of
PostgreSQL, the credentials of the two Valkey instances, the credential
of the bootstrap administrator and the token of the integration.

The values are **stable** across the reruns: a rerun never rotates a
secret. The secret of the administrator is not reset by an ordinary
idempotent rerun.

Every operation that carries a secret uses `no_log: true`. The
password of the disposable container of the restore qualification is
passed through the **environment** and not through the command line of
the process, because the command line of a process is readable by every
account of the host.

### The identities

| Identity | Purpose | Rights |
| --- | --- | --- |
| the administrator | the operation of the laboratory | the rights of an administrator of NetBox |
| `akvorado-enrichment` | the enrichment of the analytics path | the reading of the prefixes and of their metadata, and **nothing else** |

The token of the integration is a token of the **version 2**:

```text
version:       2
write_enabled: false
```

The plaintext of the token is available only at its creation. It is
captured exactly once into the SOPS secret, and the role **reuses** it
on every rerun. The role never creates a second token, and it never
tries to set a predetermined plaintext through the API of NetBox 4.7.

The format of the header is the format of the version 2:

```http
Authorization: Bearer nbt_<key>.<plaintext>
```

### The negative controls

The deployment proves, and not only asserts:

- a request without a token is refused;
- a request with a wrong token is refused;
- the token of the integration reads the prefixes;
- the token of the integration is refused on `POST`, on `PATCH` and on
  `DELETE`;
- the token of the integration does not reach the objects that it is
  not allowed to read.

## The inventory of the laboratory

The inventory is created through the REST API of NetBox, with a lookup
before every creation. The objects are:

| Object | Model of NetBox |
| --- | --- |
| the site of the laboratory | `dcim.Site` |
| the hypervisor `pve` | `dcim.Device` |
| the cluster of Proxmox | `virtualization.Cluster` |
| the virtual machines 200 and 201 | `dcim.Device` **and** `virtualization.VirtualMachine` |
| the interfaces | `dcim.Interface`, attached to the **device** |
| the addresses | `ipam.IPAddress` |
| the prefix of the management | `ipam.Prefix`, scoped to the site |

NetBox 4.7 models a virtual machine as a `dcim.Device` **and** as a
`virtualization.VirtualMachine` that refers to that device, and the
interfaces belong to the device. The deployment therefore creates both
of them, and the verification proves that the number of the virtual
machines is 2 and that the number of the devices is 3.

The ownership contract is the following:

- the roles of this ACT create the objects above, and they **own** them;
- an object that exists and that carries a different attribute is
  **refused**, and the role reports the conflict;
- an object that is managed by hand is never overwritten.

A second run creates **no** duplicate, and the verification counts the
objects through an authenticated query of the API.

## The integration with the analytics path

The integration uses the **native** feature of Akvorado v2026.10.1,
`networks.network-sources`. No synchronisation service is installed and
no data is copied between the two systems.

### The dedicated network

The integration uses a dedicated Docker network, named
`netbox-akvorado`, and it carries **exactly two** containers:

```text
netbox-akvorado
  netbox-netbox-1               the web interface of NetBox
  akvorado-akvorado-outlet-1    the outlet of the analytics path
```

The PostgreSQL cluster, the two Valkey instances and the whole of the
project of the analytics path are **not** on that network. A compromise
of the outlet would therefore not give access to the database of
NetBox.

The attachment is declared in the Compose files of the two projects and
it is **not** applied by hand. A manual attachment is a property of the
running container, and it is lost as soon as the Compose project
recreates the container.

### The source of the networks

The configuration of the outlet declares the source under the name
`netbox`:

```yaml
networks:
  network-sources:
    netbox:
      url: "http://netbox:8080/api/ipam/prefixes/?limit=500"
      interval: 10m
      pagination: link-next
      headers:
        Authorization: "Bearer <the token of the integration>"
        Accept: "application/json"
      transform: |
        .results[] |
        {
          prefix: .prefix,
          name: (.description // .prefix),
          role: (.role.name // ""),
          tenant: (.tenant.name // ""),
          site: (if .scope_type == "dcim.site" then (.scope.name // "") else "" end)
        }
```

Two facts of the release are observed and are therefore **not** guessed:

- the release selects the type of the source by its **name**. A key
  `type` is **not** a valid key, and the configuration with that key is
  refused with the message
  `invalid key "Networks.NetworkSources[netbox].type"`.
- the scope of a prefix of NetBox 4.7 is a **generic** relation, and the
  transformation therefore reads the scope only when the API answers
  that the scope is a site. A prefix that is scoped to another object is
  not misclassified as a site.

The token is written into the rendered configuration of the outlet, which
lives on the guest and **never** enters the repository.

### The precedence

The static definition of the management network and the remote source
**coexist**. The static definition has the precedence for the prefix
that it declares, and the source supplies every other prefix. The
enrichment of the observed rows carries the name `lab-internal` and the
role `internal`, which are the values of the static definition.

### The interruption of the analytics path

The outlet reads its configuration **once**, at the start of the
process. The deployment of the source therefore restarts the analytics
path through its lifecycle unit, and it records the identities of the
containers before and after the change.

The unit of the analytics path stops the project with
`docker compose down`, and the containers of the project are therefore
replaced by the restart. The invariant that the integration protects is
that the collection path **serves** after the change, and not that the
identifiers of the containers survive it. The role proves the health of
the four containers of the collection path, and it proves that the hash
of their configuration is unchanged.

### The tolerance of an outage

The outage is injected by stopping the **web interface** of NetBox
through its authoritative lifecycle mechanism. The inlet, the Kafka, the
ClickHouse and the archive of the laboratory keep serving, and the
outlet reports the failure of the source with the message of the
release:

```text
unable to fetch data source
```

The recovery restores the web interface through the lifecycle unit of
the stack of NetBox, and the source refreshes itself without any
intervention on the database.
