<p align="center">
  <h1>EcoAgent: An Efficient Device–Cloud Collaborative Multi-Agent Framework for Mobile Automation</h1>
</p>

<p align="center">
  <!-- Arxiv -->
  <a href="https://arxiv.org/abs/2505.05440">
    <img src="https://img.shields.io/badge/arXiv-Paper-B31B1B.svg?style=for-the-badge&logo=arxiv">
  </a>

  <!-- License -->
  <a href="https://github.com/Yi-Biao/EcoAgent/blob/main/LICENSE">
    <img src="https://img.shields.io/badge/License-MIT-blue.svg?style=for-the-badge">
  </a>

  <!-- Python -->
  <img src="https://img.shields.io/badge/Python-3.12+-green.svg?style=for-the-badge&logo=python">
</p>




EcoAgent is a **privacy-aware, efficient, and responsive** multi-agent framework designed for **Android mobile automation**.
Unlike traditional cloud-only mobile agents, EcoAgent introduces a **closed-loop device–cloud collaboration** mechanism that reduces cost, latency, and data transmission while maintaining high automation performance.

---

## 🌟 Key Features

### 🔄 Closed-loop Device–Cloud Collaborative Multi-Agent Architecture

EcoAgent deploys:

* **Cloud-based Planning Agent** (LLM reasoning / long-horizon planning)
* **Device-based Execution Agent** (action generation + local tool execution)
* **Device-based Observation Agent** (lightweight verification + screen understanding)

This design enables:

* Lower latency
* Reduced cloud computation
* Privacy-preserving automation
* Closed-loop feedback for higher reliability

---

## 🧩 System Architecture

```
User → Cloud Planner (Dual-ReACT) → Device Executor
                      ↑                   ↓
            Device Observer ← Pre-Understanding
```

Cloud does “thinking”, device does “acting + verifying”.

---

## ⚙️ Installation

### Device-side

We have supported ShowUI, OS-Atlas, UI-Tars-1.5-7B as **Device Executor**.
#### 1️⃣ Download   

### Cloud-side

#### 1. Clone the repository

```bash
git clone https://github.com/Yi-Biao/EcoAgent.git
cd EcoAgent
```


#### 2. Python Environment

```bash
conda create -n ecoagent python=3.12
conda activate ecoagent
pip install -r requirements.txt
```


---

## 📱 Device Support

### Android

* Requires **ADB** (USB debugging enabled)
* Tested on **Google Pixel 6**, **AndroidWorld benchmark**

---

## 🚀 Run EcoAgent

### 1. Run EcoAgent main loop

```bash
python run.py
```

### 2. Choose the target device

```

```

### 3. Input the query

```
Please enter your query: Open Meituan and search for “milk tea”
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
@misc{yi2025ecoagentefficientedgecloudcollaborative,
      title={EcoAgent: An Efficient Edge-Cloud Collaborative Multi-Agent Framework for Mobile Automation}, 
      author={Biao Yi and Xavier Hu and Yurun Chen and Shengyu Zhang and Hongxia Yang and Fan Wu and Fei Wu},
      year={2025},
      eprint={2505.05440},
      archivePrefix={arXiv},
      primaryClass={cs.AI},
      url={https://arxiv.org/abs/2505.05440}, 
}
```

---