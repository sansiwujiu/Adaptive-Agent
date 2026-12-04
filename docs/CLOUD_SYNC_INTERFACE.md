# Cloud synchronization interface

The first implementation keeps transport-specific cloud code behind
`adaptive.sync.CloudSyncClient`. The device creates an incremental
`SyncPackage` containing only events after `cloud_ack_state_version`, the
latest task snapshot and UI summary, the current screenshot reference, recent
failure/retry state, Action Ledger deltas, and unresolved side effects.

A concrete cloud client must implement:

```python
def synchronize(package: SyncPackage) -> SyncAck:
    ...
```

The returned acknowledgement contains:

- `accepted_state_version`;
- idempotent `accepted_event_ids`;
- conflicts;
- whether replanning is required;
- an optional candidate plan.

The device does not advance `cloud_ack_state_version` unless the ACK covers the
complete sent event range. A lost ACK therefore leaves the original batch in
the SQLite outbox for retransmission. A candidate cloud plan remains
non-executable until task id, request id, state version, controller epoch, plan
version, first-step preconditions, current UI, and unresolved side effects are
validated locally.

`HttpCloudSyncClient` is the default runtime transport. Start the reference
durable server with:

```powershell
python -m adaptive.sync_server --host 127.0.0.1 --port 8804 --database data/cloud_sync.sqlite3
```

Set `ADAPTIVE_AGENT_SYNC_API_KEY` in both server and client environments to require
Bearer authentication. The server stores accepted task versions, snapshots,
and idempotent event ids in SQLite. `InMemorySyncClient` remains available only
when `adaptive.sync.transport: memory` is explicitly selected for unit tests.
