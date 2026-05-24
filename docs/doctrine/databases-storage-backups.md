# Databases, Storage, and Backup Doctrine

## Database posture

Databases are platform-owned resources. They should normally be provisioned explicitly, monitored, backed up, and given stable credentials through the secret system.

The preferred pattern is CloudNativePG for PostgreSQL clusters, with:

- Multiple instances for meaningful HA when the workload matters.
- Pod monitoring enabled.
- WAL archiving or Barman object-store integration.
- Scheduled backups.
- Explicit storage class and size.
- Explicit bootstrap database and owner.

## Object storage posture

ObjectBucketClaims are the standard pattern for app-owned buckets on the local object-storage backend.

Use them for:

- Database backups.
- Registry image storage.
- Build artifacts.
- ISO or package repositories.
- Application object storage where S3 semantics are useful.

## Storage-class doctrine

Storage classes encode operational intent. Names such as `ceph-block-3`, `ceph-block-3-uncompressed`, and `vitastor-3-test-pool` should be documented as platform contracts.

A consuming app should know whether a storage class is:

- Production-ish.
- Experimental.
- Compressed or uncompressed.
- Backed by Ceph, Vitastor, local disk, or another backend.
- Safe for databases.
- Safe for high-churn logs.

## Embedded database exception

Some charts may still use embedded databases for convenience or migration reasons. That is acceptable only when documented as an exception.

The standard target should be externalized, platform-managed databases for important stateful services.
