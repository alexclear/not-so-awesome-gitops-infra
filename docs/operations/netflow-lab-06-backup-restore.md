# ACT-NETFLOW-LAB-06 — The backup and the restore of NetBox

## The purpose of this document

This document records the mechanism of the backup of the deployment of
NetBox, the schedule and the policy of the retention, the qualification
of the restore in isolation, and the limit of the durability that this
ACT proves.

## The content of a backup

Every backup lives in its own directory, named after the moment of its
creation **and** after the transaction that created it:

```text
/srv/flow-data/netbox/backups/
  netbox-20261123T120709Z-4eda8198/
    netbox.dump      the logical dump of the database
    manifest.json    the metadata of the backup and the digest of the dump
    restore.json     the metadata of the restore
    media/           the media of the application
  netbox-20261123T120709Z-9c3f21ab/
  latest -> netbox-20261123T120709Z-9c3f21ab
```

The name of a backup carries the moment of its creation **and** the
**transaction identifier** of the run that created it. The identifier is
**always** part of the name: a name that carried it only on a collision
would have two different shapes, and a reader of the directory could not
tell a published backup from a directory of another shape.

| The element | The content |
| --- | --- |
| `netbox.dump` | the logical dump of PostgreSQL, made by a `pg_dump` of the version of the server |
| `manifest.json` | the moment of the creation, the version of the database, the size and the digest SHA-256 of the dump, the digest of the media, and the digests of the images |
| `restore.json` | the name of the database, the version of PostgreSQL, the required extensions, the command of the restore, and the **references** of the secrets |
| `media/` | the media of the application: the attachments that a user uploaded |

### The media of the application

The official recovery documentation of NetBox requires **both** the
database and the media for a complete recovery of an instance: an
attachment that a user uploaded lives in the media and nowhere else. A
backup of the database alone therefore recovers only the database.

The backup copies the media **atomically**: the copy is made into a
temporary directory and it is renamed into place only when it is
complete. The manifest records the digest of the tree of the media, the
number of its files and their total size, and the qualification of the
restore verifies the digest before it restores anything.

The directory of the media is **required**. A backup that carries an
empty media manifest is a backup that restores only the database, and
the qualification of the restore refuses it: a backup that the
qualification rejects is a backup that was never taken. The program
therefore **refuses to publish** a backup whose media is missing.

## The atomicity and the safety of the publication

A backup is published **atomically**. The dump is written in the staging
directory, and the directory of the backup is renamed into place only
when the dump is complete and when its digest is verified. A backup
that is incomplete therefore never appears under the name of a
successful backup.

The publication is also **collision-safe**:

* the name of a backup carries a **transaction identifier**, and two
  runs that start inside the same second therefore publish two backups
  and not one;
* a published backup is **never** removed as a preparation of a rename:
  a failed run destroys nothing, and the backup that was published
  before it survives every failure of the run;
* the directory of the backups carries an **exclusive lock**, and a
  manual run and the run of the timer never publish at the same time.

The pointer `latest` is moved **after** the publication, and it is moved
atomically: the link is created under a temporary name and it is renamed
over the previous one. A reader of the pointer never observes a missing
pointer, and the pointer never names a backup that does not exist.

The digest of the dump is verified **after** the publication, and a
mismatch is a failure of the backup.

### The manifest of a backup

The manifest carries the digests of the images, and it therefore records
the exact version that the backup belongs to:

```json
{
  "created": "20261123T120709Z",
  "transaction": "4eda8198",
  "database_version": "18.7",
  "dump": "netbox.dump",
  "dump_bytes": 1262130,
  "dump_sha256": "0c75135ce8855250254bf83bdb98b7307ef5949fd27f7910678500beeb4ee135",
  "media": {
    "directory": "media",
    "sha256": "1f9a2b...",
    "files": 3,
    "bytes": 4096
  },
  "images": {
    "application_version": "4.7.5",
    "compose_project": "netbox",
    "docker_packaging_version": "5.1.2",
    "images": "{ ... the digests of the three images ... }"
  }
}
```

The metadata of the restore carries the **reference** of the secret and
not its value:

