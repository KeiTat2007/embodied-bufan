# Prime Lite 黑客松团队仓库

USTC Physical AI Open Hackathon 2026（2026-12-11 至 12-13，**12-13 上午 11:30 前提交材料**）。

## 架构总览（新人先看这里）

一句话概括：**Windows 上的 Claude 负责想，主控电脑负责动，PhysBrain 负责看。** 三台机器都接在场馆局域网里，互相用 HTTP 通信。

### 图 1：哪台机器连哪台

```mermaid
flowchart TB
    cloud["☁️ Claude 大模型<br/>Anthropic 云端"]

    subgraph LAN["🏟️ 场馆局域网（有线和场馆 WiFi 是同一个网，插哪个都行）"]
        direction LR
        win["💻 Windows 笔记本<br/>Claude Code + 技能脚本<br/><b>大脑：决定做什么</b>"]
        pb["🔍 PhysBrain 服务器<br/>主办方提供，地址见接入卡<br/><b>眼睛：东西在图里哪儿</b>"]
        pc["🐧 机器人主控电脑<br/>Ubuntu + ROS2 + lite_mcp_server<br/><b>小脑：把指令变成动作</b>"]
    end

    subgraph robot["🤖 Prime Lite 真机"]
        cam["📷 头部深度相机<br/>RealSense"]
        arms["🦾 左臂、右臂、夹爪"]
    end

    win <-->|"外网，经代理"| cloud
    win -->|"MCP：发一张图<br/>问“红方块在哪”"| pb
    win -->|"MCP，端口 8765<br/>拍照、测距、下动作"| pc
    pc ---|"USB 线"| cam
    pc ---|"CAN 总线<br/>can0 左臂，can1 右臂"| arms
```

| 机器 | 上面跑什么 | 要连哪里 | 谁管 |
|---|---|---|---|
| Windows 笔记本 | Claude Code、我们写的技能脚本（Python） | 外网（Claude）、PhysBrain、主控 | 我们 |
| 机器人主控电脑 | Ubuntu 24.04、ROS2 Jazzy、`lite_mcp_server` | 真机（CAN、USB）、被 Windows 访问 | 我们 |
| PhysBrain 服务器 | 视觉定位大模型（8B） | 被 Windows 访问 | 主办方 |

注意：
- **只有 Windows 需要上外网**，因为 Claude 在云端。主控电脑只要能被 Windows 访问到就行。
- 主办方不负责组网。开工前在 Windows 上测一下，确认它能访问 PhysBrain 和主控两台机器（测法见下文「Windows：把 Claude 接到机器人」）。
- 访问 PhysBrain 和主控的流量都是局域网直连，不经过代理，所以不会改变访问 Claude 的出口 IP。

### 图 2：一条指令怎么一层层变成电机转动

越往下越快，也越"笨"：上层只管做什么决定，下层只负责执行得准、执行得稳。

```mermaid
flowchart TB
    user["🙋 你说一句话<br/>“把红色方块放进盒子”"]
    claude["🧠 Claude Code<br/>拆成步骤，选技能，判断成没成<br/><i>Windows，每步几秒</i>"]
    skill["🧰 技能脚本：locate、pick、place<br/>把好几个 MCP 调用串成一个完整动作<br/><i>Windows，一个技能几秒到几十秒</i>"]
    pbn["🔍 PhysBrain<br/>返回像素坐标<br/><i>约 0.1 秒</i>"]
    mcp["📡 lite_mcp_server<br/>检查指令是否安全，<br/>同一时刻只听一个指令来源，<br/>插值成平滑轨迹<br/><i>主控电脑，30 次/秒</i>"]
    ctrl["⚙️ 运控<br/>逆运动学（目标位置 → 各关节角度）+ 限速<br/><i>主控电脑，100 次/秒</i>"]
    motor["🦾 电机"]

    user --> claude
    claude -->|"调用技能"| skill
    skill -->|"结果、标注图"| claude
    skill <-->|"看"| pbn
    skill -->|"动"| mcp
    mcp --> ctrl --> motor
```

