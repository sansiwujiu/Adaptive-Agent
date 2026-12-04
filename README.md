# Adaptive-Agent

Adaptive-Agent 是一个面向 Android 自动化的端云协同智能体原型。项目研究设备如何在云端规划中断时安全接管任务，并在恢复连接后继续执行。

云端模型负责全局规划和复杂推理，其可用性依赖网络连接。端侧模型可在本地运行，其复杂任务规划能力受设备算力和模型规模限制。移动端可能在规划、执行或验证时遇到延迟、超时或断网。连接恢复后，设备界面也可能已经变化。Adaptive-Agent 将任务进度和规划控制权一起记录，使设备能够判断旧计划是否仍可执行，并从当前状态续接任务。

## 当前进度

截至 2026 年 12 月 2 日，已冻结自适应运行时的实验基线 `experiment-freeze-20261113`（`9dac3a8`）。

| 阶段 | 进度 |
| --- | --- |
| 核心实现 | 已实现完整云端计划缓存、本地单步规划、安全交接、SQLite 状态持久化和 HTTP 增量同步。 |
| 单元测试 | 151 项通过，覆盖规划、执行、任务完成判定、控制权交接、同步和改名兼容性。 |
| 实验评估 | 已完成 AndroidWorld 冒烟测试和四种策略的先导实验，正在准备正式多种子评测。详见[实验结果](#实验结果)。 |

## 研究问题

- **弱网可用性**。比较稳定连接、弱网和云端暂时不可用时的任务完成情况，观察设备接管后能否继续推进任务。
- **交接一致性**。检查控制权切换时，已完成步骤、界面状态和剩余计划能否保持一致，以及恢复连接时能否拒绝过期计划。
- **安全与开销**。检查安全管理器与动作账本能否拦截重复提交、重复发送等副作用，并记录等待、同步和额外模型调用的开销。

## 自适应运行时

1. **在线规划**。云端根据当前界面生成从当前状态到任务结束的完整计划，设备将计划写入 SQLite。执行器每轮只发出一个 GUI 动作，由观察器确认结果。
2. **断网接管**。当云端不可用且需要新计划时，设备检查任务白名单、当前界面、安全检查点和未决副作用。满足条件后，由本地 Qwen3-4B 逐步规划。需要暂停执行时，运行时可以进入安全等待状态。
3. **恢复连接**。设备通过 HTTP 同步离线期间的事件和动作记录。收到同步确认并通过续接计划校验后，控制权交还云端。

### 分级续作与状态协调

- **优先沿用有效缓存**。云端暂不可用时，设备先检查当前云端计划步骤是否允许离线执行、前置条件是否符合当前界面。若缓存计划仍然有效，则继续执行其中的安全步骤。需要新计划时，再判断本地接管条件。条件不足时进入 `SAFE_WAIT`。
- **随执行保存进度**。共享任务状态保存已完成步骤、已验证的目标事实、当前界面和近期动作，供重规划时检查哪些工作已经完成。交接时递增 `controller_epoch`，用新的控制纪元区分交接前后的规划请求。
- **确认同步后恢复云端控制**。连接稳定后，设备暂停新的本地规划，上传自上次云端确认以来的增量事件。这些事件记录动作、界面观察、任务步骤进展和异常。设备核对同步确认覆盖的事件和状态版本，再按 `state_version`、`controller_epoch` 和当前界面校验新的云端计划。[控制权状态机](docs/SYSTEM_MODELING.md#7-控制权状态机)

## 快速开始

使用 Python 3.12 环境，安装依赖，并将 Android SDK Platform-Tools 加入 `PATH`。启动模拟器或连接开启 USB 调试的设备。

```powershell
git clone https://github.com/sansiwujiu/Adaptive-Agent.git
cd Adaptive-Agent
python -m pip install PyYAML requests
adb devices
```

在 [config.yaml](config.yaml) 中将模型名称和接口地址改为实际部署的值。示例配置使用以下本地端口。

| 端口 | 服务 | 配置项 |
| --- | --- | --- |
| 8800 | 设备端观察器 | `vision` |
| 8801 | 设备端执行器，如 MAI-UI | `slm` |
| 8802 | 本地单步规划器 Qwen3-4B | `mini_planner` |
| 8803 | 本地 Qwen3-14B 规划服务 | `llm.profiles.qwen3_14b` |
| 8804 | HTTP 状态同步服务 | `adaptive.sync` |

下面以本地 Qwen3-14B 作为云端角色运行“打开设置”示例。启动后选择设备，并输入 `Open the Settings app`。如改用 `gpt4o` 或 `deepseek`，分别通过环境变量 `OPENAI_API_KEY` 或 `DEEPSEEK_API_KEY` 提供凭据。

```powershell
python run.py --agent mai-ui --cloud-profile qwen3_14b --task-type OPEN_SPECIFIC_APP --task-param app_name=Settings
```

也可以用环境变量 `ADAPTIVE_AGENT_CLOUD_PROFILE` 设置默认规划配置。验证断网接管后的回切时，另开终端启动同步服务。服务端和客户端可通过 `ADAPTIVE_AGENT_SYNC_API_KEY` 配置认证。

```powershell
python -m adaptive.sync_server --host 127.0.0.1 --port 8804 --database data/cloud_sync.sqlite3
```

旧脚本中的 `--agent eco_mai-ui` 等参数仍可使用。旧版 `ECOAGENT_CLOUD_PROFILE` 和 `ECOAGENT_SYNC_API_KEY` 在未设置对应的新环境变量时生效。新安装默认将任务状态写入 `data/adaptive_agent_state.sqlite3`。如果只有旧版默认数据库，运行时会继续使用已有文件。

## 运行实验

```powershell
# 运行单元测试
python -m unittest discover -s tests -v

# 用仓库自带的任务清单试跑
python run_adaptive_experiments.py --task-id open_settings --method full --cloud-profile qwen3_14b --seeds 0

# 完成 AndroidWorld 环境配置后，用官方判定器评测单个任务
python run_android_world.py --task SystemWifiTurnOff --method full --cloud-profile qwen3_14b --seed 0
```

两个实验入口均可通过 `--method` 选择 `cloud_only`（仅云端）、`edge_only`（仅设备端）、`naive_failover`（直接切换基线）和 `full`（完整自适应方案）。实验脚本支持注入云端不可用和界面扰动。AndroidWorld 的结果文件默认生成在 `experiments/android_world/`，以官方判定器返回的 `score` 为准。

### 评测设计

正式对照计划在 AndroidWorld 中运行。每组策略使用相同的任务参数、初始状态和网络故障时间表，固定各角色的模型版本、提示词和推理参数。每次运行前重置环境，使用独立运行 ID 记录状态变化、动作账本和控制权切换时间。任务完成由 AndroidWorld 官方判定器确认，自定义先导任务使用设备界面校验。

任务计划覆盖设置修改、信息查询、应用内导航和多步操作。为减少执行器能力对结果的干扰，优先选择在正常网络下能够稳定完成的任务。故障场景计划覆盖延迟升高、请求超时、断网和恢复，并在规划、执行或结果验证阶段触发，比较故障发生时机对任务连续性的影响。

在已有四种策略的先导实验基础上，研究设计还提出了仅缓存续作基线。后续计划分别移除缓存计划检查、本地 Mini-Planner 接管和重连状态协调，衡量各模块对任务继续执行率、恢复耗时及重复操作的影响。

| 维度 | 计划记录的指标 |
| --- | --- |
| 完成与恢复 | 任务成功率、安全完成率、实际发生中断的任务中恢复并完成的比例 |
| 时延与开销 | 任务总耗时、断网检测时间、接管时间、状态同步时间、重规划次数、云端调用次数 |
| 一致性与安全 | 过期计划执行次数、同步后状态分歧、重复副作用、离线高风险操作、`SAFE_WAIT` 触发次数与原因 |

安全完成要求任务达到目标，同时避免重复副作用、未经授权的高风险操作和状态不一致。具体状态与指标口径见[系统建模](docs/SYSTEM_MODELING.md#12-多目标优化模型)。

## 实验结果

### AndroidWorld 冒烟测试

以下两批试跑均使用 `full`、MAI-UI 执行器和 `deepseek` 规划配置，种子为 `0`，每项任务运行一次，未注入故障。耗时来自运行器记录的总耗时，包含环境初始化与清理。

| 批次 | 任务 | 官方得分 | 记录动作数 | 耗时（秒） |
| --- | --- | ---: | ---: | ---: |
| 基础任务 | 打开应用（`OpenAppTaskEval`） | 1.0 | 2 | 178.8 |
| 基础任务 | 关闭 Wi-Fi（`SystemWifiTurnOff`） | 1.0 | 3 | 158.1 |
| 基础任务 | 开启蓝牙（`SystemBluetoothTurnOn`） | 1.0 | 2 | 104.2 |
| 扩展任务 | 新建联系人（`ContactsAddContact`） | 1.0 | 25 | 1000.8 |
| 扩展任务 | 发送短信（`SimpleSmsSend`） | 0.0 | 5 | 451.7 |

### 云端故障与界面扰动先导实验

在 `recovery_battery_saver` 任务上，智能体需要在设置中搜索并打开电池节能页面。下表汇总了开发阶段的 27 次试跑，使用种子 `0`，每次最多 30 个动作。单元格表示成功次数 / 运行次数，完成判定依据设备界面校验。

| 试跑条件 | `cloud_only` | `edge_only` | `naive_failover` | `full` |
| --- | ---: | ---: | ---: | ---: |
| 无扰动 | 1 / 1 | 1 / 2 | 1 / 1 | 1 / 2 |
| 仅注入云端故障 | 1 / 1 | 1 / 3 | 1 / 1 | 1 / 1 |
| 仅注入界面扰动 | 1 / 2 | 0 / 1 | 2 / 2 | 1 / 1 |
| 同时注入云端故障与界面扰动 | 0 / 2 | 0 / 3 | 2 / 2 | 2 / 2 |

云端故障从第 1 轮起阻断云端规划 4 轮。界面扰动在第 3 轮将设备送回桌面，并将缓存计划标记为失效。组合条件下，`full` 的一次成功运行记录了本地接管、增量同步确认、控制权回到云端，以及最终通过设备界面校验。各条件的重复次数不同，四种策略的正式比较仍需在固定版本和多种子设置下完成。

使用相同参数试跑组合条件。将 `--method full` 换为其他策略即可运行对应基线。

```powershell
python run_adaptive_experiments.py --task-id recovery_battery_saver --method full `
  --cloud-profile deepseek --seeds 0 --fault-at-action 1 --fault-duration-actions 4 `
  --ui-perturb-at-action 3 --ui-perturbation home --invalidate-plan-on-perturbation
```

### 正式评测预检

在种子 `0` 下，12 项任务中有 9 项通过环境预检。`RetroCreatePlaylist`、`VlcCreateTwoPlaylists` 和 `RecipeAddSingleRecipe` 在初始化时失败。预检只验证环境和任务初始化，智能体与模型尚未参与这一批评测。

## 仓库内容

| 路径 | 用途 |
| --- | --- |
| [adaptive/](adaptive/) | 状态机、规划、执行协调、持久化和同步 |
| [config/task_whitelist.yaml](config/task_whitelist.yaml) | 可由本地规划器接管的任务规则 |
| [experiments/pilot_tasks.json](experiments/pilot_tasks.json) | 试跑用的四个示例任务 |
| [tests/](tests/) | 单元测试 |

代码、无密钥配置、示例任务和文档随仓库发布。真实凭据、设备截图、运行数据库、实验原始记录和未公开的研究材料保存在本地。

详细说明见 [系统建模](docs/SYSTEM_MODELING.md)、[任务白名单](docs/TASK_WHITELIST.md)、[同步接口](docs/CLOUD_SYNC_INTERFACE.md)和 [AndroidWorld 环境配置](docs/ANDROID_WORLD.md)。

## 上游来源

本项目基于 [EcoAgent](https://github.com/Yi-Biao/EcoAgent) 开发。上游代码的版权和许可见[第三方声明](docs/THIRD_PARTY_NOTICES.md)。
