# ACT-NETFLOW-LAB-06 — The provenance of the enrichment

## The purpose of this document

This document records the mechanism by which the qualification proves
that the **remote source** of the networks of NetBox really reached the
rows of ClickHouse, and it records the defects of the datagram of the
provenance that the repair of this ACT corrected.

## The proof of the provenance

The name `lab-internal` is declared in the **static** configuration of
the outlet of Akvorado, and the static definition has the precedence
over the remote source. An assertion that observes that name in
ClickHouse therefore proves nothing: it would pass even if the source
of NetBox supplied nothing at all.

The provenance is therefore proven with a prefix that exists **only** in
NetBox. The prefix is a documentation range, it is never routed, and it
is the only object that carries a name and a role that the static
configuration does not carry.

```text
The prefix:        198.51.100.0/24
The name:          netbox-provenance
The role:          provenance
```

A documentation range never carries traffic on its own, and the
qualification therefore **generates** the flow that carries the
provenance. The program `netbox_provenance_flow` emits a real NetFlow v9
datagram and the program `netbox_provenance_send` puts it on the wire.

## The datagram of the provenance

The datagram is a datagram of RFC 3954, and the repair of this ACT
corrected two independent encoding errors of it.

### The Template FlowSet carries the descriptors, and not the values

A Template Record carries the pairs of the **identifier** of a field and
of the **length** of its value. The values belong exclusively to the
Data FlowSet.

The program used to append the value of every field to the record of
the template. The Template FlowSet was therefore 69 bytes long, where
the declaration of the seven fields of the previous revision occupies
36 bytes, header included. A parser that follows the specification read
the first descriptor correctly and then read the bytes of the source
address as the identifier of the next field: the template could not
describe the record at all.

```python
template_record = struct.pack(">HH", TEMPLATE_ID, len(fields))
for identifier, value in fields:
    template_record += struct.pack(">HH", identifier, len(value))
```

### The Data FlowSet carries the values, and not the identifier of the template

A Data Record carries the **values** of the fields that its template
declares. The FlowSet that carries the record already declares the
template.

The program used to repeat the identifier of the template at the
beginning of the record, and the erroneous `01 00` shifted every field
that followed it by two bytes: the address of the source was read as
`1.0.198.51`.

```python
record = b"".join(value for _, value in fields)
```

### The FlowSets are aligned on four bytes

The section 3.3.1 of RFC 3954 recommends that the FlowSets of an
export packet be aligned on a four-byte boundary, and the length that
the header of a FlowSet declares **includes** the padding that aligns
it. The padding is therefore inside the length and not after it: a
collector that reads the FlowSets one after the other would read the
padding as the beginning of the next FlowSet.

### The switched times come from the clock of the exporter

RFC 3954 defines `FIRST_SWITCHED` and `LAST_SWITCHED` as the
milliseconds of the **uptime of the exporter**, and not as the moments
of the epoch. The three fields of the datagram therefore come from the
same clock, and a collector that decodes the switched times never sees a
flow that ends before it begins.

| The field | The value |
| --- | --- |
| `sysUpTime` | the uptime of the exporter, in milliseconds |
| `FIRST_SWITCHED` | the beginning of the flow, in the uptime |
| `LAST_SWITCHED` | the end of the flow, in the uptime |

The uptime is a **bounded** constant of the program and not the epoch
of 1970. The revision that preceded this one derived the uptime from
the moment of the export, and a flow that began at the first
millisecond of the uptime and ended at the last described a flow of
about 1.89 days: a fixture of a provenance cannot claim such a
duration.

The counter of the uptime is **32 bits** wide, and the two switched
times are reduced before they are compared with it. The three fields
therefore agree on the **wire**, and the relationship between them is
validated on the values that a collector really reads.

## The eligibility of the flow

The **collector** resolves the metadata of an exporter with the
**address** that it observed for the flow. The static metadata of the
outlet declares one exporter per /32, and the resolution is a lookup of
the **longest** prefix that matches the address: an address that the
static metadata does not declare resolves to **no** exporter, and the
outlet refuses the flow under the error `metadata missing`.

