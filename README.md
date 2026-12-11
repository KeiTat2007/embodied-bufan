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
- 主办方代码 `lite_hackthon_repo` 是独立的私有仓库，**不放进本仓库**。我们对它的改动，用补丁（`patches/`）或单独分支来管理。

## 目录约定

| 目录 | 内容 | 在哪运行 |
|---|---|---|
| `src/` | 我们自己的 ROS2 包 | 主控电脑（`colcon build`） |
| `scripts/` | 启动、部署、测试脚本 | 主控电脑 |
| `prompts/` | 给 Claude 的任务提示词、动作说明 | Windows（Claude 端） |
| `patches/` | 对 `lite_hackthon_repo` 的修改 | 主控电脑 |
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
