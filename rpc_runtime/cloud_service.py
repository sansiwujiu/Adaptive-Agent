"""Cloud endpoint for Agent planning, health checks and incremental sync."""

import argparse
import hmac
import os

from dataclasses import asdict

from adaptive.models import FailureKind, TaskState
from adaptive.planners import CloudPlannerClient, PlanningFailure
from adaptive.sync_server import SyncRepository
from config import load_config
from rpc_runtime.protocol import RPCMethodError
from rpc_runtime.reliable_server import ReliableRPCServer


def register_agent_methods(
    server: ReliableRPCServer,
    planner: CloudPlannerClient,
    repository: SyncRepository,
    api_key: str | None = None,
) -> None:
    def authorized_params(request: dict) -> dict:
        params = request.get("params")
        if not isinstance(params, dict):
            raise RPCMethodError("INVALID_REQUEST", "RPC params must be an object")
        supplied = params.get("api_key")
        if api_key and (
            not isinstance(supplied, str)
            or not hmac.compare_digest(supplied.encode(), api_key.encode())
        ):
            raise RPCMethodError("UNAUTHORIZED", "RPC authentication failed")
        return params

    def health(request: dict) -> dict:
        authorized_params(request)
        return {"status": "ok"}

    def plan(request, control) -> dict:
        params = authorized_params(request)
        request_id = request.get("request_id")
        context = params.get("context")
        snapshot = params.get("task")
        if not isinstance(request_id, str) or not request_id or len(request_id) > 128:
            raise RPCMethodError("INVALID_REQUEST", "Invalid planning request_id")
        if not isinstance(context, dict) or not isinstance(snapshot, dict):
            raise RPCMethodError("INVALID_REQUEST", "Planning requires a task and context")
        try:
            task = TaskState.from_dict(snapshot)
        except (KeyError, AttributeError, TypeError, ValueError) as exc:
            raise RPCMethodError("INVALID_REQUEST", "Invalid planning task snapshot") from exc
        try:
            return asdict(planner.generate_plan(task, context, request_id, control=control))
        except PlanningFailure as exc:
            # The RPC connection succeeded even if the upstream model timed out
            # or its HTTP connection failed.
            kind = exc.kind
            if kind in {FailureKind.NETWORK_TIMEOUT, FailureKind.NETWORK_CONNECTION_ERROR}:
                kind = FailureKind.CLOUD_SERVICE_ERROR
            raise RPCMethodError(kind.value, f"Planning service failed ({exc.kind.value})") from exc

    def synchronize(request, control) -> dict:
        params = authorized_params(request)
        package = params.get("package")
        request_id = request.get("request_id")
        if not isinstance(request_id, str) or not request_id or len(request_id) > 128:
            raise RPCMethodError("INVALID_REQUEST", "Invalid sync request_id")
        if not isinstance(package, dict) or package.get("batch_id") != request_id:
            raise RPCMethodError("INVALID_REQUEST", "Sync batch_id must match request_id")
        try:
            return repository.accept(package, check=control.check)
        except (TypeError, ValueError) as exc:
            raise RPCMethodError("INVALID_REQUEST", "Invalid sync package") from exc

    server.register_inline("health.check", health)
    server.register_managed("plan.request", plan)
    server.register_managed("state.sync", synchronize)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--cloud-profile")
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    parser.add_argument("--database", default="data/cloud_sync.sqlite3")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--max-pending", type=int, default=16)
    args = parser.parse_args()
    config = load_config(args.config)
    config.set_llm_profile(args.cloud_profile)
    rpc = config.get_adaptive_config().get("rpc", {})
    server = ReliableRPCServer(
        host=args.host or "127.0.0.1",
        port=args.port if args.port is not None else int(rpc.get("port", 9006)),
        max_workers=args.workers,
        max_pending=args.max_pending,
    )
    register_agent_methods(
        server,
        CloudPlannerClient.from_config_loader(config),
        SyncRepository(args.database),
        os.environ.get(rpc.get("api_key_env_var", "ADAPTIVE_AGENT_RPC_API_KEY")),
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