The **enricher** of the outlet then refuses a flow under three
conditions, and the fixture therefore has to satisfy the three of them.

| The condition | The refusal of the outlet | The correction |
| --- | --- | --- |
| `InIf` and `OutIf` are both zero | `input and output interfaces missing` | the record carries `INPUT_SNMP` (10) and `OUTPUT_SNMP` (14) |
| the rate of the sampling is zero | `sampling rate missing` | the record carries `SAMPLING_INTERVAL` (34) |
| the exporter is unknown | `metadata missing` | the socket binds to the address of a declared exporter |

The laboratory declares **no** `default-sampling-rate`, and the rate is
therefore mandatory in every flow that the outlet accepts.

The indexes are the ones of the interface `eth0` of the collector
guest, and the static metadata of the outlet declares them for the
exporter `ubuntu-flow-collector-01`. The socket binds to the address of
that exporter, and the datagram therefore names an exporter that the
outlet knows.

The **negative control** of the qualification is the flow whose two
indexes are zero. The generator defaults them to zero, and the
qualification declares them explicitly: the control therefore proves
that the default is the refused one.

## The identity of the exporter at the collector

The **binding** of the socket of the sender proves the identity of the
exporter **at the sender**, and it does **not** guarantee that the
collector sees that address.

The datagram leaves the loopback of the guest towards the listener of
the inlet, and the listener is reached through the **published** port of
the container of the inlet. The daemon of Docker forwards that datagram,
and the forwarding is a **NAT** in some configurations: the proxy of the
userland of Docker, and the paths of the firewall of the daemon, replace
the source address of the datagram with the address of the gateway of the
bridge. The upstream issue 2431 of the release documents exactly this:
with the daemon 29.5.0 of Docker, the inlet of Akvorado saw the **bridge
gateway** instead of the exporter, and the outlet tried to resolve the
metadata of that address.

A qualification that observes the datagram at a receiver of the test
therefore observes the identity of the exporter **at the sender**, and it
proves nothing about the identity that the **collector** resolved.

The qualification observes the identity of the exporter **at the
collector**. The archive of the release carries that identity in the
column `ExporterAddress`, which is the address that the collector
resolved for the flow, and in the column `ExporterName`, which is the
name that the static metadata of the outlet attached to that address.
The two columns are read **in the same query** as the enrichment, and
they are read for the **same rows**.

```text
The observation:  ExporterAddress and ExporterName, of the same rows
The acceptance:   only the intended address and the intended name
```

The **name** is not invented by the qualification. The declaration of the
outlet is the authority on the names of the exporters, and the
declaration lives on the guest: the qualification reads it and it
resolves the name of the exporter whose address is the address of the
fixture.

The **counterexample** of the acceptance reproduces the defect of the
review: the declaration of the outlet is unchanged, the socket still
binds to the address of the fixture, and the **collector** resolves the
gateway of the bridge for the flow. The qualification **refuses** that
run.

### The address and the name are read in **one** row

The revision that preceded this one searched the **whole** output for
the address and for the name, and the two searches were **separate**:

```text
- rows.stdout is search(expected_address)
- rows.stdout is search(expected_exporter_name)
```

Two rows that carry the address and the name **separately** therefore
satisfied both searches, and neither of the two rows carried the pair
that the qualification is about:

| Row | ExporterAddress | ExporterName               |
| --- | --------------- | -------------------------- |
| 1   | `172.18.0.1`    | `ubuntu-flow-collector-01` |
| 2   | `192.168.50.69` | `wrong-exporter`           |

The address was also compared as a **string** whose dots are **not**
escaped, and the comparison therefore accepted an address whose dots
are arbitrary characters: `192x168x50x69` satisfied the search of
`192.168.50.69`.

The **address** is compared **inside** the query, and the comparison is
**typed**. The column `ExporterAddress` carries the type
`LowCardinality(IPv6)`, and the query therefore compares it with the
function `toIPv6`:

```sql
AND ExporterAddress = toIPv6('192.168.50.69')
```

The comparison is between two **addresses** and not between two
**spellings**, and it is therefore **exact**: an address that differs in
a single bit is a different address, and the row that carries it is
refused.

The **name** is compared **in the same row** with the address, and the
comparison is **exact**: the query asks for the rows that carry the
**whole** of the predicate, and a row that carries the address and
another name is not one of them.

```text
The counterexamples:
  a valid address with a wrong name
  a valid name with a wrong address
  the address in one row and the name in another
  the enrichment in one row and the identity in another
```

Each of them is refused.

### The name and the role are read in **one** row

The revision that preceded this one searched the **whole** output for
the name of the provenance and for its role:

```text
- rows.stdout is search(provenance_name)
- rows.stdout is search(provenance_role)
```

The two searches were **vacuous**. The name of the provenance is
`netbox-provenance` and its role is `provenance`, and the role is
therefore a **substring** of the name: the search for the role was
satisfied by the **name** of the row.

```text
SrcNetName: netbox-provenance
SrcNetRole: UNCLASSIFIED

The search for the role:  TRUE   (it matched the name)
The pair in one row:      FALSE
```

The name of the prefix and the role of the prefix are **two separate**
declarations of NetBox, and the qualification proves the two of them.

The pair is compared **in one row**, and the comparison is **exact**: the
query asks for the rows whose source carries the name **and** the role,
or whose destination carries the two of them.

```text
The counterexample:  the right name with the wrong role
```

It is refused.

### The rows are not **parsed** in the templates of Ansible

The revision that preceded this one **parsed** the answer of the query
into its rows and into the columns of every row, and it read the columns
**by their index**. The parsing required the separators of the rows and
of the columns, and a truncated row and a row of another layout broke
it.

The predicate is evaluated by the **database** now, and the
qualification reads a **count**. The parsing, the separators, the
positional indexes and the filters of the templates are therefore gone.

### The predicate is evaluated by the **database**

The revision that preceded this one evaluated the qualification in
**Jinja**, in two **separate** existential assertions over **different**
subsets of the answer:

```text
- some row carries the enrichment
- some row carries the identity of the exporter
```

The invariant is:

```text
exists r: E(r) and I(r)
```

and the two assertions prove:

```text
(exists r: E(r)) and (exists r: I(r))
```

The two expressions are **not** equivalent, and the difference is
observable:

| Column          | Row A             | Row B             |
| --------------- | ----------------- | ----------------- |
| SrcNetName      | netbox-provenance | netbox-provenance |
| SrcNetRole      | provenance        | UNCLASSIFIED      |
| ExporterAddress | Correct           | Correct           |
| ExporterName    | wrong-exporter    | Correct           |

| Assertion                         | Result               |
| --------------------------------- | -------------------- |
| Expected enrichment exists        | TRUE — Row A         |
| Expected exporter identity exists | TRUE — Row B         |
| Both belong to the same flow row  | **FALSE**            |
| Overall qualification             | **PASS — incorrect** |

The predicate is therefore **moved into the query**, and the query asks
for the **count** of the rows that satisfy the **whole** of it:

```sql
SELECT count() FROM flows
WHERE TimeReceived >= toDateTime('<since>', 'UTC')
  AND SrcPort = <source_port>
  AND DstPort = <destination_port>
  AND ExporterAddress = toIPv6('<expected_address>')
  AND ExporterName = '<expected_exporter>'
  AND (
    (
      SrcNetName = 'netbox-provenance'
      AND SrcNetRole = 'provenance'
    )
    OR
    (
      DstNetName = 'netbox-provenance'
      AND DstNetRole = 'provenance'
    )
  )
```

The qualification qualifies only when the query **succeeded** and the
count is **positive**. A separate **diagnostic** query returns the rows
that the archive really carries, and it explains a failure to the
operator.

ClickHouse is the engine that evaluates predicates over structured rows,
and the qualification no longer implements a relational algebra in the
templates of Ansible.

