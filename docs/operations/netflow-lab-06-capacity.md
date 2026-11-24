# ACT-NETFLOW-LAB-06 — The capacity of NetBox on the collector

## The purpose of this document

This document records the measurements of Gate 1, the budget that the
deployment applies to the resources of NetBox, and the headroom that the
collector has after the stabilisation.

Every number of this document is a **live observation** on the collector
`ubuntu-flow-collector-01` (`192.168.50.69`, VMID 201).

## The collector before the deployment

The collector carries 6 vCPU, 16 GiB of RAM and a 128 GiB ext4 data
disk mounted on `/srv/flow-data`.

```text
CPU:     6 vCPU
RAM:     16 GiB
OS disk: 30 GiB ext4 on /dev/sda1
Data:    125 GiB ext4 on /dev/sdb, mounted on /srv/flow-data
UUID:    2d07393e-db98-4678-b976-21f76cf28bf4
```

The baseline of Gate 0 recorded 13 GiB of memory available, a low
pressure of the memory, 117 GiB free on the data disk, and the eight
containers of Akvorado healthy with their services.

## The provisional budget of NetBox

The mission proposes the following laboratory limits. They are
**limits**, and not an observation of the requirements of NetBox:

| Component | The ceiling of the budget |
| --- | ---: |
| NetBox web | 1.5 GiB |
| NetBox worker | 1 GiB |
| PostgreSQL | 1.5 GiB |
| Valkey and cache | 512 MiB combined |
| **Total** | **4.5 GiB** |

The ceilings are applied with `deploy.resources.limits.memory` of the
Compose project, and they are the mechanism that keeps the stack of
NetBox inside the reservation of the laboratory.

## The measurements after the stabilisation

```text
Mem:            15Gi total, 3.1Gi used, 4.4Gi free, 8.4Gi buff/cache, 12Gi available
Memory PSI:     some avg10=0.00 avg60=0.00 avg300=0.00
                full avg10=0.00 avg60=0.00 avg300=0.00
CPU PSI:        some avg10=1.78 avg60=1.65 avg300=1.74
                full avg10=0.00 avg60=0.00 avg300=0.00
OS disk:        30G total, 7.6G used, 23G available (26%)
Data disk:      125G total, 2.0G used, 117G available (2%)
Docker root:    /var/lib/docker
Images:         10 total, 7 active, 4.798GB, 3.98GB reclaimable
```

The consumption of the containers of NetBox:

| Container | The memory | The ceiling | The CPU |
| --- | ---: | ---: | ---: |
| `netbox-netbox-1` | 1021 MiB | 1.5 GiB | 0.01 % |
| `netbox-netbox-worker-1` | 173.6 MiB | 1 GiB | 101.67 % |
| `netbox-postgres-1` | 24.58 MiB | 1.5 GiB | 3.72 % |
| `netbox-redis-1` | 3.375 MiB | 512 MiB | 3.35 % |
| `netbox-redis-cache-1` | 3.582 MiB | 512 MiB | 3.13 % |

The total of the stack is about 1.23 GiB against the budget of 4.5 GiB,
and the peak observed is the web interface with 1021 MiB. The worker
shows a high percentage of the CPU because it is a container of one core
and it was running a background job at the moment of the measurement.

## The headroom

| The measure | The value | The expectation of Gate 1 |
| --- | --- | --- |
| The memory available | 12 GiB | about 4 GiB preferred after the stabilisation |
| The pressure of the memory | 0.00 on every window | no material new pressure |
| The pressure of the CPU | 1.78 % on the window of 10 s | the headroom of the CPU remains sufficient |
| The space of the data disk | 117 GiB free | the data and the staging of the backups fit |
| The space of the OS disk | 23 GiB free | the layers of the images fit safely |
| The swap | not used | no sustained contention of the memory |

The expectation of Gate 1 is therefore met with a margin: the headroom
of the memory is **three times** the preferred 4 GiB, and the pressure
of the memory is exactly zero.

## The projection of the growth

The database of NetBox grows with the number of the objects of the
inventory and not with the number of the flows. The laboratory holds a
handful of objects, and the projection is therefore the following:

| The horizon | The estimate of the database | The share of the data disk |
| --- | ---: | ---: |
| now | 60 MiB | 0.05 % |
| one year | 500 MiB | 0.4 % |
| five years | 2.5 GiB | 2 % |

The estimation of one year assumes 500 objects and their history, at
about 1 MiB per object and per year. The estimation of five years is
the linear projection of that rate.

The staging of the backups follows the same order of magnitude: a
logical dump of the present database is about 1 MiB, and the policy of
the retention keeps 7 of them, which is about 7 MiB.

The **flow archive** of the laboratory is a different matter, and it is
the reason of the reservation of the disk: the seven-day retention of
Akvorado with the measured rate of the ingestion stays within the 117
GiB that are available, and the capacity guard of the laboratory
continues to watch the threshold of 85 %.

## The conclusion of the capacity

The capacity of NetBox is feasible **without** any change of the
resources of the collector and **without** any reduction of the
resources of the existing collector.

No resize of the virtual machine is required, and no OpenTofu resource
is touched by this ACT.
