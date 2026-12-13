# 具身不凡 · Prime Lite 黑客松团队仓库

USTC Physical AI Open Hackathon 2026（2026-12-11 至 12-13，**12-13 上午 11:30 前提交材料**）。

## 架构总览（新人先看这里）

一句话概括：**主办方的大模型 API 负责想，PhysBrain 负责看，主控电脑负责动。** 运行时所有程序都在机器人主控电脑上，Windows 笔记本只用来写代码。

> **方案变更（2026-12-12）**：大脑从 Windows 上的 Claude Code 改为主办方提供的大模型 API：中国移动 MoMA 平台（广州移动提供），OpenAI 兼容接口，可选 DeepSeek、GLM、Qwen、Kimi、MiniMax 等 18 个模型，key 每组一个。改完以后：
> - 编排脚本、`lite_mcp_server` 和相机都在主控电脑上，运行时不再依赖 Windows 和主控之间的局域网连接；
> - `lite_mcp_server` 只监听本机即可，不用开防火墙、不用 token，也避开了从局域网访问时的 `421 Invalid Host header`；
> - Claude 当大脑留作升级项，进度够再做（见文末「以后：换 Claude 当大脑」）。

### 图 1：哪台机器连哪台

```mermaid
flowchart TB
    api["☁️ 主办方大模型 API<br/>中国移动 MoMA 平台，经外网访问<br/><b>大脑：决定下一步做什么</b>"]

    subgraph LAN["🏟️ 场馆局域网"]
        direction LR
        pc["🐧 机器人主控电脑<br/>Ubuntu + ROS2 + lite_mcp_server<br/>+ 我们的编排脚本<br/><b>小脑：把决定变成动作</b>"]
        pb["🔍 PhysBrain 服务器<br/>主办方提供，地址见接入卡<br/><b>眼睛：东西在图里哪儿</b>"]
    end

    subgraph robot["🤖 Prime Lite 真机"]
        cam["📷 头部深度相机、腕部相机"]
        arms["🦾 左臂、右臂、夹爪"]
    end

    win["💻 Windows 笔记本<br/>只写代码，不在运行链路里"]
    gh[("GitHub 团队仓库")]

    pc -->|"HTTPS：发文字状态<br/>收 JSON 决定"| api
    pc -->|"MCP：发一张图<br/>问“红色积木在哪”"| pb
    pc ---|"USB 线"| cam
    pc ---|"CAN 总线<br/>can0 左臂，can1 右臂"| arms
    win -->|"git push"| gh
    gh -->|"git pull"| pc
```

| 机器 | 上面跑什么 | 要连哪里 | 谁管 |
|---|---|---|---|
| 机器人主控电脑 | Ubuntu 24.04、ROS2 Jazzy、`lite_mcp_server`、我们的编排脚本 | 外网（主办方 API）、PhysBrain、真机（CAN、USB） | 我们 |
| 主办方大模型 API | DeepSeek、GLM、Qwen 等 18 个模型 | 被主控电脑访问 | 主办方 |
| PhysBrain 服务器 | 视觉定位大模型（8B） | 被主控电脑访问 | 主办方 |
| Windows 笔记本 | 写代码、查文档（可以用 Claude Code 辅助） | GitHub | 我们 |

注意：
- 主控电脑要同时能**上外网**（访问主办方 API）和**访问场馆局域网里的 PhysBrain**。[主办方 API 与 PhysBrain 检查](docs/最小验证.md)的第 1、2 步会测这两项。
- 主办方 API 的 key、PhysBrain 的地址和 token 只写在主控电脑的 `~/local_env.sh` 里，**不进 git、不发群**。

### 图 2：一条指令怎么一层层变成电机转动

越往下越快，也越"笨"：上层只管做决定，下层只负责执行得准、执行得稳。