为什么分这么多层：大模型想一步要好几秒，电机却需要每秒 100 次的稳定指令。所以 Claude 只负责在两个动作之间做决定，**它慢只会让动作之间多停一会儿，不会让动作本身卡顿**。

### 名词小抄

| 名词 | 大白话 |
|---|---|
| MCP | 一种让 AI 调用工具的协议。服务端列出能调用的工具（比如 `move_pose_global`），Claude 按需调用 |
| ROS2 | 机器人软件框架。各模块之间靠它传消息。只装在主控电脑上 |
| DDS 域（`ROS_DOMAIN_ID`） | ROS2 的"频道号"，用来防止各队机器人互相串话。只能用 `select_domain.sh` 设置 |
| CAN 总线 | 主控电脑和电机之间的线。can0 接左臂，can1 接右臂 |
| 技能脚本 | 我们自己写的 Python，把"拍照 → 定位 → 测距 → 移动"串成一个函数，供 Claude 调用 |
| 像素坐标 (u, v) | 目标在照片里的位置，单位是像素。配合深度才能换算成真实世界里的 3D 坐标 |
| `world_root` | 机器人自己的坐标系。相机看到的坐标要经过**标定**才能换算到这里 |
| 30 Hz / 100 Hz | 每秒 30 次 / 100 次。数字越大，动作越平滑 |

### 规矩

- 所有 ROS 侧代码**只在主控电脑上编译运行**；Windows 端不装 ROS2，只通过 MCP 调用。
- 主办方代码 `lite_hackthon_repo` 是独立的私有仓库。**本仓库是公开的，它的代码和补丁都不能放进来**（diff 里会带上原代码）。我们对它的改动，留在机器人电脑上它自己的本地分支里。

## 视觉决策架构

> 上一节讲部署（哪台电脑连哪台）和控制分层。这一节讲机器人一次"看 → 想 → 动"具体怎么跑。
> 状态（2026-12-12）：设计稿。主办方服务的行为以官方文档为准，还没在真机上跑通；技能脚本和相机标定还没做。

### 分工

- **眼睛**：PhysBrain 1.5 视觉定位服务（主办方提供）回答"东西在图里的哪儿"；头部 RealSense 深度相机回答"离多远"。
- **大脑**：Claude Code 回答"接下来做什么"：拆解任务、选目标和技能、判断成败。
- **手**：`lite_mcp_server` 把每个目标插值成 30 Hz 动作流，运控层做逆解和限速后驱动电机。

大模型不在 30 Hz 控制回路里，只在两个动作之间做决定。它慢，只会让步骤之间多停一会儿，不会让动作本身卡顿。

### 图 3：抓一次方块，谁和谁说了什么

从上往下按时间顺序读。实线箭头是发请求，虚线箭头是返回结果。

```mermaid
sequenceDiagram
    autonumber
    actor U as 你
    participant C as Claude（大脑）
    participant S as 技能脚本
    participant R as 主控 MCP（小脑）
    participant P as PhysBrain（眼睛）

    U->>C: 把红色方块放进盒子
    Note over C: 拆步骤：先找方块，再抓，再找盒子，再放
    C->>S: locate("the red block")
    S->>R: get_camera_image 拍一张头部照片
    R-->>S: 照片（720p）
    S->>P: pb_locate(照片, "the red block")
    P-->>S: 像素坐标 (u, v) + 标注图
    S->>R: get_point_at_pixel(u, v) 测这个点有多远
    R-->>S: 相机坐标系里的 3D 点
    Note over S: 用标定结果换算到 world_root
    S-->>C: 世界坐标 (x, y, z) + 标注图
    Note over C: 看标注图，确认红点确实落在方块上
    C->>S: pick(x, y, z)
    S->>R: 预张夹爪 → 移到上方 → 下降 → 夹紧 → 抬起
    R-->>S: 每一步都查 get_status 等到位，最后查 held
    S-->>C: 抓到了
    C->>S: locate("the box")，然后 place(...)
    S-->>C: 放好了
    C-->>U: 完成
```