### The discriminator is **specific to the phase**

The laboratory qualifies **two** phases with two synthetic flows: the
flow of the **provenance** and the flow of the **outage**. The two
flows are generated during the **same** run of the preflight, and the
identifier of the run is therefore the **same** for the two of them.

The revision that preceded this one derived the port of the source of
the flow of the outage from the identifier of the run **alone**, exactly
as the qualification of the provenance derives it. The two flows
therefore carried the **same** port of the source **by construction**,
and not merely by the collision of a checksum.

```text
The flow of the provenance:  hash(run_id + ":provenance")
The flow of the outage:      hash(run_id + ":outage")
```

The two derivations are independent by construction, and the two flows
carry two **different** pairs of ports. The role **asserts** the
difference of the two **tuples**, and a collision would be refused
before a single datagram was sent.

```text
The source port:      (md5(run_id + ":phase") % 49152) + 1024
The destination port: (sha1(run_id + ":phase") % 49152) + 1024
```

The query of the proof of the continuity reads **both** ports and the
**endpoints** of the flow:

```sql
SELECT count() FROM flows
WHERE SrcPort = <the port of the source of the outage>
  AND DstPort = <the port of the destination of the outage>
  AND SrcAddr = toIPv6('<the address of the provenance>')
  AND DstAddr = toIPv6('<the address of the collector>')
  AND ExporterAddress = toIPv6('<the address of the exporter>')
  AND TimeReceived >= toDateTime('<the moment of the outage>', 'UTC')
```

### The ambient traffic is **informational**

The count of the rows that the archive received **after** the moment of
the outage is **informational**, and it is **not** a criterion of the
qualification.

The revision that preceded this one made it a criterion: the polling
waited for a row that was not **the flow of the outage**, and the
assertion demanded that the count was not null. A quiet laboratory would
then fail the qualification **before** the synthetic traffic generator
had a chance to prove the very condition that the qualification exists
for.

```text
The ambient traffic:  a consequence of a working pipeline, never its proof
The proof:            the flow of the outage, and the flow is causal
```

## The columns of the query

The archive of the release carries the column of the moment of the
reception under the name **`TimeReceived`**, and it carries the port of
the source under the name **`SrcPort`**. The query of the rows uses
the two names, and it verifies them against the schema of the archive
before it reads a row.

The revision that preceded this one read a column named `Timestamp`,
which the archive does not carry, and it discovered the column of the
port with the pattern `LIKE '%SrcPort%'`. A pattern accepts a column
whose name merely **contains** the pattern, and a query that reads the
wrong column proves nothing. The verification is therefore by the
**exact** name.

The query **polls** for the row with a bounded number of attempts. The
ingestion of the analytics path is asynchronous, and a query that runs
immediately after the send observes no row. A **failure** of the query
is reported apart from a **missing** row: the two have different
causes, and a reader that confuses them reads a broken query as an
ingestion that never happened.

## The discriminator of the qualification

The identifier of the run is recorded, but it is **not** part of the
flow. A qualification that filtered the rows on the name of the prefix
and on the moment of the qualification alone therefore accepted the
rows of another qualification that ran in the same second.

The **port of the source** of the flow is the discriminator. It is
encoded in every flow that the qualification generates, it is derived
from the identifier of the run, and the query of the rows asks for it.

```text
The derivation:  (md5(run_id + ":provenance") % 49152) + 1024
The range:       1024 to 50175
```

The reduction of a checksum to 49 152 values **permits collisions**:
two different runs share the port with a probability of about one in
49 152. A single port is therefore a **probabilistic** discriminator
and never a proof of the uniqueness of a run.

The qualification therefore combines **two** independent derivations,
and the rows that it accepts carry the two of them: the **port of the
source** and the **port of the destination**. The two derivations use
different digests of the identifier of the run, and the probability that
two runs share the two ports is the product of the two probabilities.