```mermaid
flowchart TB
    task["🙋 任务输入<br/>block-lab 导出的 block-layout.json，或一句话"]
    orch["🧭 编排脚本（我们写）<br/>固定流程：读任务 → 问大脑 → 校验 → 调技能 → 记结果<br/><i>主控电脑</i>"]
    brain["🧠 主办方大模型 API<br/>只做选择题：下一步用哪个技能、参数是什么<br/><i>云端，每次数秒</i>"]
    skill["🧰 技能：locate、pick、place_block<br/>把好几个 MCP 调用串成一个完整动作<br/><i>主控电脑，一个技能几秒到几十秒</i>"]
    pbn["🔍 PhysBrain<br/>返回像素坐标<br/><i>约 0.1 秒</i>"]
    mcp["📡 lite_mcp_server<br/>检查指令是否安全，<br/>同一时刻只听一个指令来源，<br/>插值成平滑轨迹<br/><i>主控电脑，30 次/秒</i>"]
    ctrl["⚙️ 运控<br/>逆运动学（目标位置 → 各关节角度）+ 限速<br/><i>主控电脑，100 次/秒</i>"]
    motor["🦾 电机"]

    task --> orch
    orch <-->|"文字状态 → JSON 决定"| brain
    orch -->|"校验通过才调用"| skill
    skill -->|"结果"| orch
    skill <-->|"看"| pbn
    skill -->|"动"| mcp
    mcp --> ctrl --> motor
```

为什么分这么多层：大模型想一步要几秒，电机却需要每秒 100 次的稳定指令。所以大模型只在两个动作之间做决定，**它慢只会让动作之间多停一会儿，不会让动作本身卡顿**。

**大模型只做选择题，代码兜底。** 编排脚本把"目标、已经完成的、上一步的结果、可选的技能"写成文字发给大脑，大脑只回一个 JSON：用哪个技能、参数是什么、一句理由。脚本先校验：技能在白名单里、参数在范围内、前置条件满足（比如下层积木已经放好）。不过关就不执行，重问一次，还不行就停下来叫人。限幅写死在代码里，大脑说什么都越不过去。

### 名词小抄

| 名词 | 大白话 |
|---|---|
| 主办方 API | 主办方开放的大模型接口（中国移动 MoMA 平台），我们拿它当大脑。按 OpenAI 兼容格式调用，地址 `https://moma.cmecloud.cn/tokenplan/v1` |
| DSH | DeepSeek Harness，主办方配套的智能体软件，类似 Claude Code。可以配上主办方 API 使用，主办方的 lite-grasp 抓取技能就是为它写的 |
| 编排脚本 | 我们写的主程序：按固定流程问大脑、校验回答、调用技能、记录结果 |
| 白名单 | 大脑能选的技能和参数范围。不在白名单里的回答，脚本一律不执行 |
| MCP | 一种让程序调用工具的协议。`lite_mcp_server` 列出能调用的工具（比如 `move_pose_global`），技能按需调用 |
| ROS2 | 机器人软件框架。各模块之间靠它传消息。只装在主控电脑上 |
| DDS 域（`ROS_DOMAIN_ID`） | ROS2 的"频道号"，防止各队机器人互相串话。只能用 `select_domain.sh` 设置 |
| CAN 总线 | 主控电脑和电机之间的线。can0 接左臂，can1 接右臂 |
| 技能 | 把"拍照 → 定位 → 测距 → 移动"串成一个函数，供编排脚本调用 |
| 像素坐标 (u, v) | 目标在照片里的位置，单位是像素。配合深度才能换算成真实世界里的 3D 坐标 |
| `world_root` | 机器人自己的坐标系。相机看到的坐标要经过**标定**才能换算到这里 |
| 30 Hz / 100 Hz | 每秒 30 次 / 100 次。数字越大，动作越平滑 |

### 规矩

- 所有 ROS 侧代码和编排脚本**只在主控电脑上运行**。其他电脑只写代码，push 到 GitHub，主控电脑 pull 下来跑。
- 主办方代码 `lite_hackthon_repo` 是独立的私有仓库。**本仓库是公开的，它的代码和补丁都不能放进来**（diff 里会带上原代码）。我们对它的改动，留在机器人电脑上它自己的本地分支里。
- **同一时间只能有一套控制栈。** 之前 `downstream.state = FAULT` 就是因为 `lite_move_controller` 和 `lite_ik_node` 各起了两份。

## 感知、决策、执行：一块积木怎么搭上去

> 状态（2026-12-12）：设计稿。主办方 API 和 PhysBrain 的检查见 [docs/最小验证.md](docs/最小验证.md)；真机动作先走主办方 lite-grasp 的官方流程；布局检查已写（[harness/README.md](harness/README.md)），编排和其余积木技能还没写，相机标定还没做。
>
> **2026-12-12 更新**：调度改为由智能体软件（DSH、Qoder 等，接主办方 API）调用 skill，大模型负责长程规划和出错决策；下文的固定编排脚本降为兜底的 `build --auto`。定稿方案见 [docs/积木复现方案.md](docs/积木复现方案.md)。

### 分工

