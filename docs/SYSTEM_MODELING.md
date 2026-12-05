# Adaptive-Agent 系统建模

## 1. 建模目标与系统边界

Adaptive-Agent 面向 Android 移动端自动化任务。用户以自然语言给出目标，系统通过云端大模型进行长程任务规划，通过端侧模型完成界面动作生成和执行，并利用端侧视觉观察器验证动作结果。当云端服务不可用或网络中断时，系统可在安全策略允许的范围内将控制权切换至端侧 Mini-Planner；网络恢复后，再通过增量同步和计划校验将控制权交还云端。

因此，Adaptive-Agent 可建模为一个**网络状态驱动、风险约束下的分层闭环决策系统**：

\[
\mathcal{M}=\langle G,X,O,P,A,N,C,R,D,T,J\rangle
\]

其中：

- \(G\) 为用户目标空间；
- \(X\) 为任务内部状态空间；
- \(O\) 为界面观测空间；
- \(P\) 为语义计划与计划步骤空间；
- \(A\) 为原子 GUI 动作空间；
- \(N\) 为网络状态空间；
- \(C\) 为控制器集合；
- \(R\) 为动作风险等级集合；
- \(D\) 为安全决策集合；
- \(T\) 为状态转移函数；
- \(J\) 为综合性能目标。

该模型不是把移动自动化简化为一次性的“截图—动作”映射，而是显式描述任务规划、动作执行、结果观测、失败修复、断网接管和恢复同步组成的闭环过程。

## 2. 系统组成

系统包含以下核心主体：

1. **云端规划器（Cloud Planner）**：根据用户目标、当前界面语义和任务历史生成从当前状态到任务结束的完整剩余计划。
2. **端侧执行器（Device Executor）**：将一个语义步骤映射为至多一个原子 GUI 动作，并通过 ADB 或模型适配器执行。
3. **端侧观察器（Device Observer）**：比较动作执行前后的界面，判断动作是否成功、当前步骤是否完成以及整个任务是否完成。
4. **端侧 Mini-Planner**：仅在云端规划不可用且任务通过本地准入检查时，基于当前状态滚动生成一个可验证语义步骤。
5. **自适应编排器（Adaptive Orchestrator）**：管理云端与端侧之间的控制权、状态机、安全等待和同步过程。
6. **持久化与同步模块**：保存任务快照、事件、检查点、Action Trace、Action Ledger 和待同步批次，并在网络恢复后执行增量同步。

系统闭环可表示为：

```mermaid
flowchart LR
    U[用户目标] --> CP[云端规划器]
    CP --> P[完整剩余计划]
    P --> EX[端侧执行器]
    MP[端侧 Mini-Planner] --> EX
    EX --> ENV[Android 环境]
    ENV --> OB[端侧观察器]
    OB --> OR[自适应编排器]
    OR -->|继续/重规划| CP
    OR -->|断网且准入通过| MP
    OR -->|安全决策| EX
    OR <--> ST[(SQLite 状态与账本)]
    OR -->|恢复后增量同步| SY[云端同步服务]
    SY --> OR
```

## 3. 状态空间建模

### 3.1 任务状态

在离散时刻 \(t\)，任务状态定义为：

\[
x_t=\langle g, q_t,c_t,e_t,v_t,P_t,k_t,o_t,h_t,r_t,z_t,s_t\rangle
\]

其中：

- \(g\)：用户原始目标及其规范化表示；
- \(q_t\)：编排器状态；
- \(c_t\)：当前控制器；
- \(e_t\)：控制器纪元 `controller_epoch`，每次控制权冻结或切换时递增；
- \(v_t\)：语义状态版本 `state_version`；
- \(P_t\)：当前可执行计划及设备缓存的最新完整云端计划；
- \(k_t\)：当前步骤、已完成步骤和待执行步骤；
- \(o_t\)：当前应用、页面、UI 语义、界面指纹和截图引用；
- \(h_t\)：动作尝试、失败、重试和最近观测历史；
- \(r_t\)：任务与当前动作的风险信息；
- \(z_t\)：待确认动作、未决副作用和安全等待原因；
- \(s_t\)：检查点、同步进度和云端确认版本。

任务的业务状态集合为：

\[
S_{task}=\{RUNNING,WAITING,COMPLETED,ABORTED\}
\]

编排器状态集合为：

\[
Q=\{CLOUD,HANDOVER,LOCAL,SYNC,SAFE\_WAIT,COMPLETED,ABORTED\}
\]

控制器集合为：

\[
C=\{CLOUD,LOCAL,NONE\}
\]

