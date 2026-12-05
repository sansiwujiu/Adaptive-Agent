# Cloud synchronization interface

The device selects its synchronization transport through
`adaptive.sync.CloudSyncClient`. The device creates an incremental
`SyncPackage` with a stable `batch_id` and events after `cloud_ack_state_version`, the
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

The device advances `cloud_ack_state_version` after a conflict-free ACK covers
the complete sent event range. A lost ACK leaves the original payload and
batch ID in the SQLite outbox for retransmission. A candidate cloud plan remains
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
and idempotent event IDs in SQLite.

The RPC transport calls `state.sync` with the same package and uses `batch_id`
as the RPC request ID. Configure `adaptive.sync.transport: rpc` to connect to
the Agent RPC service. The HTTP and RPC servers share the same repository
schema and commit the snapshot, events, batch fingerprint and ACK in one
transaction. The repository checks the task ID, batch ID and fingerprint
before applying version checks so an exact replay can receive its original
ACK after a lost response or server restart.

`InMemorySyncClient` is available via `adaptive.sync.transport: memory` for tests.
