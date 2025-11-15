---

# 📱 EcoAgent: An Efficient Device–Cloud Collaborative Multi-Agent Framework for Mobile Automation

EcoAgent is a **privacy-aware, efficient, and responsive** multi-agent framework designed for **Android/HarmonyOS mobile automation**.
Unlike traditional cloud-only mobile agents, EcoAgent introduces a **closed-loop device–cloud collaboration** mechanism that reduces cost, latency, and data transmission while maintaining high automation performance.

EcoAgent was proposed in our AAAI-26 submission:
**“EcoAgent: An Efficient Device-Cloud Collaborative Multi-Agent Framework for Mobile Automation.”**

---

## 🌟 Key Features

### 🔹 1. Device–Cloud Collaborative Multi-Agent Architecture

EcoAgent deploys:

* **Cloud-side Planning Agent** (LLM reasoning / long-horizon planning)
* **Device-side Execution Agent** (action generation + local tool execution)
* **Device-side Observation Agent** (lightweight verification + screen understanding)

This design enables:

* Lower latency
* Reduced cloud computation
* Privacy-preserving automation
* Closed-loop feedback for higher reliability

---

### 🔹 2. Dual-ReACT Reasoning

A novel hybrid reasoning approach:

* Cloud performs **high-level reasoning + plan generation**
* Device performs **low-cost verification + feedback**
* Supports **speculative decoding** and **adaptive cloud calls** to minimize token usage

This effectively compensates for constrained on-device model capacity.

---

### 🔹 3. Pre-Understanding Module (Device-Side)

A lightweight vision–language component that:

* Summarizes mobile screenshots into short descriptions
* Dramatically reduces device→cloud communication (text ≪ image)
* Preserves privacy (no raw screenshots sent)

---

### 🔹 4. Closed-Loop Execution

For every step:

1. Cloud generates an action plan
2. Device executes action
3. Device verifies success
4. Feedback sent to cloud only when needed (failure or uncertainty)

This avoids open-loop errors and reduces unnecessary cloud calls.

---

## 🧩 System Architecture

```
User → Cloud Planner (Dual-ReACT) → Device Executor
                      ↑                   ↓
            Device Observer ← Pre-Understanding
```

Cloud does “thinking”, device does “acting + checking”.

---

## ⚙️ Installation

### 1. Clone the repository

```bash
git clone https://github.com/<your_username>/EcoAgent.git
cd EcoAgent
```

---

## 🧱 Dependencies

### Python Environment

```bash
conda create -n ecoagent python=3.10
conda activate ecoagent
pip install -r requirements.txt
```

Key libraries:

* `torch` / `transformers`
* `fastapi` or `flask` (depending on your setup)
* `Pillow` / `numpy`
* `adbutils` or Huawei `hdc` (for HarmonyOS automation)

---

## 📱 Device Support

### Android

* Requires **ADB** (USB debugging enabled)
* Tested on **Google Pixel 6**, **AndroidWorld benchmark**

### HarmonyOS

* Requires **HDC**
* Supports real devices and Huawei DevEco virtual devices

---

## 🚀 Run EcoAgent

### 1. Start device-side services

```bash
python device_executor.py
python device_observer.py
```

### 2. Start cloud-side planning agent

```bash
python planner_client.py
```

### 3. Run EcoAgent main loop

```bash
python run.py
```

You can provide a goal:

```
Please enter your query: Open Meituan and search for “milk tea”
```

---

## 📊 Benchmark Results (AndroidWorld)

EcoAgent matches the success rate of full cloud agents (e.g., AppAgent, M3A) while:

* **↓ 94.3%** cloud calls
* **↓ 89.8%** data transferred
* **↓ 41–55%** latency
* **↓ cloud token cost** via dynamic gating + pre-understanding

---

## 📦 Project Structure

```
EcoAgent/
│
├── planner/                   # Cloud planning agent (Dual-ReACT)
├── executor/                  # Device execution agent (ADB/HDC actions)
├── observer/                  # Device observation & Pre-understanding
├── models/                    # Qwen-VL models / UI-TARS / Qwen3
├── configs/                   # Prompts, model configs
├── utils/                     # Shared tools (vision utils, decoding, logging)
├── run.py                     # Main entry point
└── README.md
```

---

## 🔬 Research Contributions

1. **First device–cloud collaborative mobile multi-agent system**
   achieving cloud-level success rates with much lower cost.

2. **Dual-ReACT**
   A novel reasoning strategy that offloads heavy reasoning to the cloud while enabling lightweight device verification.

3. **Device-side Pre-Understanding**
   Converts raw screenshots into concise text → massive communication & privacy improvements.

4. **Closed-loop multi-agent execution**
   Eliminates open-loop errors and unstable agent behavior.

5. **Extensive experiments on AndroidWorld**
   demonstrating competitive performance, reduced latency, and significant cost savings.

---

## 📜 Citation

```
@article{ecoagent2025,
  title={EcoAgent: An Efficient Device-Cloud Collaborative Multi-Agent Framework for Mobile Automation},
  author={Yi Biao, ...},
  year={2025}
}
```

---