`NONE` 表示系统处于控制权冻结阶段，此时任何规划器都不能直接发出可执行动作。

### 3.2 目标事实

为避免系统在重规划后反向修改已经完成的目标，用户目标被分解为目标事实集合：

\[
F_g=\{f_1,f_2,\ldots,f_m\}
\]

每个事实定义为：

\[
f_i=\langle key_i,target_i,observed_i,status_i,evidence_i,confidence_i\rangle
\]

当观察器确认某一事实已经实现时，该事实进入已达成状态。后续计划必须与所有已确认事实相容：

\[
\forall f_i\in F_g^{confirmed},\quad P_{t+1}\not\models \neg f_i
\]

该约束保证重规划只修复尚未完成的部分，不撤销已经完成的设置或操作。

## 4. 分层规划模型

### 4.1 云端完整计划

云端规划器接收用户目标、当前界面语义和任务上下文：

\[
P_t^C=\pi_C(g,o_t,x_t)
\]

其输出为完整剩余计划：

\[
P_t^C=[p_t^1,p_t^2,\ldots,p_t^K]
\]

计划步骤 \(p_t^i\) 定义为：

\[
p_t^i=\langle id,step,expectation,preconditions,offlineAllowed,risk,status,source\rangle
\]

其中 `step` 是可执行的语义操作，`expectation` 是动作后的可验证预期，`preconditions` 是执行前必须满足的界面条件。云端计划必须满足：

\[
scope(P_t^C)=FULL\_REMAINING\_TASK
\]

即计划覆盖从当前界面到用户目标完成的全部可预见步骤，而不是只返回一个滚动步骤。完整云端计划在执行前被持久化到设备侧，即使之后切换到本地控制器，该快照也不会被本地一步计划覆盖。

### 4.2 本地一步规划

本地 Mini-Planner 采用滚动规划方式：

\[
p_t^L=\pi_L(g,o_t,x_t,A_{allow})
\]

其中 \(A_{allow}\) 为白名单规则允许的动作集合。与云端规划器不同，Mini-Planner 每次只生成一个可验证语义步骤：

\[
|P_t^L|=1
\]

本地规划仅用于云端不可用时的受限续行，不替代云端长程推理。其输出还必须满足目标一致性、动作白名单、风险上限和界面前置条件等约束。

### 4.3 计划有效性

云端候选计划只有同时满足以下条件时才能被设备接受：

\[
Valid(P)=V_{task}\land V_{request}\land V_{state}\land V_{epoch}
\land V_{version}\land V_{goal}\land V_{precondition}
\]

分别表示任务标识、请求标识、状态版本、控制器纪元、计划版本、目标一致性和首步前置条件均有效。通过版本绑定，旧请求返回的迟到计划不能覆盖当前任务状态。

## 5. 原子动作与观察闭环

### 5.1 动作生成

端侧执行器将当前语义步骤和界面观测映射为一个原子动作：

\[
a_t=\pi_E(p_t,o_t,x_t)
\]

动作候选定义为：

\[
a_t=\langle id,type,params,target,pre,v_t,e_t,planVersion,risk\rangle
\]

系统遵循“一轮至多执行一个原子 GUI 动作”的原则。只有当前动作被观察器结算后，下一动作才可以发出：

\[
activeAction_t\neq\varnothing\Rightarrow a_{t+1}\text{ is forbidden}
\]

### 5.2 环境转移与结果观测

Android 环境在动作作用下发生转移：

\[
y_{t+1}=\mathcal{E}(y_t,a_t,\xi_t)
\]

其中 \(y_t\) 为真实但不可完全访问的系统状态，\(\xi_t\) 表示弹窗、加载延迟、界面扰动等不确定因素。系统只能通过截图、UI 层级和设备状态获得观测：

\[
o_t=\Omega(y_t)
\]

观察器比较动作前后的观测并结合步骤预期生成结构化结果：

\[
b_{t+1}=\pi_O(o_t,o_{t+1},p_t.expectation)
\]

其中：

\[
b_{t+1}=\langle actionResult,uiChanged,stepProgress,taskProgress,evidence,confidence\rangle
\]

动作结果取值为：

\[
ActionResult\in\{SUCCESS,FAILED,UNCERTAIN,EXECUTION\_ERROR\}
\]

步骤进度取值为：

\[
StepProgress\in\{IN\_PROGRESS,STEP\_COMPLETED,STEP\_BLOCKED,STEP\_UNKNOWN\}
\]

界面发生变化并不等于步骤完成，任务结束也不能只由计划耗尽推断。系统需要观察器或设备校验提供任务级证据，才能进入 `COMPLETED`。

