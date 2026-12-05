# EdgeCloudRuntime

**面向 Android Agent 的端云协同运行时**

EdgeCloudRuntime 在 Linux 用户态管理 TCP 连接和并发请求。设备端通过异步 RPC 调用云端规划，在等待响应时仍可探测连接。断网期间，设备可使用有效的缓存计划或切换到本地规划，重连后先同步任务进度，再交回云端控制权。

## 运行时机制

| 机制 | 实现 |
| --- | --- |
| 非阻塞 I/O | Reactor 使用 `epoll` 监听非阻塞 TCP 套接字，从字节流中读取完整请求，再将规划和同步交给线程池。 |
| 线程间通知 | 工作线程把结果放入完成队列，通过 `socketpair` 唤醒 Reactor，由 Reactor 写回响应。健康探测直接在 Reactor 内处理。 |
| 并发与超时 | 服务端限制运行中和排队中的请求总数，请求预算从入队开始计算。断开连接时，服务端尝试取消排队任务，并通知运行中的任务在检查点退出。 |
| 持久化与重传 | 设备将待确认批次保存在 SQLite outbox 中。云端在同一事务中保存状态、批次指纹和 ACK，服务重启后仍可为同一批次返回原 ACK。 |

## 项目结构

| 位置 | 职责 |
| --- | --- |
| [run.py](run.py) · [adaptive/cli.py](adaptive/cli.py) | 选择设备和传输方式，启动任务循环，依次完成规划、执行和观察。 |
| [adaptive/rpc_planner.py](adaptive/rpc_planner.py) · [async_client.py](rpc_runtime/async_client.py) · [request_manager.py](rpc_runtime/request_manager.py) | 生成请求 ID，异步读写 TCP 帧，处理超时，并拒绝基于旧任务版本或旧控制权纪元的响应。 |
| [cloud_service.py](rpc_runtime/cloud_service.py) · [reactor_server.py](rpc_runtime/reactor_server.py) · [reliable_server.py](rpc_runtime/reliable_server.py) | 注册云端 RPC 方法，分离连接 I/O 与业务工作，管理工作线程、容量、截止时间和取消。 |
| [adaptive/orchestrator.py](adaptive/orchestrator.py) · [adaptive/connectivity.py](adaptive/connectivity.py) | 判断连接状态、缓存续作、本地接管、同步与云端回切的条件。 |
| [adaptive/storage.py](adaptive/storage.py) · [adaptive/sync.py](adaptive/sync.py) · [adaptive/sync_server.py](adaptive/sync_server.py) | 保存本地任务与 outbox，传送增量事件，在云端提交并重放 ACK。 |
| [agent/](agent/) · [adaptive/adapters.py](adaptive/adapters.py) | 把计划中的一步转换成一条 GUI 动作，并观察和验证执行结果。 |
| [config.yaml](config.yaml) | 配置模型、通信方式和运行时参数。 |

```mermaid
flowchart LR
    subgraph Edge["设备端"]
        Agent["Agent 编排"] --> Client["异步 RPC 客户端"]
        Agent --> Android["ADB / Android 界面"]
        Agent --> Local["本地 Mini-Planner"]
        Agent --> Outbox["SQLite 任务状态与 outbox"]
    end
    subgraph Cloud["云端 Linux 用户态服务"]
        Loop["epoll Reactor"] -->|轻量探测| Health["health.check"]
        Loop -->|提交工作| Pool["有界线程池"]
        Pool -->|完成队列与 socketpair 唤醒| Loop
        Pool -->|plan.request 调用 HTTP| Model["云端模型服务"]
        Pool -->|state.sync 提交事务| DB["云端 SQLite"]
    end
    Client <-->|TCP 请求与响应| Loop
```

### 一项任务如何运行

1. **在线规划。** `run.py` 启动编排器并记录初始界面和任务状态。启用 RPC 时，设备用 `plan.request` 发送版本化的任务快照。协议使用 4 字节长度头和 JSON 消息体。服务端线程池调用云端模型，设备核对请求 ID、任务版本、控制权纪元和首步前置条件，再接纳完整计划。
2. **按步执行。** 设备一次执行一个原子 GUI 动作，观察结果后更新任务状态。RPC 的并发用于等待网络、并行探测和处理不同请求。单个任务的界面动作仍按顺序进行。
3. **失联续作。** 已缓存的计划只有在当前界面满足前置条件且该步骤允许离线时才能继续。需要新计划时，白名单、安全检查点和未决动作决定是否交给本地 Mini-Planner。条件不足时进入 `SAFE_WAIT`。
4. **重连回切。** 网络恢复后暂停新的本地动作，先用 `state.sync` 发送尚未确认的增量批次。设备确认 ACK 覆盖整个批次，再校验新的云端计划并交回控制权。若 ACK 在提交后丢失，设备可用原批次 ID 重传，云端返回已记录的确认。