```json
{
  "database": "netbox",
  "database_user": "netbox",
  "postgres_version": "18.7",
  "required_extensions": ["ltree"],
  "restore_command": "pg_restore --no-owner --no-privileges --dbname netbox",
  "secret_references": ["ansible/secrets/netbox-credentials.sops.yaml"]
}
```

No secret of the deployment appears in a backup, in clear text or in
another form.

The digest of the dump is verified **after** the publication, and a
mismatch is a failure of the backup.

## The schedule and the retention

The backup is driven by the systemd units of the deployment:

```text
netbox-backup.timer        the daily logical backup
netbox-restore-test.timer   the periodic qualification of the restore
```

Both units are **enabled**.

The expressions of the calendars are **full specifications**:

```text
netbox-backup.timer        OnCalendar=*-*-* 3:17:00
netbox-restore-test.timer   OnCalendar=Sun *-*-* 4:23:00
```

The shorthands `daily` and `weekly` are calendar specifications **of
their own**, and they cannot be combined with a full specification:
systemd refuses `daily *-*-* 03:17:00` and `weekly Sun *-*-* 04:23:00`
with `Invalid argument`, and a timer with a refused expression never
fires. The role therefore parses the expressions with the **real** parser
of systemd (`systemd-analyze calendar`), and it reads the next execution
of every timer back from the manager (`NextElapseUSecRealtime`). A timer
without a next execution never fires, and the qualification fails.

The schedule is a daily backup, and the policy of the retention keeps
**seven** of them. The policy is bounded: an unbounded accumulation of
the backups would compete with the archive of the flows for the space of
the data disk, and the capacity guard of the laboratory watches the
threshold of 85 %.

The size of a backup of the present inventory is about **1.3 MiB**, and
the retention therefore occupies about 9 MiB. The space is not the
constraint; the constraint is the coverage of a failure of the disk.

## The qualification of the restore

The restore is qualified in **isolation**, and the qualification never
touches the production deployment.

### The isolation

| The property | The proof |
| --- | --- |
| the production stays untouched | the identifiers of the production containers are read before and after the qualification, and they are compared |
| the production cluster keeps running | the qualification reads the count of the flows before and after |
| the target is isolated | the disposable container is created with `--network none` and with **no** volume of the production project |
| the resources are removed | the qualification asserts that no container of the name `netbox-restore-test` remains |
| the password is disposable | the program generates its own password, and it lives only for the length of the qualification |

### The selection of the backup

The qualification restores the **newest published backup whose manifest
matches its own files**. The selection is a **validated** one:

* the candidates are visited from the newest to the oldest;
* a backup whose manifest is absent, or whose digest of the dump does
  not match the manifest, is **skipped**;
* a backup whose **media** do not agree with the manifest is **skipped**
  as well, and the selection tries the previous one; and
* the digest of the **media** is verified against the manifest before
  the restore is attempted.

A backup whose manifest and whose files disagree is **defective**, and a
defective backup is never restored. The scheduled qualification therefore
reads the **directory** of the backups and lets the program select the
backup: the unit does not name a path that may not exist.

The password of the disposable container is **omitted** from the unit
when the deployment has none to offer. A rendered `--password` without a
value is refused by the parser of the arguments, and the qualification
would never run at all. The program then generates a random password of
its own, and the disposable container lives for the length of the
qualification.

### The restore of the media

The media of the backup is **restored** into a directory of its own, and
the restored tree is compared with the archived one **byte by byte**. A
digest that agrees proves that the archive is intact, and the comparison
proves that the media can be put back in place.

### The content of the qualification

The qualification restores the dump into a disposable container of
PostgreSQL 18 and it then proves:

- the extension `ltree` is present;
- the number of the migrations is 815;
- the objects of the inventory are restored: 1 site, 3 devices,
  2 virtual machines, 1 prefix and 1 permission;
- the **hierarchy** is consistent: a prefix that is scoped to a site
  belongs to **that** site, and the number of the prefixes that are
  scoped to a site is 1;