\[
Complete(g)\Leftrightarrow taskProgress=TASK\_COMPLETED
\land Evidence(g,o_{t+1})=true
\]

## 6. 网络状态模型

网络状态集合为：

\[
N=\{STABLE,DEGRADED,OFFLINE,RECOVERING\}
\]

系统在长度为 \(W\) 的滑动窗口中记录最近 \(M\) 次云端规划请求。窗口内超时率和失败率分别为：

\[
R_{timeout}(t)=\frac{\sum_{i\in\mathcal{W}_t}\mathbb{I}(timeout_i)}{|\mathcal{W}_t|}
\]

\[
R_{fail}(t)=\frac{\sum_{i\in\mathcal{W}_t}\mathbb{I}(success_i=false)}{|\mathcal{W}_t|}
\]

代码默认取 \(W=30s\)、\(M=5\)。网络状态不是由单次失败直接决定，而采用带迟滞的状态转移：

- 连续连接失败次数达到 \(K_f=3\) 时进入 `OFFLINE`；
- 离线后的首次独立成功探测使状态进入 `RECOVERING`；
- 至少 \(K_r=3\) 次满足最小间隔的连续成功后恢复为 `STABLE`；
- `DEGRADED` 状态至少需要 \(K_d=2\) 次连续成功才能恢复；
- 规划延迟达到 \(20s\)、服务端错误、限流或规划超时会使服务质量降级，但服务端有响应仍说明网络可达，不能直接判定为断网。

该迟滞机制可抑制弱网抖动导致的频繁控制权切换。

## 7. 控制权状态机

```mermaid
stateDiagram-v2
    [*] --> CLOUD
    CLOUD --> HANDOVER: 云端规划不可用/网络离线
    HANDOVER --> LOCAL: 准入通过且动作已结算、检查点安全、UI 已刷新
    HANDOVER --> SAFE_WAIT: 准入失败或存在未决副作用
    LOCAL --> SYNC: 网络恢复
    SYNC --> CLOUD: ACK 完整且候选计划校验通过
    SYNC --> SAFE_WAIT: 同步冲突/ACK 不完整/副作用未决
    CLOUD --> COMPLETED: 任务完成证据成立
    LOCAL --> COMPLETED: 任务完成证据成立
    CLOUD --> ABORTED: 不可恢复错误
    LOCAL --> ABORTED: 不可恢复错误
    SAFE_WAIT --> HANDOVER: 本地接管条件重新满足
    SAFE_WAIT --> SYNC: 网络恢复且可同步
```

### 7.1 云端到本地

本地接管的准入条件建模为：

\[
Admit_L=U\land W\land F\land C_k\land B\land R
\]

其中：

- \(U\)：网络离线或云端规划服务确实不可用；
- \(W\)：完整用户目标与任务类型通过本地白名单，而非仅匹配当前动作前缀；
- \(F\)：当前 UI 观测新鲜且可识别；
- \(C_k\)：存在安全检查点；
- \(B\)：无飞行动作、无未决副作用；
- \(R\)：本地重试预算尚未耗尽。

控制权切换先进入 `HANDOVER` 并令 \(c_t=NONE\)，然后递增控制器纪元 \(e_t\)。只有所有条件满足后才设置 \(c_{t+1}=LOCAL\)。这避免云端和端侧同时控制设备。

### 7.2 本地到云端

网络恢复后系统不能直接设置为云端控制，而应按以下顺序执行：

\[
LOCAL\rightarrow SYNC\rightarrow CLOUD
\]

进入 `SYNC` 后冻结动作，上传尚未被云端确认的事件和动作账本；只有收到覆盖完整批次的 ACK、解决同步冲突、校验云端候选计划且不存在未决高风险副作用后，才能恢复云端控制。

## 8. 动作安全约束

风险等级集合为：

\[
R=\{LOW,MEDIUM,HIGH\}
\]

安全管理器对候选动作计算：

\[
d_t=\pi_S(x_t,a_t,n_t)
\]

其中：

\[
d_t\in\{ALLOW,REQUIRE\_CONFIRMATION,BLOCK,SAFE\_WAIT\}
\]

动作被允许的必要条件为：

\[
Allow(a_t)\Rightarrow
V_{state}\land V_{epoch}\land V_{plan}\land Pre(a_t,o_t)
\land Privacy(a_t)\land NoDuplicate(a_t)
\]

各风险等级的主要策略为：

