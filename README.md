# Prime Lite 黑客松团队仓库

USTC Physical AI Open Hackathon 2026（2026-12-11 至 12-13，**12-13 上午 11:30 前提交材料**）。

## 架构

```
Windows 笔记本（Claude Code = 大脑）
   │  HTTP，局域网，端口 8765，带 MCP_AUTH_TOKEN
   ▼
机器人主控电脑：Ubuntu 24.04 + ROS2 Jazzy + lite_mcp_server
   │  DDS / CAN（can0 左臂，can1 右臂）
   ▼
Prime Lite 真机
```

- 所有 ROS 侧代码**只在主控电脑上编译运行**；Windows 端不装 ROS2，只通过 MCP 调用。
- 主办方代码 `lite_hackthon_repo` 是独立的私有仓库。**本仓库是公开的，它的代码和补丁都不能放进来**（diff 里会带上原代码）。我们对它的改动，留在机器人电脑上它自己的本地分支里。

## 视觉决策架构

> 上一节讲部署：哪台电脑连哪台。这一节讲机器人一次"看 → 想 → 动"的数据流。
> 状态（2026-12-12）：设计稿。主办方服务的行为以官方文档为准，还没在真机上跑通；技能脚本和相机标定还没做。

### 分工

- **眼睛**：PhysBrain 1.5 视觉定位服务（主办方提供）回答"东西在图里的哪儿"；头部 RealSense 深度相机回答"离多远"。
- **大脑**：Claude Code 回答"接下来做什么"：拆解任务、选目标和技能、判断成败。
- **手**：`lite_mcp_server` 把每个目标插值成 30 Hz 动作流，运控层做逆解和限速后驱动电机。

大模型不在 30 Hz 控制回路里，只在两个动作之间做决定。它慢，只会让步骤之间多停一会儿，不会让动作本身卡顿。

### 数据流

```
用户一句话（如"把红色方块放进盒子"）
   │
   ▼
大脑：Claude Code（Windows）
   │  拆步骤：找什么、调哪个技能、失败了怎么办
   │  只拿回结构化结果：坐标、成功/失败、标注图
   ▼
技能脚本：我们写的 Python（locate / pick / place …），在 Windows 上运行
   ├─ 看：get_camera_image(camera="head")    机器人 MCP：头部一帧 RGB（原生 720p）
   ├─ 找：pb_locate(图, target="the red block")  PhysBrain MCP：像素点 (u,v) + 标注图，约 0.1 s
   ├─ 测：get_point_at_pixel(u, v)           机器人 MCP：深度 → 相机坐标系里的 3D 点
   ├─ 换：相机坐标系 → world_root             用标定得到的相机外参
   └─ 动：move_pose_* / close_gripper        机器人 MCP：下发目标，轮询 get_status 直到到位
   ▼
motion_server（lite_mcp_server）：校验 → 裁决（同一时刻只认一个指令来源）→ 插值成 30 Hz
   ▼
运控：逆解、限速，100 Hz  →  电机（can0 左臂，can1 右臂）
```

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

MCP 的路径、传输方式（http / sse）和鉴权头格式，以 `prime-lite-mcp-guide.en.pdf` 为准。

```powershell
claude mcp add --transport http prime-lite http://<主控IP>:8765/<路径> --header "Authorization: Bearer <token>"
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