- **眼睛**：PhysBrain 1.5 视觉定位服务（主办方提供）回答"东西在图里的哪儿"；头部 RealSense 深度相机回答"离多远"；腕部相机在抓之前做精细对准。
- **大脑**：主办方大模型 API 回答"接下来做什么"：选下一块，出错时在重试、换另一只手、跳过、叫人之间做选择，向观众解释在做什么。
- **手**：技能把动作拆成 MCP 调用；`lite_mcp_server` 把每个目标插值成 30 Hz 动作流；运控层做逆解和限速后驱动电机。

### 图 3：搭一块积木，谁和谁说了什么

从上往下按时间顺序读。实线箭头是发请求，虚线箭头是返回结果。

```mermaid
sequenceDiagram
    autonumber
    actor U as 你
    participant O as 编排脚本
    participant B as 主办方 API（大脑）
    participant S as 技能
    participant P as PhysBrain（眼睛）
    participant R as 主控 MCP（小脑）

    U->>O: block-layout.json（目标布局）
    O->>B: 目标 + 已放好的块 + 可选技能
    B-->>O: {"skill": "place_block", "color": "red"}
    Note over O: 校验：红块的支撑（绿块、黑块）都已放好
    O->>S: locate("the red block")
    S->>R: get_camera_image 拍一张头部照片
    R-->>S: 照片（720p）
    S->>P: pb_locate(照片, "the red block")
    P-->>S: 像素坐标 (u, v) + 标注图
    S->>R: get_point_at_pixel(u, v) 测这个点有多远
    R-->>S: 相机坐标系里的 3D 点
    Note over S: 用标定结果换算到 world_root
    S->>R: pick：张爪 → 移到上方 → 下降 → 夹紧 → 抬起
    S->>R: place_block：移到绿、黑两块上方 → 下探到接触 → 松爪 → 抬起
    R-->>S: 每一步都查 get_status 等到位，查 held 确认夹住
    S-->>O: 成功，或者失败原因
    O->>B: 结果 + 新状态，下一步？
    B-->>O: {"skill": "done"}
    O-->>U: 完成
```

照片、像素坐标、3D 点都只在技能里流转，大脑只收文字摘要。大脑能不能看图要现场测（最小验证第 1 步的 `image`）：能看，就让它复核 PhysBrain 的标注图；不能看，也不影响主流程。

各步用到的工具：

| 步骤 | 工具 | 由谁提供 | 返回什么 |
|---|---|---|---|
| 想 | `/chat/completions` | 主办方 API | 一个 JSON 决定 |
| 看 | `get_camera_image(camera="head")` | 主控 MCP | 头部一帧 RGB，原生 720p |
| 找 | `pb_locate(图, target=...)` | PhysBrain MCP | 像素点 (u, v) + 标注图，约 0.1 s |
| 测 | `get_point_at_pixel(u, v)` | 主控 MCP | 深度 → 相机坐标系里的 3D 点 |
| 换 | 我们的代码 | 技能 | 用相机外参换到 `world_root` |
| 动 | `move_pose_*`、`set_gripper`、`close_gripper` | 主控 MCP | 下发目标；轮询 `get_status` 直到到位 |

### 组件

| 组件 | 跑在哪 | 输入 → 输出 | 节奏 | 状态 |
|---|---|---|---|---|
| 编排脚本 | 主控电脑 | 任务、技能结果 → 下一步调用哪个技能 | 每步一次 | 待实现；最小验证脚本 `scripts/brain_smoke.py` 已有 |
| 主办方大模型 API | 云端 | 文字状态 → JSON 决定 | 每次数秒，待实测 | 主办方提供，待验证 |
| 技能（locate、pick、place_block） | 主控电脑 | 目标名或坐标 → 3D 坐标、动作结果 | 一个技能几秒到几十秒 | 待实现。pick 和 place_block 优先复用主办方的 lite-grasp（已在同款机器人上实测过），它留在主控电脑上的主办方仓库里，不复制进本仓库 |
| PhysBrain 1.5 视觉定位（8B） | 主办方 GPU 服务器（局域网） | 一张图 + 一个目标名 → 像素点 + 标注图 | 约 0.1 s，每组 1 并发 | 主办方提供 |
| 头部 RealSense D435i 深度 | 机器人主控电脑 | 像素 (u,v) → 相机坐标系 (x,y,z) | 每次调用触发一帧 | 主办方提供，需按 RealSense 头部启动 |
| `lite_mcp_server` 运动与夹爪工具 | 机器人主控电脑 | 目标位姿或关节角 → 30 Hz 动作流 | 30 Hz | 主办方提供 |
| 运控（`lite_move_controller` 等） | 机器人主控电脑 | 30 Hz 目标 → 电机指令 | 100 Hz | 主办方提供 |