| 风险等级 | 稳定网络 | 降级/恢复中 | 离线 |
|---|---|---|---|
| LOW | 前置条件与版本有效即可执行 | 可按策略执行 | 仅限白名单允许范围 |
| MEDIUM | 按可逆性和授权执行 | 不可逆动作进入安全等待 | 仅当动作可逆且用户明确授权时允许 |
| HIGH | 需要云端审查或一次性用户确认 | 安全等待 | 禁止执行并进入安全等待 |

一次性确认令牌与动作类型、目标、参数、计划版本、控制器纪元和状态版本绑定，并具有有效期，使用后立即失效。因此旧确认不能授权新状态下的不同动作。

## 9. 动作账本与幂等模型

对于可能产生持久副作用的动作，系统建立 Action Ledger。动作状态集合为：

\[
L=\{INTENDED,ISSUED,CONFIRMED,FAILED,UNKNOWN,COMPENSATED,CANCELLED\}
\]

主要合法转移包括：

\[
INTENDED\rightarrow ISSUED\rightarrow
\begin{cases}
CONFIRMED\\
FAILED\\
UNKNOWN
\end{cases}
\]

若动作结果为 `UNKNOWN`，则该动作被加入未决副作用集合。在确认其结果之前，系统禁止语义等价动作再次执行：

\[
\exists a_i:\ semanticKey(a_i)=semanticKey(a_t)
\land status(a_i)\in\{ISSUED,CONFIRMED,UNKNOWN\}
\Rightarrow d_t=SAFE\_WAIT
\]

该机制用于避免断网重试、进程重启或 ACK 丢失时重复发送消息、重复提交或重复修改系统状态。

## 10. 持久化与增量同步模型

每次语义状态变化均生成事件并递增状态版本：

\[
v_{t+1}=v_t+1
\]

纯调试性质的 Action Trace 不改变语义版本；任务状态转移、Action Ledger 更新和同步状态变化则写入 SQLite 并参与版本演进。

设云端最后确认的状态版本为 \(v_{ack}\)，设备当前版本为 \(v_t\)，则同步包只包含未确认增量：

\[
\Delta E_t=\{e_i\mid v_{ack}<version(e_i)\le v_t\}
\]

同步包可表示为：

\[
Pkg_t=\langle taskId,v_{ack},v_t,\Delta E_t,x_t^{snapshot},\Delta L_t,o_t\rangle
\]

其中 \(\Delta L_t\) 为未同步的动作账本增量。同步成功需满足：

\[
ack.acceptedStateVersion=v_t
\]

且：

\[
IDs(\Delta E_t)\subseteq ack.acceptedEventIds
\]

若 ACK 丢失，设备使用原批次 ID 和 outbox 中的原始内容重传。云端在同一 SQLite 事务中保存状态、批次指纹和 ACK，服务重启后仍可返回原 ACK。设备先处理未确认批次，再上传其后产生的事件。

## 11. 任务状态转移函数

综合规划、执行、观察和安全决策，任务状态转移写为：

\[
x_{t+1}=T(x_t,n_t,p_t,a_t,b_{t+1},d_t,ack_t)
\]

其核心规则如下：

1. 若 \(d_t=ALLOW\)，执行一个原子动作并等待观察器结算；
2. 若动作成功且步骤完成，则将步骤记为 `COMPLETED` 并激活下一步骤；
3. 若动作后 UI 有变化但步骤未完成，则增加当前语义步骤尝试次数，而不能误判为成功；
4. 若失败、无进展或尝试次数超过阈值，则触发云端修复计划；本地控制下云端不可用时进入 `SAFE_WAIT`；
5. 若观察器结果不确定或执行器异常，则动作账本进入 `UNKNOWN`，并阻止可能重复的副作用；
6. 仅当任务级完成证据成立时进入 `COMPLETED`；
7. 当错误不可恢复或用户拒绝继续时进入 `ABORTED`。

## 12. 多目标优化模型

Adaptive-Agent 的设计目标不是单独追求任务成功率，而是在安全前提下联合考虑成功率、时延、云端调用、传输开销和重复副作用。可将单任务代价表示为：

\[
J=\alpha(1-S)+\beta L+\gamma C_{cloud}+\delta B_{tx}
+\eta N_{replan}+\mu R_{unsafe}+\nu R_{duplicate}
\]

其中：

- \(S\in\{0,1\}\)：任务是否成功；
- \(L\)：端到端完成时延；
- \(C_{cloud}\)：云端模型调用及 token 成本；
- \(B_{tx}\)：设备与云端之间的数据传输量；
- \(N_{replan}\)：重规划次数；
- \(R_{unsafe}\)：不安全动作惩罚；
- \(R_{duplicate}\)：重复副作用惩罚；
- \(\alpha,\beta,\gamma,\delta,\eta,\mu,\nu\) 为权重。

