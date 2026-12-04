# 在 Adaptive-Agent 中运行 AndroidWorld

AndroidWorld 是交互式评测环境，不是静态图片—动作数据表。每次实验会生成一组任务参数、初始化模拟器状态，让智能体操作真实 Android UI，最后由任务自己的 `is_successful()` 读取系统状态并给分。

## 1. 准备环境

建议单独使用 Python 3.11 环境，因为 AndroidWorld 官方要求 Python 3.11+，而不同版本的 Android 模拟器依赖较敏感。

```powershell
conda create -n eco-androidworld python=3.11 -y
conda activate eco-androidworld

git clone https://github.com/google-research/android_world.git ..\android_world
pip install -e ..\android_world
```

然后安装 Adaptive-Agent 本身需要的依赖，并确保 `adb --version` 能正常执行。

## 2. 创建并启动模拟器

在 Android Studio 中创建：

- Hardware：Pixel 6
- System image：Android 13 / Tiramisu / API 33
- AVD name：`AndroidWorldAvd`

首次实验前，从 PowerShell 启动模拟器（路径按本机 SDK 修改）：

```powershell
& "$env:LOCALAPPDATA\Android\Sdk\emulator\emulator.exe" `
  -avd AndroidWorldAvd -no-snapshot -grpc 8554
```

确认设备在线：

```powershell
adb devices
```

## 3. 启动 Adaptive-Agent 模型服务

按项目 README 启动云端 Planner、设备端 Executor 和 Observer，并在 `config.yaml` 中配置它们。至少需要配置 Planner 使用的 API Key，例如：

```powershell
$env:OPENAI_API_KEY = "..."
```

不要把密钥写入 `config.yaml` 或提交到 Git。

云端规划器可以在运行时选择：

```powershell
# GPT-4o（需要 OPENAI_API_KEY）
python run_android_world.py --task ContactsAddContact --agent mai-ui --cloud-profile gpt4o

# 本地 Qwen3-14B-AWQ（默认地址为 127.0.0.1:8803）
python run_android_world.py --task ContactsAddContact --agent mai-ui --cloud-profile qwen3_14b
```

若本地服务的模型 ID 或端口不同，请修改 `config.yaml` 中的
`llm.profiles.qwen3_14b.model_name` 和 `api_url`。

## 4. 第一次运行

第一次需要安装 AndroidWorld 的应用并授权：

```powershell
python run_android_world.py `
  --task ContactsAddContact `
  --agent mai-ui `
  --seed 0 `
  --perform-emulator-setup
```

`--perform-emulator-setup` 只在该 AVD 第一次配置时使用。之后运行：

```powershell
python run_android_world.py --task ContactsAddContact --agent mai-ui --seed 0
```

查看所有可用任务：

```powershell
python run_android_world.py --list-tasks
```

结果保存在 `experiments/android_world/`。其中 `score` 是 AndroidWorld 官方任务判定器给出的分数；不要用 Adaptive-Agent 自己的“完成”输出代替该分数。

## 5. 建议的实验顺序

1. 先固定一个简单任务和种子，例如 `ContactsAddContact --seed 0`，验证整个链路。
2. 对同一任务运行多个种子，确认参数变化下的稳定性。
3. 再扩大到任务子集，并固定模型版本、提示词版本、模拟器 API 和随机种子。
4. 最后运行完整任务集，统计平均成功率、每任务成功率、耗时、LLM 调用次数和 token 数。

适配器位于 `integrations/android_world.py`。它符合 AndroidWorld 的 `EnvironmentInteractingAgent.step(goal)` 返回约定，同时保留 Adaptive-Agent 原有的规划、观察和 ADB 执行逻辑。`run_android_world.py` 负责官方任务初始化、逐步判分、`tear_down()` 清理和结果记录。

## 常见问题

- 无法连接 gRPC：模拟器必须带 `-grpc 8554` 启动，且端口与 `--grpc-port` 一致。
- 找不到 ADB：使用 `--adb-path C:\...\platform-tools\adb.exe`。
- 连接了多个模拟器：同时传入 `--console-port 5556 --android-serial emulator-5556`。
- 首轮就失败：先检查 Executor/Observer 的本地 HTTP 服务及 Planner API Key，再检查 AndroidWorld 应用是否完成首次安装。
- 实验不可复现：固定 `--seed`，不要使用快照启动，保留生成结果中的 `params`。