### 搭一块积木的流程

1. 编排脚本读 `block-layout.json`，把目标和当前状态发给大脑，问下一步。
2. 大脑回 `{"skill": "place_block", "color": "red"}`。脚本先校验：红块的支撑块都已放好，才往下走。
3. `locate`：取头部一帧，交给 PhysBrain 定位，用深度换成 3D 点，再换到 `world_root`。
4. `pick`：抓起积木。复用 lite-grasp：用腕部相机做三角测量对准，下探时靠关节力矩判断接触，靠夹爪反馈确认夹住。
5. `place_block`：目标位置由布局坐标经"底板 → 机器人"标定换算出来。第二层的块用 lite-grasp 的 `place_block` 摞到下层块上：下探到接触 → 低力松爪 → 抬起。
6. 结果回给编排脚本，再问大脑。失败时，大脑在重试、换另一只手、跳过、叫人之间选一个。

### 为什么这样设计

- **大模型只做选择题，代码兜底。** 大脑的回答必须是白名单里的技能，参数必须在范围内，否则不执行。大模型偶尔会答错或不按格式答，这一层保证它答错时机器人不会乱动。
- **主流程是固定代码。** 大脑只在决策点介入：选下一块、出错怎么办、向观众解释。动作细节（抓取位姿、下探、接触判断）全在代码里，可以单独测试，也能复现。
- **图像只在技能里流转。** 照片和坐标都在主控电脑上处理，大脑只收文字摘要，省时间也省流量。
- **PhysBrain 只回答"在哪"。** 它不描述场景、不规划步骤、不输出动作。好处是每次结果都能用标注图核对。
- **每一步都闭环核对。** 移动后看 `get_status`，抓取后看 `get_gripper_state` 的开度和间隙（不保证有 `held` 字段），动手前看标注图。
- **换大脑不用改技能。** 编排脚本里调用大模型的地方只有一个函数，按 OpenAI 兼容格式发请求，换模型只改一个环境变量。主办方 API 也能接进 DSH（配法见 [docs/最小验证.md](docs/最小验证.md) 附录），以后换 Claude 也一样，技能和校验都不用动。
- **留有扩展口。** 如果主办方的策略注册表里有可用的策略（用 `list_policies()` 查），可以把某一步改成 `set_policy_prompt` + `set_active_policy` 交给策略执行，其余流程不变。

### 时间预算

| 环节 | 典型耗时 |
|---|---|
| 大脑决策一次 | 约 1.5 s（deepseek-v4-flash，2026-12-12 校园网实测；场馆网络下待复测） |
| PhysBrain 定位一次 | 约 0.1 s；首次调用要冷启动 30–60 s，演示前先预热 |
| 机械臂移动 20 cm | 至少 4 s：线速度上限 0.05 m/s，`speed_scale` 只能往下调 |
| 夹爪全开 | 约 9 s；按物体宽度预张能省时间 |

瓶颈在机械臂的限速，不在视觉，也不在大模型。

### 已知限制

- 大脑模型已选定 deepseek-v4-flash：2026-12-12 在 Windows（校园网）上实测，决策题 4/4，平均约 1.5 s，能看图（10 个模型的对比见 [docs/最小验证.md](docs/最小验证.md) 第 1 步）。场馆网络下的耗时，到主控电脑上再测一次。
- 布局坐标要变成机器人坐标，必须先量积木边长、标定底板到机器人基座的变换（见 [block-lab/README.md](block-lab/README.md)）。
- PhysBrain 一次只认一个目标，只给点、不给框，不知道物体的大小和朝向。物体不在画面里时，它偶尔也会给出一个很自信的错点。
- 返回的坐标对应发过去的那张图。头部原图长边 1280，直接发就行；缩过图要按比例乘回去。
- 只有头部 RealSense 有深度。玻璃、镜面、纯黑和强反光的表面测不到，低于约 0.3 m 的读数会被标为可疑。黑色积木要特别留意。
- 相机坐标系是 x 向右、y 向下、z 向前，和 `world_root` 不一样，必须标定。主办方开发包里有相机标定的技能。
- `move_pose_linear` 单次最多移动 0.15 m、转 0.6 rad；更大范围用 `move_pose_global`，它是异步的，要轮询。
- Lite 没有急停，断电是唯一可靠的停法。速度从 `speed_scale` 0.1–0.2 起步。

