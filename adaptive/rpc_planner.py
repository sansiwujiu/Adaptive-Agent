"""Device-side adapter for versioned cloud planning over RPC."""

import asyncio

from uuid import uuid4

from rpc_runtime.async_client import AsyncRPCClient
from rpc_runtime.protocol import MAX_REQUEST_BUDGET, RPCMethodError
from rpc_runtime.request_manager import RequestContext, RequestManager, StaleResponseError

from .models import CloudPlan, FailureKind, TaskState
from .planners import PlanningFailure, cloud_plan_from_dict


class RPCCloudPlannerClient:
    def __init__(self, client: AsyncRPCClient, api_key: str | None):
        self.client = client
        self.api_key = api_key

    async def probe(self) -> None:
        # A separate, short-lived call keeps probes independent of inference.
        client = AsyncRPCClient(self.client.host, self.client.port, timeout=5)
        await client.call("health.check", {"api_key": self.api_key})

    async def request_plan(self, task: TaskState, context: dict) -> tuple[str, CloudPlan]:
        def current_context() -> RequestContext:
            return RequestContext(task.task_id, task.controller_epoch, task.state_version)

        request_id = str(uuid4())
        manager = RequestManager(self.client, current_context)
        try:
            result = await manager.call(
                "plan.request",
                {"task": task.to_dict(), "context": context, "api_key": self.api_key},
                request_id=request_id,
                server_budget=min(self.client.timeout, MAX_REQUEST_BUDGET),
            )
        except StaleResponseError as exc:
            raise PlanningFailure(FailureKind.PLAN_STALE, str(exc)) from exc
        except TimeoutError as exc:
            raise PlanningFailure(FailureKind.NETWORK_TIMEOUT, "RPC planning timed out") from exc
        except (OSError, asyncio.IncompleteReadError) as exc:
            raise PlanningFailure(FailureKind.NETWORK_CONNECTION_ERROR, str(exc)) from exc
        except RPCMethodError as exc:
            if exc.code == "SERVER_OVERLOADED":
                kind = FailureKind.CLOUD_OVERLOADED
            elif exc.code in {"INVALID_REQUEST", "UNAUTHORIZED"}:
                kind = FailureKind.CLOUD_REQUEST_REJECTED
            else:
                try:
                    kind = FailureKind(exc.code)
                except ValueError:
                    kind = FailureKind.CLOUD_SERVICE_ERROR
            raise PlanningFailure(kind, str(exc)) from exc
        except (RuntimeError, ValueError, KeyError) as exc:
            raise PlanningFailure(FailureKind.PLAN_RESPONSE_INVALID, str(exc)) from exc
        try:
            if not isinstance(result, dict):
                raise ValueError("RPC planning response must be an object")
            return request_id, cloud_plan_from_dict(result)
        except (KeyError, TypeError, ValueError) as exc:
            raise PlanningFailure(FailureKind.PLAN_SCHEMA_INVALID, str(exc)) from exc