```text
The source port:      (md5(run_id + ":provenance") % 49152) + 1024
The destination port: (sha1(run_id + ":provenance") % 49152) + 1024
```

The **phase** is part of the derivation, and the section on the
discriminator of the outage explains why.

The two ports are also the columns that the archive of the release
really carries, `SrcPort` and `DstPort`. The archive carries no column
for the observation domain and no column for the sequence number of the
exporter, and a discriminator that the archive does not carry could
never be read back.

The names of the columns are **verified** against the schema of the
archive, and the verification is by the **exact** name. The discovery
**fails** when the release carries neither column, and the
qualification therefore never accepts a row that it did not prove.

## The clock of the guest

The moment of the qualification is read from the **live clock of the
guest**, with the module `command`. The lookup `pipe` runs on the
**controller**, and the controller and the guest are two machines with
two clocks: a bound that the controller read is not the bound of the
rows that the guest wrote, and the qualification would accept the rows
of the interval that separates the two clocks.

## The recovery of an outage

The recovery is **armed before** the stop of the container of the web
interface, and it is **reconciled on the observed state** of the
container.

The stop of the container can fail **after** it stopped the container:
the daemon of Docker answers with an error when the container is already
stopping, and a stop that was interrupted leaves the container stopped
and the command failed. A fact that was written only after a
**successful** stop therefore never reached the `always` block in that
case, and the recovery was skipped: the qualification left the web
interface of NetBox stopped.

```text
The arming:      before the stop
The decision:    the observed state of the container
The proof:       the API of NetBox and the state of the container
```

### The outage is observed, and not only attempted

The stop of the container can also fail **without** stopping it: the
daemon of Docker answers with an error and the container keeps running.
The qualification recorded the injection unconditionally in that case,
and it reported a **success** for a run in which NetBox never stopped:
the log of the outlet carried an earlier message about the unreachable
source within the window of thirty minutes, the count of the rows was
unchanged, and the `always` block skipped the recovery, the observation
of the API and the final assertion.

The qualification therefore reads the **state of the container**
immediately after the stop, and it **asserts** that the outage really
happened. The assertion runs **before** the observation of the
degradation, and the observation is never reached when the outage did
not happen.

The **final** state of NetBox is verified **whatever** happened. The
observation of the API and the final assertion are not tied to the
condition of the recovery: a container that runs must not skip the
verification of the final state.

```text
The state after the stop:  read immediately, and asserted
The final state:           verified whatever happened
```

### The certification of the outage is strict

The certification is **strict**: the inspection of the container must have
**succeeded**, and the state it read must be a **terminal** one.

```text
The invariant:  rc == 0 and the state in ['exited', 'dead']
```

The revision that preceded this one compared the state with `running` and
accepted everything else, and the inspection was declared with
`failed_when: false`. An inspection that **failed** therefore carried an
**empty** output, the empty output was different from `running`, and the
assertion **passed**: the qualification certified an outage of NetBox that
it had never observed. A container in the state `restarting`, in the state
`created` or in a state that the laboratory does not know was certified in
the same way, and none of them establishes a **completed** stop.

The **counterexample** of the acceptance reproduces the defect: the
inspection of the container fails while the container keeps running, and
the qualification **refuses** the run.

### The scope of the outage and the continuity of the ingestion

The outage test interrupts **only** the container of the outlet. The
revision that preceded this one restarted the **unit** of the analytics
path, and that unit owns the lifecycle of the **whole** Compose project:
the restart replaced the inlet, the Kafka and the ClickHouse. A test that
intends to demonstrate that an outage of NetBox does not disturb the
ingestion cannot restart the very path whose continuity it measures: the
interruption that it caused was indistinguishable from the interruption
that it observed.

The criterion of the continuity is a count of the rows that the archive
received **after** the moment of the outage, and the criterion is that
this count is **not null**. The revision that preceded this one compared
the count of all the rows before the outage with the count of all the rows
during the outage, with a tolerance of a thousand rows: the tolerance was
larger than the number of rows that the laboratory writes in the minutes
of the outage, and the comparison therefore **permitted zero new row**.