照片只在技能脚本里流转，不经过 Claude：Claude 拿不到 `get_camera_image` 返回的原始图片数据，没法自己转交给 PhysBrain（详见下文「为什么这样设计」）。

各步用到的工具：

| 步骤 | 工具 | 由谁提供 | 返回什么 |
|---|---|---|---|
| 看 | `get_camera_image(camera="head")` | 主控 MCP | 头部一帧 RGB，原生 720p |
| 找 | `pb_locate(图, target=...)` | PhysBrain MCP | 像素点 (u, v) + 标注图，约 0.1 s |
| 测 | `get_point_at_pixel(u, v)` | 主控 MCP | 深度 → 相机坐标系里的 3D 点 |
| 换 | 我们的代码 | 技能脚本 | 用相机外参换到 `world_root` |
| 动 | `move_pose_*`、`set_gripper`、`close_gripper` | 主控 MCP | 下发目标；轮询 `get_status` 直到到位 |

### 组件

| 组件 | 跑在哪 | 输入 → 输出 | 节奏 | 状态 |
|---|---|---|---|---|
| Claude Code | Windows 笔记本 | 用户指令、技能结果 → 下一步调用哪个技能 | 每步数秒 | 待联调 |
| 技能脚本 | Windows 笔记本 | 目标名或坐标 → 3D 坐标、动作结果 | 一个技能几秒到几十秒 | 待实现 |
| PhysBrain 1.5 视觉定位（8B） | 主办方 GPU 服务器（局域网） | 一张图 + 一个目标名 → 像素点 + 标注图 | 约 0.1 s，每组 1 并发 | 主办方提供 |
| 头部 RealSense D435i 深度 | 机器人主控电脑 | 像素 (u,v) → 相机坐标系 (x,y,z) | 每次调用触发一帧 | 主办方提供，需按 RealSense 头部启动 |
| `lite_mcp_server` 运动与夹爪工具 | 机器人主控电脑 | 目标位姿或关节角 → 30 Hz 动作流 | 30 Hz | 主办方提供 |
| 运控（`lite_move_controller` 等） | 机器人主控电脑 | 30 Hz 目标 → 电机指令 | 100 Hz | 主办方提供 |

### 一次抓放的流程

1. Claude 收到任务，调用 `locate("the red block")`。
2. 脚本取头部一帧，交给 PhysBrain 定位，用深度换成 3D 点，再换到 `world_root`，然后返回坐标和标注图。
3. Claude 先看标注图，确认红点落在方块上，再调用 `pick(x, y, z)`。
4. `pick` 依次执行：用 `set_gripper` 按物体宽度预张夹爪 → `move_pose_global` 到物体上方 → `move_pose_linear` 下降 → `close_gripper` → 检查 `held` → 抬起。每一步都轮询 `get_status`，到位后再走下一步。
5. 用同样的方法 `locate("the box")`，再 `place(...)`。
6. 任何一步失败，脚本都返回原因，由 Claude 决定重试、换目标还是停下。

### 为什么这样设计

- **图像只在脚本里流转。** Claude 能看到 `get_camera_image` 返回的图，但拿不到图的原始数据，没法填进 `pb_locate` 的 `image_base64`；`image_path` 又只认 PhysBrain 服务器本机的路径。所以取图、定位、测距必须在同一个脚本里串起来。这样还能省掉大模型的几次往返。
- **PhysBrain 只回答"在哪"。** 它不描述场景、不规划步骤、不输出动作。好处是每次结果都能用标注图核对。
- **每一步都闭环核对。** 移动后看 `get_status`，抓取后看 `get_gripper_state` 的 `held`，动手前看标注图。
- **留有扩展口。** 如果主办方的策略注册表里有可用的策略（用 `list_policies()` 查），可以把某一步改成 `set_policy_prompt` + `set_active_policy` 交给策略执行，其余流程不变。

### 时间预算