实际系统采用安全优先的约束式目标，而非允许性能收益抵消安全风险：

\[
\min \ \alpha(1-S)+\beta L+\gamma C_{cloud}+\delta B_{tx}+\eta N_{replan}
\]

满足：

\[
R_{unsafe}=0,\qquad R_{duplicate}=0
\]

以及版本一致性、动作前置条件、单控制器、单飞行动作、白名单和风险策略等硬约束。

需要说明的是，上述目标函数是对当前实现的形式化抽象。现有代码通过状态机、阈值和规则策略近似求解，并未运行一个显式的数值优化器。

## 13. 系统运行算法

```text
输入：用户目标 g、任务类型 type、任务参数 params
输出：任务完成、终止或安全等待

1. 初始化任务状态、目标事实、SQLite 快照和网络监测器。
2. 若采用 edge_only 方法，则执行本地准入；否则请求云端完整剩余计划。
3. 循环执行：
   3.1 获取新鲜截图、UI 语义和网络状态。
   3.2 若云端不可用：
       - cloud_only：保持等待；
       - naive_failover：直接进入基线本地模式；
       - full：进入 HANDOVER，检查白名单、安全检查点、飞行动作和副作用后接管。
   3.3 若处于 LOCAL 且网络恢复，进入 SYNC，完成增量同步和计划校验。
   3.4 从当前控制器取得一个语义步骤，由执行器生成一个原子动作。
   3.5 校验版本、前置条件、隐私、重复副作用和风险策略。
   3.6 执行动作，保存 Action Trace/Action Ledger，并由观察器比较前后界面。
   3.7 根据结构化观测更新步骤、目标事实、重试次数和任务状态。
   3.8 若有任务级完成证据则完成；若需修复则重规划；若条件不安全则 SAFE_WAIT。
```

## 14. 实验方法对应关系

当前代码提供四种受控实验方法，可用于消融实验：

| 方法 | 控制策略 | 建模意义 |
|---|---|---|
| `cloud_only` | 始终依赖云端，云端不可用时等待 | 验证纯云方案的可用性和时延 |
| `edge_only` | 通过准入后由端侧执行 | 验证纯端侧能力上限 |
| `naive_failover` | 云端失败后直接本地接管，恢复后直接返回 | 验证缺少安全切换与同步机制的影响 |
| `full` | 完整状态机、白名单、安全门、持久化和同步 | Adaptive-Agent 完整方案 |

建议至少统计任务成功率、平均完成时间、P95 时延、云端调用次数、token 数、传输量、重规划次数、离线续行成功率、重复副作用次数、安全等待次数和恢复同步成功率。

## 15. 模型与代码的对应关系

| 建模对象 | 主要实现位置 |
|---|---|
| 原始规划—执行—观察—重规划闭环 | `agent/eco.py` |
| 任务、计划、动作、观测和风险数据结构 | `adaptive/models.py` |
| 任务状态持久化、事件和 Action Ledger | `adaptive/storage.py` |
| 网络滑动窗口与迟滞状态机 | `adaptive/connectivity.py` |
| 云端规划、本地 Mini-Planner 和计划校验 | `adaptive/planners.py`、`adaptive/rpc_planner.py` |
| 云/端控制权切换和同步状态机 | `adaptive/orchestrator.py`、`adaptive/handover.py` |
| 动作安全门和一次性确认 | `adaptive/safety.py` |
| 动作执行结算、失败与升级判定 | `adaptive/execution.py` |
| 白名单本地准入 | `adaptive/whitelist.py`、`config/task_whitelist.yaml` |
| 增量同步包、ACK 与 HTTP/RPC 同步 | `adaptive/sync.py`、`adaptive/sync_server.py` |
| 自适应执行循环 | `adaptive/cli.py` |
| RPC 云端规划、健康探测和同步服务 | `rpc_runtime/cloud_service.py` |

## 16. 本章小结

本文将 Adaptive-Agent 建模为一个网络状态驱动、风险约束下的分层闭环决策系统。云端规划器负责完整的长程规划，端侧执行器和观察器形成原子级“执行—验证”闭环；在云端不可用时，系统通过白名单、安全检查点和风险策略决定是否允许本地 Mini-Planner 接管；网络恢复后，再通过版本化增量同步和候选计划校验恢复云端控制。该模型将任务成功、运行效率、隐私、安全性和弱网可用性统一到同一套状态与约束框架中，并与当前代码中的状态机、持久化、动作账本和同步机制逐项对应。