```text
The criterion:  the rows written after the moment of the outage, and not null
```

### The classification of the polling

The polling of the rows stops at once when the query **fails**, and it
retries only on a query that **succeeded** and that found **nothing**.

The engine of Ansible retries a task while the condition of `until` is
false, and it stops the retries as soon as the condition is true. The
condition therefore expresses the **end** of the polling and not the
**success** of the query:

```text
The condition:  rc != 0 or the output is not empty
```

The revision that preceded this one used `rc == 0 and the output is not
empty`, and a query that **failed** therefore exhausted the whole bound
of the polling before the task failed: the failure of the query was
reported as a **timeout** of the ingestion, and the two assertions that
follow could never distinguish a broken query from a missing row.

### The polling of the outage counts the **number** of the rows

The query of the **proof of the continuity** is a `SELECT count()`, and
a successful `count()` always answers **one** row, even when the count
is **zero**. The condition that measured the **length** of the answer
was therefore **true at once**:

```text
rc=0, stdout="0"   ->  until=True  ->  attempts=1
```

The promised bounded polling never waited for the ingestion at all: a
ClickHouse that reported **zero** row ended the polling immediately, and
the qualification then failed on the **assertion** that the count is
not null, on a **race** and not on a defect.

The condition therefore reads the count as a **number**:

```text
The condition:  rc != 0 or (stdout | trim | int) > 0
```

The sequence `0 -> 0 -> 3` therefore needs **three** attempts, and an
error of the query ends the polling at **one** attempt.

The count of the **ambient** rows is **not** polled at all any more:
the count is a **diagnostic**, and a diagnostic never waits for
anything.

### The boundary of the log of the outlet

A **restart** of the container does **not** establish a new boundary of
the history of the log: the daemon of Docker keeps the log of the
container across the restarts.

The revision that preceded this one searched the log with the bound
`--since 30m`, a **window of thirty minutes**. An earlier message of
an earlier run of the laboratory falls inside that window, and the
qualification therefore certified an outage that it had **not**
provoked.

The boundary is therefore the moment at which the container **started**,
and the moment is read from the daemon of Docker **after** the restart.
The daemon of Docker answers the field `StartedAt` of the state of the
container, and it accepts that very moment as the argument of `--since`:

```text
The boundary:  docker inspect --format '{{.State.StartedAt}}' <outlet>
The reading:   docker logs --since <the boundary> <outlet>
```

A boundary that could not be **read** would bound the log with nothing,
and the search of the log would cover the whole of its history: the
very defect that this correction removes. The boundary is therefore
**asserted** before the log is read.

```text
The counterexample:  the log carries only an earlier message
```

It is refused.

### The continuity of the ingestion is **causal**

The count of all the rows is **not** a complete proof of the continuity.
The count reads the rows that the archive received **after** the moment
of the outage, and a row that the ingestion had **already queued**
before the outage and that the archive wrote **after** it satisfies the
count: the inlet had stopped receiving, and the criterion passed.

The proof is therefore **causal**: the qualification **generates** a
flow **while** NetBox is stopped, and the archive has to carry the row
of that flow. The flow is **uniquely identifiable**: the discriminator
is the **pair of the ports**, and the pair is **specific to the phase**
of the outage.

The revision that preceded this one derived the **port of the source**
from the identifier of the run **alone**, exactly as the qualification
of the provenance derives it. The two flows carried the **same** port
of the source **by construction**, and a row of the flow of the
provenance satisfied the proof of the continuity.

The generator and the sender are the **real** programs of the
deployment: the qualification of the provenance already installs them,
and no new subsystem is necessary.

```text
The query:  SELECT count() FROM flows
            WHERE SrcPort = <the port of the source of the outage>
            AND DstPort = <the port of the destination of the outage>
            AND SrcAddr = toIPv6('<the address of the provenance>')
            AND DstAddr = toIPv6('<the address of the collector>')
            AND ExporterAddress = toIPv6('<the address of the exporter>')
            AND TimeReceived >= <the moment of the outage>
```