| 环节 | 典型耗时 |
|---|---|
| PhysBrain 定位一次 | 约 0.1 s；首次调用要冷启动 30–60 s，演示前先预热 |
| Claude 决策一次 | 数秒（估计） |
| 机械臂移动 20 cm | 至少 4 s：线速度上限 0.05 m/s，`speed_scale` 只能往下调 |
| 夹爪全开 | 约 9 s；按物体宽度预张能省时间 |

瓶颈在机械臂的限速，不在视觉，也不在大模型。

### 已知限制

- PhysBrain 一次只认一个目标，只给点、不给框，不知道物体的大小和朝向。物体不在画面里时，它偶尔也会给出一个很自信的错点。
- 返回的坐标对应发过去的那张图。头部原图长边 1280，直接发就行；缩过图要按比例乘回去。
- 只有头部 RealSense 有深度。玻璃、镜面、纯黑和强反光的表面测不到，低于约 0.3 m 的读数会被标为可疑。
- 相机坐标系是 x 向右、y 向下、z 向前，和 `world_root` 不一样，必须标定。开发包 `lite_ws/skills/` 里有相机标定的技能。
- `move_pose_linear` 单次最多移动 0.15 m、转 0.6 rad；更大范围用 `move_pose_global`，它是异步的，要轮询。
- Lite 没有急停，断电是唯一可靠的停法。速度从 `speed_scale` 0.1–0.2 起步。

PhysBrain 的地址和 token 写在接入卡上，只放在本机的 `.mcp.json` 里，**不要提交进仓库**。

依据：主办方《Prime Lite MCP 使用指南》v1.1（§1、§3）和《PhysBrain 1.5 选手使用说明》。

## 目录约定

| 目录 | 内容 | 在哪运行 |
|---|---|---|
| `src/` | 我们自己的 ROS2 包 | 主控电脑（`colcon build`） |
| `scripts/` | 启动、部署、测试脚本 | 主控电脑 |
| `prompts/` | 给 Claude 的任务提示词、动作说明 | Windows（Claude 端） |
| ~~`patches/`~~ | 已取消：仓库公开，补丁会泄露主办方私有代码 | — |
| `docs/` | 设计说明、演示脚本、提交材料 | — |
| `CLAUDE.md` | 所有人的 Claude 共用的项目说明 | 双端 |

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

## 主控电脑：启动 MCP 服务

```bash
cd ~/ws/lite_hackthon_repo
source tools/env.sh                 # DDS 域由 select_domain.sh 设定，不要自己 export ROS_DOMAIN_ID
source ~/local_env.sh               # 里面 export MCP_AUTH_TOKEN=...，不进 git
ros2 launch lite_mcp_server motion_server.launch.py mcp_host:=0.0.0.0 mcp_port:=8765
hostname -I                         # 把 IP 告诉用 Claude 的队员
```

- 如果 `ufw` 开着，先执行 `sudo ufw allow 8765/tcp`。
- **停止服务用 `./tools/safe_stop.sh`，不要按 Ctrl-C。**

## Windows：把 Claude 接到机器人

传输方式是 Streamable HTTP，路径 `/mcp`，鉴权头 `Authorization: Bearer <token>`（依据 `prime-lite-mcp-guide.en.pdf`）。

```powershell
claude mcp add --transport http prime-lite http://<主控IP>:8765/mcp --header "Authorization: Bearer <token>"
```

然后在 Claude 里输入 `/mcp`，确认能看到机器人的工具列表。

测连通用：

```powershell
curl.exe --noproxy "*" -m 5 -i http://<主控IP>:8765/
```

- 有 HTTP 响应（哪怕是 401 或 404）就说明网络通。
- 开着 Clash TUN 时，`Test-NetConnection` 的结果不可信。
- 如果场馆 WiFi 有客户端隔离，两台电脑改连手机热点或自带路由器。

## 安全

- token、`.env`、代理配置、SSH 私钥**一律不提交**，`.gitignore` 已经排除。
- 真机运行时必须有人守在机器人旁边，随时准备执行 `./tools/safe_stop.sh`。
