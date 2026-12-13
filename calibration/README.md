# Prime Lite 标定与测试归档 · 2026-12-13

## 标定与参数

- 01_calibration 保存 ~/.calib 的五轮记录、原图、解算和部署快照。先看 INDEX.md 与 current/run/README.md。current/deployed 中的四个文件与打包时 lite_ws 同路径文件逐字节一致。
- 双腕手眼采用第 4 轮 PARK 解，左右各 16 视角，已写入手眼 JSON 和 URDF。交接记录注明左侧方法间平移差 3.22 mm，略超 3 mm。
- 第 5 轮头相机世界标定共 10 组，含前轮 4 组。与 URDF 标称相差 55.3 mm，重力夹角 2.68° 超出 2° 判据。结果仅归档，未写入 URDF。
- 02_configs 为现场配置、备选值和模板。05_review/partial_board 为未完成的底板测点与右臂故障复查，未找到正式 board_frame.json。模板和局部测点不可作为成品使用。

## 离线测试

03_simulation/prime40.PDCz0p/tests.log 记录 243 项测试通过。05_review/earlier_tests 保留另一次权限错误记录。以下 6 份仿真自动搭建报告均返回 ok=true、status=done。保留配置、事件与调用记录，略去重复生成的仿真图像和数组。

- prime-demo.9IDBGQ/auto.log
- prime40-sim.1E5Vnl8S/auto.json
- prime40-sim.B8wK4kMr/auto.json
- prime40-sim.GiOyWTk4/auto.json
- prime40-sim.XNhs0i2o/auto.json
- prime40.PDCz0p/auto

## 真机分步记录

04_field 保存视觉复查、动作录制、现场日志和检测数据。下表按各会话 flow_trace.jsonl 的 ok 字段整理。✓ 和 × 只表示该步骤的返回值。down 成功不能证明之前的动作成功或设备无故障。未见整套真机抓放成功的记录。动作录制仅作存档，未验证可回放。

| 会话 | 步骤 |
|---|---|
| 20261213_103058_50580 | up ✓ → detect ✓ → plan ✓ → demo ✓ → tri ✓ → down ✓ |
| 20261213_103702_56298 | up ✓ → detect ✓ → plan ✓ → demo ✓ → tri ✓ → pre × → down ✓ |
| 20261213_104402_62211 | up ✓ → detect ✓ → plan ✓ → demo ✓ → tri ✓ → down ✓ |
| 20261213_110002_67064 | up ✓ → down ✓ |
| 20261213_110715_69549 | up ✓ → detect ✓ → plan ✓ → demo ✓ → tri × → tri ✓ → retreat × → retreat × → down ✓ |
| 20261213_111448_72018 | up ✓ → detect ✓ → plan ✓ → demo ✓ → tri ✓ → down ✓ |
| 20261213_111828_73584 | up ✓ → detect ✓ → plan ✓ → demo ✓ → tri ✓ → down ✓ |
| 20261213_112851_77340 | up ✓ → detect ✓ → plan ✓ → demo ✓ → tri ✓ → down ✓ |
| 20261213_113250_78899 | up ✓ → detect ✓ → plan ✓ → demo ✓ → tri ✓ → retreat × → retreat × → down ✓ |
| 20261213_121012_89695 | 无流程记录 |
| 20261213_121730_97790 | up ✓ → detect ✓ → plan ✓ → demo ✓ → tri ✓ → down ✓ |
| 20261213_122108_99393 | up ✓ → detect ✓ → plan ✓ → demo ✓ → down ✓ |
| 20261213_122425_101356 | up ✓ → detect ✓ → plan ✓ → demo ✓ → tri ✓ → down ✓ |
| 20261213_123041_104419 | up ✓ → detect ✓ → plan ✓ → demo ✓ |

归档含现场照片、设备信息与本机路径，请限团队内部使用。交接脚本和历史状态文件仅供追溯，请勿直接执行或覆盖现有工作区。解压后在本目录执行 sha256sum -c SHA256SUMS 校验文件。