The proof is read **before** the recovery: the recovery is the act of
the playbook, and it runs in the `always` block of the play. The proof
therefore never certifies a continuity that the recovery itself
produced.

```text
The counterexamples:
  the archive received no row of the flow of the outage
  the archive received a row of the flow of the provenance
```

Each of them is refused: the row of the provenance carries the pair of
the ports of the **phase** of the provenance, and the pair of the phase
of the outage is **different**.

## The qualification of the repair

The acceptance of the file of the provenance runs the **real** file of
the role through the engine of Ansible, and it sends the **real**
datagram on a **real** UDP socket. The datagram that arrives is decoded
with the **independent** decoder of RFC 3954, and the acceptance
therefore observes the decoded **values** and not only the identifiers
of the FlowSets.

The decoder of the previous revision was written the way the broken
generator was written: it skipped the bytes of a value in the template
record, and it read an identifier of the template at the beginning of
the data record. It therefore accepted the two defects that it was
supposed to refuse.

## The temporary file of the datagram

The **generation** and the **transmission** of the datagram are in the
**same** protected block, and the removal of the file is in its
`always` block. The revision that preceded this one generated the
datagram **before** the block, and a generation that failed therefore
never reached the removal: the file of the datagram was left behind on
the disk of the guest, and the file of the next qualification was not
the file that this one wrote.

## The identity of the outlet

The role reads the **effective identity** of the container of the
outlet and it **asserts** it against the identity that the deployment
declares, the account `nonroot`, uid 65532. The revision that preceded
this one collected the identity and never compared it: a container that
ran as **root** would have answered the probe of the access with a
success, and the role would have reported a proof of the effective
access of the rendered configuration while the file was readable by
**everybody**.

## The gate of the repair

The gate of the repair of the sixth ACT records what the repair proved
and what it did **not** prove. The gate is **authoritative** only for
the candidate tree that it names.

```text
ACT=ACT-NETFLOW-LAB-06-REPAIR-06
REVIEW=CORRECTIONS_REQUIRED

PREVIOUS_FINDINGS=SUBSTANTIALLY_ADDRESSED
NEW_P0=0
NEW_P2=0

COMBINED_PROVENANCE=PROVEN
PHASE_SPECIFIC_DISCRIMINATOR=PROVEN
INFORMATIONAL_AMBIENT_TRAFFIC=PROVEN

LIVE_DEPLOYMENT=NOT_EXECUTED
OFF_HOST_DURABILITY=NOT_PROVEN

VERDICT=HALT_DEPLOYMENT
NEXT=ACT-NETFLOW-LAB-06-REPAIR-07
```

### The three negative controls

Every control that decides is **executed** against a **simulated**
guest, and every one of them carries its counterexample.

| Fixture                                                             | Expected | Result |
| ------------------------------------------------------------------- | -------- | ------ |
| Correct enrichment and correct exporter on **different** rows        | REJECT   | REJECT |
| The healthy flow arrives, the outage flow does **not**               | REJECT   | REJECT |
| **No** ambient traffic, the synthetic outage flow arrives correctly  | ACCEPT   | ACCEPT |

The first fixture is the counterexample of the review:

```text
| Column          | Row A             | Row B             |
| --------------- | ----------------- | ----------------- |
| SrcNetName      | netbox-provenance | netbox-provenance |
| SrcNetRole      | provenance        | UNCLASSIFIED      |
| ExporterAddress | Correct           | Correct           |
| ExporterName    | wrong-exporter    | Correct           |
```

The qualification reads **one** predicate, and the predicate is
evaluated by the **database**. The two existential assertions over two
**different** subsets of the answer are therefore gone.

### The state of the candidate tree

```text
The candidate tree:  every file of the repair is tracked
The unit suite:      1076 tests, 25 baseline failures
The acceptances:     both EXECUTED, both PASS
The linter:          0 failure(s), 0 warning(s) on 30 files
```