依据：主办方《Prime Lite MCP 使用指南》v1.1（§1、§3）、《PhysBrain 1.5 选手使用说明》和参赛手册「赛事资源与开发要求」。

## 上真机前的检查

| 检查什么 | 怎么做 | 会动吗 |
|---|---|---|
| 主办方 API（大脑）和 PhysBrain（眼睛） | [docs/最小验证.md](docs/最小验证.md) 第 0–2 步：`scripts/brain_smoke.py` 和主办方的只读示例 | 不动 |
| 布局能不能搭、按什么顺序搭 | `python3 -m harness.cli plan <布局> --text`，见 [harness/README.md](harness/README.md) | 不动 |
| 标定导入、真机搭建（给主控上的智能体） | [docs/真机运行与标定导入.md](docs/真机运行与标定导入.md)：查官方标定 → 填实测尺寸 → `board-fit` → `fastbuild` 真机搭建 | 部分会动 |
| 真机抓放 | 主办方 lite-grasp 的官方流程：`preflight.sh ensure`，再用 DSH 抓一块积木、`place_block` 摞上去，收工用 `down`。步骤见 [docs/最小验证.md](docs/最小验证.md)「上真机：走官方流程」；抓取或放置偏了，按 [docs/抓放误差排查与修正.md](docs/抓放误差排查与修正.md) 排查 | **会动** |
| 按布局搭积木（官方流程跑通之后） | 先在模拟里演练：`python3 -m harness.cli start <布局> --sim`、`build --auto`；真机用 `start <布局> --live`，再按 `status` 的 `next` 一步步 `pick`、`place`、`verify`，每个动作 B 在弹窗里放行。见 [harness/README.md](harness/README.md)「第二期」和 [skills/](skills/) | 模拟不动；真机**会动** |
| 按布局搭积木：改进版（更快） | `python3 -m fastbuild.cli start <布局> --sim` 或 `--live`，然后 `auto`：框和像素点由颜色分割自动给，PhysBrain 后备，开始时放行一次，每块复检。和 harness 平行、互不影响。**只在模拟里验证过**，上真机前先用真图调颜色阈值。见 [fastbuild/README.md](fastbuild/README.md) 和 [skills/fast-build/](skills/fast-build/SKILL.md) | 模拟不动；真机**会动** |

旧版"最小验证"里手动起 `motion_server`、`robot_smoke.py wiggle`、`brain_smoke.py act --execute` 这三步已经删了：lite-grasp 会自己起控制栈，再手动起一份会和它冲突。

## 目录约定

| 目录 | 内容 | 在哪运行 |
|---|---|---|
| `src/` | 我们自己的 ROS2 包 | 主控电脑（`colcon build`） |
| `scripts/` | 编排、启动、测试脚本（只用标准库）：`brain_smoke.py` 测主办方 API；`robot_smoke.py` 是旧方案的，现在不用 | 主控电脑 |
| `prompts/` | 给大脑（主办方 API）的系统提示词、技能说明 | 主控电脑 |
| `block-lab/` | 五色积木工作台（网页）和布局数据格式（新格式 `block-lab/3` 见 `layout-v3.md`） | 浏览器 |
| `harness/` | 积木搭建的检查与编排程序：`python -m harness.cli plan` 等（见 `harness/README.md`） | 主控电脑；检查部分 Windows 也能跑 |
| `fastbuild/` | 改进版搭建流程（颜色分割自动给像素、同色配对、PhysBrain 后备、合并放行、耗时报表），复用 harness，不改它（见 `fastbuild/README.md`） | 主控电脑；模拟和视觉调试 Windows 也能跑 |
| `config/` | `tuning.yaml`：现场可调的参数（每项有允许范围）；`fastbuild.yaml`：改进版的参数和颜色阈值；底板测点示例 | — |
| `tests/` | `python -m unittest discover -s tests` | 任意 |
| ~~`patches/`~~ | 已取消：仓库公开，补丁会泄露主办方私有代码 | — |
| `docs/` | 设计说明、最小验证、演示脚本、提交材料 | — |
| `CLAUDE.md` | 用 Claude Code 写代码时共用的项目说明 | — |

目录需要时再建，空目录 git 不会跟踪。

## 代码同步流程