- there is no prefix whose site does not exist;
- there is no virtual machine whose cluster does not exist; and
- the **media** of the backup is present and its digest agrees with the
  manifest of the backup.

The observation of the hierarchy is the point of the qualification: a
`pg_restore` that exits with the status 0 does **not** prove that the
hierarchical objects are consistent. The scope of NetBox 4.7 is a
**generic** relation, and the check joins the scope of the prefix with
the table of the content types.

### The result

The report of the qualification of the backup
`netbox-20261123T120709Z` is the following:

```json
{
  "backup": "/srv/flow-data/netbox/backups/netbox-20261123T120709Z",
  "devices": 3,
  "failures": [],
  "ltree": "1",
  "migrations": "815",
  "orphan_machines": 0,
  "orphan_prefixes": 0,
  "permissions": 1,
  "prefixes": 1,
  "prefixes_with_site": 1,
  "result": "PASS",
  "sites": 1,
  "virtual_machines": 2
}
```

## The manual restore

The procedure of a manual restore, on the collector:

```bash
# 1. The backup is chosen and its integrity is verified.
B=/srv/flow-data/netbox/backups/netbox-<the moment>
sha256sum "$B/netbox.dump"

# 2. The qualification proves that the backup is restorable **before**
#    the production is touched.
ansible-playbook -i inventory/homelab.ini playbooks/netbox_restore_test.yml

# 3. The restore itself, into a fresh database of the same cluster.
docker exec -i netbox-postgres-1 \
  pg_restore --no-owner --no-privileges --dbname netbox < "$B/netbox.dump"

# 4. The **media** of the backup is put back in place. A complete
#    recovery of an instance needs the media as well as the database.
sudo rsync -a "$B/media/" /srv/flow-data/netbox/media/

# 5. The application is started and the migrations are applied.
sudo systemctl restart netbox-stack.service
```

The step 2 is not optional: it proves the integrity of the backup
**before** the production is touched, and it leaves the production
untouched when the backup is defective.

The step 4 is not optional either: the official recovery documentation
of NetBox requires the media as well as the database, and a recovery of
the database alone loses every attachment that a user uploaded.

## The durability off the host

**No** backup is copied off the collector. The repository carries no
approved destination for the copies, and this ACT does not invent one:
no credential and no endpoint is invented.

The consequence is stated plainly: the durability of the backups **off**
the host is **not proven**. A failure of the data disk of the collector
destroys the database **and** the backups of that database, because they
live on the same disk.

This is the single material gap of the deployment, and it is the
reason of the `PARTIAL` verdict of the completion report.

### The remedy, for the next ACT

The remedy is a copy of the directory of the backups to a destination
that is already approved by the laboratory, and the deployment has to
prove that the copy succeeded. The mechanism is the same as the one of
the backup itself: a systemd unit, a timer, an atomic publication and a
verification of the digest of the copy.

Until that destination exists, the operational procedure is a **manual**
copy, and it has to be applied by the operator after every successful
backup:

```bash
rsync -a --delete \
  ubuntu@192.168.50.69:/srv/flow-data/netbox/backups/ \
  <the approved destination>/netbox/
```

## The recovery of the deployment

The recovery of the deployment after a loss of the database:

```bash
# 1. The stack is stopped.
sudo systemctl stop netbox-stack.service

# 2. The data directory of PostgreSQL is emptied. The role of the
#    storage refuses to overwrite a directory of unknown contents, and
#    the operator therefore removes it deliberately.
sudo rm -rf /srv/flow-data/netbox/postgres/*

# 3. The deployment is applied: the role recreates the directory with
#    the ownership of the image and it starts the cluster.
ansible-playbook -i inventory/homelab.ini playbooks/netbox.yml

# 4. The restore is applied into the fresh database.
B=/srv/flow-data/netbox/backups/netbox-<the moment>
docker exec -i netbox-postgres-1 \
  pg_restore --no-owner --no-privileges --dbname netbox < "$B/netbox.dump"

# 5. The application is started and the migrations are applied.
sudo systemctl restart netbox-stack.service
```

The step 5 applies the migrations that the dump does not carry, and it
proves that the state of the database is the expected one.