The twenty-five failures are **baseline**: they fail on the tree that
precedes the repair, and they concern the console of the laboratory and
the resolution of the variables of the roles of PolyStrata. The repair
adds **no** failure.

## The housekeeping of the review

The review of this ACT accepted the three architectural corrections and
asked for three **housekeeping** items before the live deployment.

### The secret of the outlet is never logged

The declaration of the outlet of the analytics path carries the **Bearer
token** of the service identity of NetBox: the template
`outlet-netbox.yaml.j2` writes the header of the source of NetBox into
it, and the file is rendered on the guest with the mode that only the
owner may read.

The answer of a `slurp` is the **base64** of the file, and the verbose
output of Ansible prints the answer of every task. The two readers of
the declaration therefore declare `no_log`:

```text
The reader of the qualification:  no_log: true
The reader of the configuration:   no_log: true
```

The file `configure.yml` reads **the same** declaration, and the file
carries the same token. A reader that is quiet in one file and loud in
the other one exposes the secret through the other one.

The control is **executed** against the engine of Ansible: the
acceptance runs a verbose play against a declaration that carries a
token of its own, and it observes that the answer of the reader is
`censored` when the task declares `no_log` and that the base64 of the
token reaches the output when it does not. The counterexample is
therefore not vacuous.

### The patch of the candidate is hygienic

The candidate failed `git diff --cached --check`, because three files
carried an extra blank line at the end of the file. The three files are
the shim of ClickHouse, the runner of the outage and this document.

The removal of the blank line must not turn the shim of ClickHouse into
a plain file: the shim is installed on the `PATH` of the acceptance,
and the **mode** of the file is therefore part of the patch.

### The evidence of the digest is bound to the tree

The digest that LEAMAS reads is the file `.factory/gate-summary.json`,
and the digest is **authoritative** only for the tree that it names. The
summary therefore carries the pair of the revisions that bind it:

```text
The base of the candidate:  the commit that the candidate builds upon
The revision of the tree:    the content of the candidate
```

The summary is **part** of the candidate, and the summary names the
state of the candidate: the binding would therefore never converge if
the summary named the commit that carries it, because the writing of
the summary changes that commit. The summary names therefore the
**parent** of the commit that carries it, and the parent is stable
under the writing of the summary and under the amendment of the
candidate.

The revision of the tree is computed with a **temporary** index that
carries the candidate **without** the summary, for the same reason:
the tree cannot contain the summary that names it.

The binding **converges**: three successive writings of the summary and
three successive amendments of the candidate named the same base and
the same tree.

The patch of the candidate is checked with the diff of the candidate
**commit** against its base, and not with the diff of the index against
the head: a candidate that is already committed has an index that
changes nothing, and the check of the staged patch would therefore
prove nothing about the patch of the candidate.

The script `scripts/make_gate_summary.py` writes the summary, and it
**refuses** to write anything when the candidate carries a whitespace
error: the patch of the candidate is part of the evidence of the gate.

## The gate of the review

```text
ACT=ACT-NETFLOW-LAB-06-REPAIR-06
REVIEW=GO_LOCAL

PREVIOUS_P0_CLOSED=2/2
PREVIOUS_P2_CLOSED=1/1
NEW_P0=0
HOUSEKEEPING_P1=1
HOUSEKEEPING_P2=2

SECRET_LOGGING=PROVEN
PATCH_HYGIENE=PROVEN
EVIDENCE_BINDING=BOUND

LIVE_DEPLOYMENT=AUTHORIZED_AFTER_HOUSEKEEPING
LIVE_QUALIFICATION=NOT_EXECUTED
OFF_HOST_DURABILITY=NOT_PROVEN

ACT_06_OVERALL=PARTIAL
NEXT=ACT-NETFLOW-LAB-06-LIVE-QUAL-01
```

The three housekeeping items are **closed**, and the live deployment is
**authorized**. The live qualification is **not** executed, and the
durability of the backup **off** the host is **not** proven: the two
remain the evidence of the ACT that follows.
