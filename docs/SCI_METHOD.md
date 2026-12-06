# Turnike Software Carbon Intensity (SCI) Methodology

This document defines the energy, carbon, and compute-credit accounting methodology implemented in `report/sci.py` for **Turnike**, following the **Green Software Foundation (GSF) Software Carbon Intensity (SCI) specification (ISO/IEC 21031:2024)**.

Whenever a parameter cannot be measured directly inside the CI job or on the GPU host, we adopt a **conservative lower-bound estimate** so that energy and carbon savings are never overstated. Every figure below is explicitly tagged **`MEASURED`** (read from a real record or log), **`ESTIMATED`** (a literature or vendor constant) or **`NOT MEASURED`** (a hypothetical configuration kept only for comparison), with its provenance or public source URL. The measured values come from `docs/MEASUREMENTS.md` (19 real DecisionRecords from MRs !3–!8 and `.turnike/server.log`); regenerate them with the commands listed there.

---

## 1. SCI Formula and Functional Units ($R$)

Per **ISO/IEC 21031:2024** ([GSF SCI Specification](https://sci.greensoftware.foundation/), [ISO/IEC 21031](https://www.iso.org/standard/86612.html)), the Software Carbon Intensity score is:

$$\text{SCI} = \frac{(E \times I) + M}{R}$$

where:
- **$E$** is the operational energy consumed within the software boundary, in **$\text{kWh}$** ($\text{E}_{\text{kWh}} = \text{E}_{\text{J}} / 3{,}600{,}000$).
- **$I$** is the location-based grid carbon intensity in **$\text{gCO}_2\text{e}/\text{kWh}$**. Because single gate decisions are small, we report carbon in both **$\text{mgCO}_2\text{e}$** ($\text{E}_{\text{J}} \times I / 3{,}600$) and **$\text{gCO}_2\text{e}$**.
- **$M$** is the amortized embodied carbon of the hardware in **$\text{gCO}_2\text{e}$** (or $\text{mgCO}_2\text{e}$) over the execution window $\Delta t$:
  $$M = TE \times \frac{\Delta t}{EL} \times \frac{RR}{TR}$$
- **$R$** is the functional unit. We compute and report two complementary views:
  1. **Per Gate Decision ($R = 1\text{ gate decision}$):** Evaluates the marginal carbon footprint of a single entry or exit check.
  2. **Per Merge Request ($R = 1\text{ MR}$):** Aggregates all gate decisions sharing the same `mr_iid` to measure full-lifecycle governance cost per merge request.

---

## 2. Operational Energy ($E$) Across the Five Configurations

### (a) Rules-Only Baseline (`rules_only`)
Deterministic YAML policy + AST expression evaluation (`gate/policy.py`, `gate/rules.py`) without calling a neural model:
- **Latency ($\Delta t$):** $\approx 0.001\text{ s}$ ($1\text{ ms}$) — **`ESTIMATED`** (upper bound from the policy unit tests' total runtime, not a per-decision timing).
- **Power draw ($P$):** $15.0\text{ W}$ (2 vCPU runner share, CCF method as in `(d)`) — **`ESTIMATED`**.
- **Energy per decision ($E_{\text{rules}}$):** $15.0\text{ W} \times 0.001\text{ s} = \mathbf{0.015\text{ J}}$ ($\approx 0\text{ J}$) — **`ESTIMATED`**.

### (b) Turnike on Local GPU (`turnike_local_gpu`)
`turnike-9b-gate1-fp8` (FP8) served by `server/app.py` on the local NVIDIA GeForce RTX 5060 Ti (16 GB), reached by CI through a tunnel:
- **Latency ($\Delta t$), server-side** (`latency_ms`: model pass + NVML sampling inside `/v1/decide`; excludes network, tunnel and CI job overhead) — **`MEASURED`**:
  - 19 real DecisionRecords: min $271\text{ ms}$, median $\mathbf{374\text{ ms}}$, p95 / max $739\text{ ms}$.
  - `.turnike/server.log`, CI requests through the tunnel: exit (3 questions) median $419\text{ ms}$, p95 $739\text{ ms}$ ($n = 7$); entry (1 question) median $359\text{ ms}$, p95 $538\text{ ms}$ ($n = 15$). Local evaluation requests are faster (exit median $202\text{ ms}$, p95 $419\text{ ms}$, $n = 120$). The first request after a server start takes $1.7\text{–}3.2\text{ s}$.
  - `report/sci.py` writes the median `latency_ms` of the records it summarises into `sci.json` (assumption `turnike_gpu_latency_s`, Pages `timing.turnike_ms`), tagged `MEASURED`; with no record latency it writes `null` / `UNKNOWN`, never a constant.
- **Runtime energy (`energy_j`):** Sampled per request via NVIDIA Management Library (`pynvml.nvmlDeviceGetPowerUsage` in `server/energy.py`) at the start and end of inference, GPU only:
  $$E_{\text{measured}} = \frac{P_{\text{start}} + P_{\text{end}}}{2} \times \Delta t$$
  This value is stored in each `DecisionRecord.energy_j` — **`MEASURED`** (a two-sample approximation). Over the 19 real records: min $\mathbf{2.01\text{ J}}$, median $\mathbf{2.84\text{ J}}$, mean $\mathbf{3.91\text{ J}}$, max $\mathbf{15.77\text{ J}}$, no null values.
- **Fallback for `energy_j: null`:** `report/sci.py` counts a missing value in `null_count` and imputes the mean of the measured records in the batch. Only when no record in the batch has a measurement does it fall back to $\mathbf{27.0\text{ J}}$ ($0.165\text{ s} \times 163.6\text{ W}$, near the RTX 5060 Ti $180\text{ W}$ rated TDP, [NVIDIA RTX 5060 Family Specs](https://www.nvidia.com/en-us/geforce/graphics-cards/50-series/rtx-5060-family/)) — **`ESTIMATED`**, a full-TDP upper bound about $7\times$ the measured mean, which overstates Turnike's own cost and so understates net savings. It was not used for the real records.

### (c) Turnike on Serverless GPU (`turnike_serverless_gpu`)
`Turnike-JEV-9B` deployed on a scale-to-zero serverless GPU container (e.g., RunPod / Modal with an NVIDIA L4 $72\text{ W}$ TDP or A10G $150\text{ W}$ TDP):
- **Active inference energy:** $0.20\text{ s}$ active pass $\times 100.0\text{ W}$ (GPU + host vCPU/DRAM share) $\times 1.10\text{ PUE}$ ([Google Cloud Data Center PUE](https://www.google.com/about/datacenters/efficiency/), [NVIDIA L4 Specs](https://www.nvidia.com/en-us/data-center/l4/)) $= 22.0\text{ J}$ — **`ESTIMATED`**.
- **Cold-start and idle-tail amortization:** Model weight loading takes $14.3\text{ s}$ (**`MEASURED`**, local load, `load_s` in `eval/meta_9b-fp8-canon-perm-qtext.json`; not measured on a serverless host). Assuming a cold start ($14.3\text{ s} \times 50\text{ W} = 715\text{ J}$) plus a short scale-down idle tail ($5\text{ s} \times 29\text{ W} = 145\text{ J}$) amortized over $N = 20$ decisions per container lifecycle adds $\approx 43.0\text{ J}$ per decision — **`ESTIMATED`**.
- **Total per decision ($E_{\text{serverless}}$):** $22.0\text{ J} + 43.0\text{ J} = \mathbf{65.0\text{ J}}$ — **`ESTIMATED`**.

### (d) Turnike 0.8B on CI Runner CPU (`turnike_cpu_08b`) — **`NOT MEASURED`**
A hypothetical CPU fallback running a 0.8B model inside the GitLab CI job. **No 0.8B CPU run exists in this project**; the row is kept in `sci.json` only as a comparison point and every number in it is assumed:
- **Latency ($\Delta t$):** $4.0\text{ s}$ on a 2-vCPU GitLab hosted runner — **`NOT MEASURED`** (assumption).
- **Runner CPU power share ($P$):** GitLab `saas-linux-small-amd64` hosted runners execute on Google Cloud `n2d-standard-2` instances (2 vCPU AMD EPYC Milan, 8 GB RAM; [GitLab Hosted Runners Docs](https://docs.gitlab.com/ci/runners/hosted_runners/linux/)). Using the [Cloud Carbon Footprint Methodology](https://www.cloudcarbonfootprint.org/docs/methodology/) ($4.7\text{ W/vCPU}$ at full load $\times 2\text{ vCPU} = 9.4\text{ W}$, plus $8\text{ GB} \times 0.38\text{ W/GB} = 3.04\text{ W}$ DRAM, $\times 1.10\text{ PUE} \approx 13.7\text{–}15.0\text{ W}$), we use $15.0\text{ W}$ — **`ESTIMATED`**.
- **Energy per decision ($E_{\text{cpu\_08b}}$):** $15.0\text{ W} \times 4.0\text{ s} = 60.0\text{ J}$ — **`NOT MEASURED`** (follows from the assumed latency).

### (e) Un-Gated Frontier LLM Agent Flow Run (`frontier_agent_run`)
A full GitLab Duo background agent flow run that Turnike's **entry gate prevents** when it returns `BLOCK` (an entry `ESCALATE` only defers it, see Section 4):
1. **GitLab Hosted Runner Job Energy ($E_{\text{runner}}$):**
   - **Job duration:** $72\text{–}77\text{ s}$ (midpoint $\mathbf{75.0\text{ s}}$) on a 2-vCPU, 8 GB GitLab hosted runner, consuming **$\mathbf{2.5}\text{ GitLab credits}$** — **`MEASURED`** in this project (job durations and the Duo billing counter; constants in `report/sci.py`, not re-measured in `docs/MEASUREMENTS.md`).
   - **Runner power:** Because the runner alternates between local CLI/git execution and waiting on streaming LLM responses ($\sim 50\%$ average CPU load), we use a conservative $10.0\text{ W}$ average power draw (including DRAM and PUE $1.10$): $75.0\text{ s} \times 10.0\text{ W} = \mathbf{750.0\text{ J}}$ — **`ESTIMATED`**.
2. **Frontier LLM Multi-Turn Inference Energy ($E_{\text{llm}}$):**
   - Peer-reviewed and vendor benchmarks for frontier LLM inference:
     - **Luccioni et al. (2024)**, *Power Hungry Processing: Watts Driving the Cost of AI Deployment?* ([ACM FAccT 2024 / arXiv:2311.16863](https://arxiv.org/abs/2311.16863)): $\sim 0.047\text{ Wh}$ ($\approx 170\text{ J}$) per short single-turn generation.
     - **Samsi et al. (2023)**, *From Words to Watts: Benchmarking the Energy Costs of Large Language Model Inference* ([IEEE HPEC 2023 / arXiv:2310.03003](https://arxiv.org/abs/2310.03003)): $3\text{–}4\text{ J}$ per output token on 65B+ models ($\sim 3{,}000\text{ J}$ for $1{,}000$ output tokens across a multi-step agent loop).
     - **Epoch AI (2025)**, *How much energy does ChatGPT use?* ([Epoch AI Analysis](https://epoch.ai/gradient-updates/how-much-energy-does-chatgpt-use)): $\sim 0.30\text{ Wh}$ ($1{,}080\text{ J}$) for a single median chat query, and $1{,}800\text{–}3{,}600\text{ J}$ for long-context coding/agent turns.
   - **Conservative lower bound adopted:** Rather than using the $1{,}800\text{–}3{,}000\text{ J}$ multi-turn literature estimate, we set $E_{\text{llm}} = \mathbf{750.0\text{ J}}$ ($\approx 0.21\text{ Wh}$ across all agent turns in one flow run) — **`ESTIMATED`**.
3. **Total Energy per Frontier Agent Flow Run ($E_{\text{frontier}}$):**
   $$E_{\text{frontier}} = 750.0\text{ J (runner)} + 750.0\text{ J (LLM)} = \mathbf{1{,}500.0\text{ J}}\quad (0.4167\text{ Wh})$$
   — **`ESTIMATED`** (runner: $75\text{ s} \times 10\text{ W}$; LLM: lower bound from Luccioni et al. 2024, Samsi et al. 2023 and Epoch AI 2025 above). Never metered.

---

## 3. Grid Carbon Intensity ($I$) and Embodied Emissions ($M$)

### Grid Carbon Intensity ($I$, $\text{gCO}_2\text{e}/\text{kWh}$)
Default regional intensities are taken from yearly location-based averages published by **Ember** ([Ember Electricity Data Explorer](https://ember-energy.org/data/electricity-data-explorer/)), **Electricity Maps** ([Electricity Maps App](https://app.electricitymaps.com/)), and **Google Cloud Region Carbon Data** ([GCP Region Carbon](https://cloud.google.com/sustainability/region-carbon)):

| Region Key | Location / Role in Turnike | $I$ ($\text{gCO}_2\text{e}/\text{kWh}$) | Tag | Source & Justification |
|---|---|---:|---|---|
| `us-east1` | GitLab.com SaaS Hosted Runners (South Carolina, USA) | **479.0** | `ESTIMATED` | [GitLab.com SaaS Architecture](https://docs.gitlab.com/ee/user/gitlab_com/index.html) hosts default Linux runners in GCP `us-east1` (SERC grid, [GCP Region Carbon](https://cloud.google.com/sustainability/region-carbon)). |
| `tr` | Türkiye (Local RTX 5060 Ti Dev/Tunnel Host) | **441.0** | `ESTIMATED` | [Ember Yearly Electricity Data — Türkiye](https://ember-energy.org/data/electricity-data-explorer/). |
| `us-central1` | Serverless GPU Default (Iowa, USA) | **386.0** | `ESTIMATED` | [GCP Region Carbon (`us-central1`)](https://cloud.google.com/sustainability/region-carbon). |
| `eu-central1` | Frankfurt, Germany (EU Cloud Region) | **344.0** | `ESTIMATED` | [Ember Yearly Electricity Data — Germany](https://ember-energy.org/data/electricity-data-explorer/). |
| `eu-west1` | Belgium (Low-Carbon EU Region) | **148.0** | `ESTIMATED` | [GCP Region Carbon (`europe-west1`)](https://cloud.google.com/sustainability/region-carbon). |
| `global` | World Average Grid Intensity | **475.0** | `ESTIMATED` | [Ember Global Electricity Review](https://ember-energy.org/data/electricity-data-explorer/). |

`report/sci.py` selects $I$ via `--region` or `TURNIKE_GRID_REGION` (default: `tr` for local host comparison, or any region key above) and allows an exact numeric override via `TURNIKE_GRID_G_PER_KWH`.

### Embodied Carbon ($M$)
Using public hardware manufacturing coefficients from **Boavizta** ([Boavizta Documentation](https://doc.boavizta.org/)) and **Cloud Carbon Footprint** ([CCF Embodied Emissions](https://www.cloudcarbonfootprint.org/docs/methodology/#embodied-emissions)) over a 4-year lifespan ($EL = 126{,}144{,}000\text{ s}$):
- **Local GPU slice:** $TE_{\text{gpu\_slice}} \approx 150\text{ kgCO}_2\text{e} \implies 1.189\text{ mgCO}_2\text{e}/\text{s}$ (**`ESTIMATED`** rate). `report/sci.py` multiplies this rate by **each record's measured `latency_ms`** (**`MEASURED`**) and averages over the records. A record without a usable latency (none reported, or fail-closed) gets the median latency of the records that have one. Only when no record has a latency does it fall back to the documented $0.196\text{ mgCO}_2\text{e}$ ($0.165\text{ s}$ window), tagged **`ESTIMATED`**. The method, the mean seconds and the tag are written to `sci.json` under `detail.embodied_local_gpu`. On the 19 real records (mean latency $0.410\text{ s}$): $M = \mathbf{0.487\text{ mgCO}_2\text{e}}$ per decision. Before this change the fixed $0.196\text{ mgCO}_2\text{e}$ was used. The serverless row keeps its fixed $0.654\text{ mgCO}_2\text{e}$ (**`ESTIMATED`**, no serverless run exists).
- **2-vCPU Cloud Runner slice:** $TE_{\text{server}} \approx 1{,}200\text{ kgCO}_2\text{e} \times (2 / 64) \implies 0.297\text{ mgCO}_2\text{e}/\text{s}$ ($\approx 1.19\text{ mgCO}_2\text{e}$ for the hypothetical $4\text{ s}$ CPU fallback, **`NOT MEASURED`**; $\approx 25.0\text{ mgCO}_2\text{e}$ for a $75\text{ s}$ frontier run including accelerator share, **`ESTIMATED`**).
- Both operational carbon ($E \times I$) and embodied carbon ($M$) are reported separately in `sci.json` so reviewers can inspect operational-only ($M=0$) or total $\text{SCI}$.

---

## 4. Prevented-Run, Deferred-Run and Early-Exit Accounting

1. **Entry-Stage Prevented Runs (`stage == "entry"` and `decision == "BLOCK"`):**
   - The entry gate runs *before* the frontier agent is invoked. When it outputs `BLOCK` (e.g., prompt injection), the flow stops and the frontier agent never runs.
   - **Avoided cost per prevented run:** $75.0\text{ s}$ runner time, $2.5\text{ GitLab credits}$, and $1{,}500.0\text{ J}$ gross energy.
   - **Net energy saved:** $\max(0,\; N_{\text{prevented}} \times 1{,}500.0\text{ J} - \sum E_{\text{turnike}})$.
   - Reported as top-level `prevented_runs` and `detail.prevented_frontier`; the design record sets `saved_credits = 2.5` only for these, and the Pages `sci.json` reports them as `run.flows_blocked_at_entry`.
2. **Entry-Stage Deferred Runs (`stage == "entry"` and `decision == "ESCALATE"`):**
   - The flow is held for a person. The agent has not run yet, but once a person approves the hold (`turnike-approve-entry`) or fixes the cause and mentions the flow again, the agent runs at full cost. A deferred run is therefore **not** a prevented run.
   - Counted separately as top-level `deferred_runs` and `detail.deferred_frontier` (`counted_as_saved: false`); no credits, runner seconds or joules are claimed for it. The design record carries `deferred: true` and `saved_credits = 0`; the Pages `sci.json` reports `run.flows_deferred_at_entry`, and the console and the MR receipt show it as *deferred*, never as *saved*.
3. **Exit-Stage Early Exits (`stage == "exit"` and `decision in {"BLOCK", "ESCALATE"}`):**
   - At the exit stage, the frontier agent has already generated its proposal. We **never** count exit-stage blocks as prevented frontier agent runs.
   - Instead, blocking or escalating an unsafe/contradicted action at the exit gate prevents the executor from pushing a bad commit that would trigger a wasted downstream CI pipeline re-run (smoke + unit test + SAST + secret detection, estimated conservatively at $30\text{ s} \times 12\text{ W} = 360\text{ J}$). This is reported solely under `detail.early_exit` and excluded from top-level `prevented_runs` and `joules_saved`.

---

## 5. Claims Policy: What We May and May Not State

### Permissible Statements (Backed by Evidence)
- *"On the real platform runs (19 decisions, MRs !3–!8), the gate model `turnike-9b-gate1-fp8` (FP8, RTX 5060 Ti) took a median of $374\text{ ms}$ server-side per decision (range $271\text{–}739\text{ ms}$) and $2.84\text{ J}$ of GPU energy (mean $3.91\text{ J}$, range $2.0\text{–}15.8\text{ J}$), sampled via NVML (`MEASURED`, GPU only)."*
- *"Each entry-stage `BLOCK` stops the workflow before the Duo frontier agent starts, saving $2.5\text{ GitLab credits}$ and $72\text{–}77\text{ s}$ of hosted runner wall-clock time (`MEASURED` per the project's billing and job logs), which corresponds to an estimated $\ge 1{,}500\text{ J}$ ($\sim 0.18\text{–}0.20\text{ gCO}_2\text{e}$) per prevented run under conservative literature bounds (`ESTIMATED`)."*
- *"On those 19 decisions, 2 entry `BLOCK`s prevented 2 frontier runs (staged injection MRs); net of Turnike's own measured $74.3\text{ J}$ this is an estimated $2{,}926\text{ J}$ ($0.36\text{ gCO}_2\text{e}$ at $441\text{ gCO}_2\text{e/kWh}$) (`ESTIMATED`). SCI per decision on the local GPU: $0.966\text{ mgCO}_2\text{e}$ = $0.479$ operational (measured $E$ $\times$ estimated $I$) + $0.487$ embodied (estimated rate $\times$ measured latency)."*
- *"Each entry-stage `ESCALATE` defers the frontier run to a person; it is reported separately as deferred and is not counted as saved."*

### Prohibited Over-Claims (Never State)
- **Do not** count entry-stage `ESCALATE` decisions as prevented runs or as saved credits, time or energy: a person may approve the step and the agent then runs.
- **Do not** claim that exit-stage `BLOCK`/`ESCALATE` decisions saved frontier LLM inference energy or GitLab Duo credits (the agent already ran before the exit gate).
- **Do not** claim that the $1{,}500\text{ J}$ frontier energy figure was directly metered on proprietary cloud LLM hardware; always label the LLM inference watts/joules as **`ESTIMATED`** from peer-reviewed literature.
- **Do not** claim net energy savings when `prevented_runs == 0`; when no entry runs are prevented, Turnike adds its own small gate overhead (median $2.84\text{ J}$, mean $3.91\text{ J}$ of GPU energy per decision, `MEASURED`) in exchange for deterministic governance.
- **Do not** state any latency or energy figure for a 0.8B CPU fallback as measured: no such run exists (`NOT MEASURED`).
- **Do not** quote a single-pass benchmark latency as the platform latency; use the record-derived median that `sci.json` carries.