1. 改代码前先 `git pull --rebase`。
2. 小步提交，提交信息写清楚改了什么。改完立刻 `git push`。
3. 主控电脑更新后重新编译：
   ```bash
   cd ~/ws/<本仓库>
   git pull --rebase
   colcon build --symlink-install
   source install/setup.bash
   ```
4. 只有一台电脑能连真机，上真机前在群里说一声，避免两个人同时下发动作。

**注意：**
- **仓库放在 Ubuntu 本地盘**（例如 `~/ws`），不要放 NTFS 共享盘。
- 换行符由 `.gitattributes` 统一为 LF。`.sh` 文件如果是 CRLF，在 Ubuntu 上会报 `bad interpreter`。
- **只用系统 Python**，不要建 venv 或 conda（主办方要求）。

## 主控电脑：MCP 服务

**平时不用手动启动。** 主办方 lite-grasp 的 `up` 会自己起运动服务，收工用它的 `down`。起哪一个看入口：

- 用 `run_grab_flow.sh`（官方 SKILL.md 的标准入口；环境变量 `LITE_MOTION_PORT` 不设时就是这种）：起的是旧的 `motion_service`，监听本机 TCP 5599，**8765 上没有服务**。
- 走 MCP 入口 `scripts/agent_mcp.sh`（或设了 `LITE_MOTION_PORT=mcp`）：用 `ros2 run` 起 `motion_server`，只监听本机 `127.0.0.1:8765`。

这两个同一时间只能有一个在跑。再手动 `ros2 launch` 一份 `motion_server`，就会有两个进程同时往机械臂发目标、互相覆盖（官方记录过指令走 60 mm、实际只走 0.2 mm）。查当前是哪个在跑：`LITE_WS=<主办方仓库>/lite_ws bash <lite-grasp>/scripts/switch_motion_port.sh status`。

只有不用 lite-grasp、单独调试 MCP 时才手动起，而且先确认 lite-grasp 的栈没在跑：

```bash
cd ~/ws/lite_hackthon_repo
source tools/env.sh                 # DDS 域由 select_domain.sh 设定，不要自己 export ROS_DOMAIN_ID
ros2 node list                      # 先确认没有残留的同名节点，也没有 lite-grasp 起的运动服务（motion_service 或 motion_server）
ros2 launch lite_mcp_server motion_server.launch.py   # 默认只监听本机 127.0.0.1:8765，不需要 token
```

- 不要 `source` 带 `MCP_AUTH_TOKEN` 的文件。设了 token 以后，本机连接也必须带 token，主办方 lite-grasp 的客户端不带，会被拒。
- **手动起的服务用 `./tools/safe_stop.sh` 停，不要按 Ctrl-C。**

## 以后：换 Claude 当大脑（可选，进度够再做）

编排脚本里调用大模型的那个函数换成 Claude 即可，技能和校验不变。如果想让 Windows 上的 Claude Code 直接调用机器人工具，要多做三件事：

1. 主控电脑改为对局域网开放，并设 token：
   ```bash
   export MCP_AUTH_TOKEN='<自己生成的随机串>'     # 写进 ~/local_env.sh，不进 git
   ros2 launch lite_mcp_server motion_server.launch.py mcp_host:=0.0.0.0 mcp_port:=8765
   sudo ufw allow 8765/tcp            # ufw 开着时才需要
   ```
2. Windows 上添加 MCP（传输方式 Streamable HTTP，路径 `/mcp`）：
   ```powershell
   claude mcp add --transport http prime-lite http://<主控IP>:8765/mcp --header "Authorization: Bearer <token>"
   ```
   测连通用 `curl.exe --noproxy "*" -m 5 -i http://<主控IP>:8765/mcp`，有 HTTP 响应（哪怕是 401）就说明网络通。开着 Clash TUN 时不要用 `Test-NetConnection`，它的结果不可信。
3. 处理 `421 Invalid Host header`：服务端只认 Host 为 localhost 或 127.0.0.1 的请求。`scripts/robot_smoke.py` 改写了 Host 头，可以绕过；Claude Code 原生的 MCP 连接需要在主控上放行 Host。

注意：设了 token 以后，主控本机上的 lite-grasp 也会被拒，两者要协调好。

## 安全

- token、API key、`.env`、`local_env.sh`、代理配置、SSH 私钥**一律不提交**，`.gitignore` 已经排除。
- 真机运行时必须有人守在机器人旁边，随时准备执行 `./tools/safe_stop.sh`；情况不对直接断电。