### RPC 服务端的对照实现

| 实现 | I/O 与请求执行方式 |
| --- | --- |
| [阻塞单线程](rpc_runtime/server.py) | 一个线程依次接收连接、读取请求、执行和发送结果。 |
| [阻塞线程池](rpc_runtime/threaded_server.py) | 每个已接收连接分配给工作线程处理，等待读取请求也会占用线程。 |
| [epoll 单线程](rpc_runtime/epoll_server.py) | 同一个事件循环管理多个连接，业务回调也在事件循环上执行。 |
| [Reactor 与线程池](rpc_runtime/reactor_server.py) | 事件循环管理套接字，完整请求交给线程池，工作结果返回事件循环发送。 |
| [Agent 实际使用的服务](rpc_runtime/cloud_service.py) | 在 Reactor 之上加入时间预算、取消和健康探测，并接入真实的规划及同步接口。 |

## 测试

单元测试覆盖规划校验、连接状态、本地接管和增量同步，可在 Linux 或 WSL 中运行。

```bash
python -m pip install PyYAML requests
python -m unittest discover -s tests -v
```

## 在 Android 上运行

准备 Python 3.11 或以上版本、Android SDK Platform-Tools、开启 USB 调试的设备或模拟器，以及 [config.yaml](config.yaml) 中配置的模型服务。默认示例端口为 `8800`（观察器）、`8801`（MAI-UI 执行器）、`8802`（本地 Mini-Planner）和 `8803`（Qwen3-14B 云端模型）。

**云端服务（Linux 或 WSL）**

```bash
python -m rpc_runtime.cloud_service --cloud-profile qwen3_14b
```

服务默认监听 `127.0.0.1:9006`，使用 `data/cloud_sync.sqlite3`。设备端通过 `adaptive.rpc.host` 和 `adaptive.rpc.port` 配置地址。若启用 RPC 认证，两端设置相同的 `ADAPTIVE_AGENT_RPC_API_KEY`。RPC 使用原始 TCP，异地访问可通过 SSH 隧道。模型 API 凭据配置在发起模型 HTTP 调用的一端，`gpt4o` 与 `deepseek` 配置分别读取 `OPENAI_API_KEY` 和 `DEEPSEEK_API_KEY`。

**设备端**

```bash
adb devices
python run.py --transport rpc --agent mai-ui --task-type OPEN_SPECIFIC_APP --task-param app_name=Settings
```

选择设备后输入 `Open the Settings app`。`--transport rpc` 同时启用 RPC 规划和同步，也可在 `adaptive.planning_transport` 与 `adaptive.sync.transport` 中分别设置。设备实测时可追加 `--fault-at-action 2 --fault-duration-actions 3`，在任务循环中模拟暂时拿不到云端计划。

**HTTP 对照**

HTTP 是示例配置的默认传输。启动时选择 `--transport http`，设备将直接请求模型 API，状态同步则使用独立 HTTP 服务。

```bash
python -m adaptive.sync_server --host 127.0.0.1 --port 8804 --database data/cloud_sync.sqlite3
python run.py --transport http --agent mai-ui --cloud-profile qwen3_14b --task-type OPEN_SPECIFIC_APP --task-param app_name=Settings
```

HTTP 同步可通过 `ADAPTIVE_AGENT_SYNC_API_KEY` 启用 Bearer 认证。HTTP 与 RPC 共用同步协议和 SQLite 仓库。

## 进一步阅读

- [系统建模](docs/SYSTEM_MODELING.md)
- [同步协议](docs/CLOUD_SYNC_INTERFACE.md)
- [本地接管白名单](docs/TASK_WHITELIST.md)

本项目基于 [EcoAgent](https://github.com/Yi-Biao/EcoAgent) 开发。上游代码的版权和许可见[第三方声明](docs/THIRD_PARTY_NOTICES.md)。
