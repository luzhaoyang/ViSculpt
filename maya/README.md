# ViSculpt for Maya 0.2.0 · MetaHuman 身体局部雕刻

**试用版，目标环境为 Windows 上的 Maya 2023.3 和 2026。** 在原始网格求值后的同一帧制作一个独立、固定拓扑的静态目标。可用中立体型，也可用蒙皮与 RBF 已求值的单帧。已有离线回归测试，仍需在 Maya 和项目角色上验收。

[开发方案、模块对照与验收表](DEVELOPMENT.zh-CN.md) · [Maya 入口](launch_vi_sculpt.py) · [宿主测试](tests/mayapy_smoke.py) · [返回主项目](../README.md)

## 先做一次本地试雕

1. 下载包含本目录的整个分支并解压，或者在仓库中切换到该分支。保留目录结构。手动笔刷、静态预览、区域文件和四视图仅需 Maya 自带的 Python 3 和标准库。
2. 在场景工作副本中打开一个角色，只显示要检查的 Body LOD。将本目录的 **launch_vi_sculpt.py** 拖入 Maya 视口。若工作站禁用了拖放，可按下方 Python 方式打开。脚本不安装插件、不改启动脚本。
3. 暂停播放。先在左上臂外侧肌腹选 1～3 个顶点，按「记录笔心」。改选要额外保护的骨点或接缝，按「记录保护点（可选）」。一个按钮重复点击会替换此前同类标记。换部位先按「清空标记」。
4. 选中覆盖笔心并留有衰减空间的一片顶点。填写实际部位和 LOD 标签，首次建议累计上限设为 1 mm，点「冻结当前允许区」。只取一个网格的显式顶点选择，忽略软选择权重。系统自动锁定开放边和超过两个面的共享边端点。缝合在一起的边、UV 缝、骨性标志、腋窝等需人工补锁。
5. 选择 `inflate`，半径 25 mm，法线位移 0.4 mm，点「生成静态预览」。视窗中会新增 `ViSculptPreview_*`，它和源网格重合。选副本隔离查看前、侧、背和腋下，**退出隔离**再验收。负值沿反法线。示例数值仅用于验证方向与量级。
6. 需要对照图或位移时，先按「导出候选与位移」，选一个私有父目录。若已导出案例，将在原案例内另建候选目录。核对下面的输出指标。满意后按「保留为独立目标」，在工作副本中另存场景。要重试，按「移除预览」，再从相同基线生成新方案。

使用 Script Editor 的 Python 页时，将第一行路径换成实际解压目录。

```python
root = r"D:\ViSculpt\maya"
import sys
if root not in sys.path:
    sys.path.insert(0, root)
import visculpt_maya
visculpt_maya.show()
```

已切换代码版本或路径时重启 Maya，避免缓存模块混用。预览通过 API 直接创建，不依赖 Undo。改名、手工编辑、添加子节点或更改连接后，工具可能拒绝移除。用「解除跟踪（保留节点）」保留现场，自行检查。关闭面板不会删除副本。

## 复用同一角色的区域

- 冻结后点「保存区域」，使用新文件名。在同一网格的另一姿势选任意局部顶点，填相同 LOD，再点「从区域重新采样」。核对部位和点数。工具核验 DAG、UUID、UV 摘要、有序面连接和 LOD，重新读取当前姿态与毫米上限。
- 同一帧中断后，恢复到原场景、同一帧、同一求值结果，用「恢复已导出的当前帧案例」选本地原始 `case.json`。若对不上，重新冻结。恢复案例不适用于旧 OBJ 离线目录。
- 「载入提案并预览」只接收本次冻结范围的 `proposal.json`，重新计算每一步。直接更改外部 OBJ、位移或报告不会改写 Maya。

## 输出如何检查

| 文件 | 用途 |
|---|---|
| 案例根目录的 `case.json` | 冻结源点、面序、允许区、保护点、笔心、帧、UV 和矩阵信息，需妥善保管 |
| `input.obj`、`snapshot.json`、`plan.json` | 兼容 SculptAgent 0.1 的世界厘米 v/f 快照，基础计划无动作 |
| `views.png`、`views.json` | 从 +Z、+X、−Z、−X 看向允许区，世界 Y 朝上。按行显示范围、修改前、修改后、位移绝对值。根目录为原形对照 |
| `candidate-*/proposal.json` | 回到当前 Maya 案例时选择这个文件。只携带本案例摘要和笔刷动作 |
| `candidate-*/report.json` | 检查保护点变化为 0、累计行程不超过上限、拓扑摘要与基线相同。仍需查看穿插 |
| `candidate-*/preview.obj`、`delta.json` | 无 UV 的审阅几何，以及按原始零基 ID 排列的稀疏世界空间毫米差值。Maya 内独立目标另做 UV 回读校验 |
| `candidate-*/views.png`、`plan.json` | 本轮修改前后对照、完整笔刷计划 |
| `agent-*.json` | 启用视觉规划才会生成，记录试雕理由、退回意见、推荐路径或放弃原因 |

OBJ 中 `f` 使用 1 基索引，其他数据均使用 Maya 的 0 基顶点 ID。**不要用通用 OBJ 导入器覆盖绑定网格。** 当前坐标来自求值后的表面，不能直接当作蒙皮前 BlendShape 或 DNA 增量。

## 可选的视觉模型工作流

在仓库根目录使用 PowerShell。先安装 [uv](https://docs.astral.sh/uv/)，再创建仓库独立的 Python 3.13 环境。无需启动原 Blender 服务、SAM、Web UI 或 Node。

```powershell
uv sync --locked
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

核对 [模型配置](../src/visculpt/workflow/default_config.toml) 的服务地址、模型名和密钥环境变量，在私有 `.env` 填相应值。可按[原仓库说明](../README.md)切换支持图片和结构化输出的本地服务。模型可用性和配额由服务端决定。保持配置与密钥在受控环境内。

1. 冻结区域，先点「导出本地案例」，查看根目录的四视图。必须有可辨认的笔心和足够角度。检查截到的邻近部位是否可以发给所配置的服务。
2. 输入单个目标，例如「左上臂外侧适当饱满，保留肩峰和肘部轮廓，变化不足以判断时放弃」。点「请求视觉规划与复核」，确认发送范围后才会启动外部进程。默认最多两轮。模型输出无法调用 Maya 命令。
3. 面板完成后给出审计文件与推荐路径。打开同一候选的四视图，检查无误再载入提案。无推荐时，先看审计中的原因。工具不会自动保留目标。

也可在终端运行，最后一个参数表示同意把视图、目标、区域标签、限额、试雕参数与评语交给模型服务。图片可能包含遮挡部位。命令行参数中不要放项目密钥或内部代号。

```powershell
uv run python maya/agent_cli.py 'D:\SculptCases\ViSculpt-实际编号' --goal '轻微改善局部轮廓，保留骨点' --attempts 2 --send-views
```

## 回归验证

在仓库根目录执行。基础测试仅需外部 Python 3.9+。两个宿主测试命令各自打开独立的 mayapy 进程，只使用内存中的合成网格，需已安装且可运行的对应 Maya。

```powershell
python maya/run_tests.py
& 'C:\Program Files\Autodesk\Maya2023\bin\mayapy.exe' maya/tests/mayapy_smoke.py
& 'C:\Program Files\Autodesk\Maya2026\bin\mayapy.exe' maya/tests/mayapy_smoke.py
```

旧版案例可在普通终端做独立回放。使用保存过操作的 `candidate.json` 替换示例路径。需要全新的输出目录。

```powershell
$case = 'D:\SculptAgent\cases\elbow01'
python maya/sculpt_cli.py "$case\input.obj" "$case\candidate.json" 'D:\SculptCases\replay01' --snapshot "$case\snapshot.json"
```

如只有 0.1 自带的合成样例，可用独立保存的报告补齐缺失的拓扑摘要。

```powershell
$sample = 'D:\SculptAgent\examples'
$hash = (Get-Content "$sample\report.json" -Raw | ConvertFrom-Json).topology_sha256
python maya/sculpt_cli.py "$sample\input.obj" "$sample\plan.json" 'D:\SculptCases\sample01' --topology-sha256 $hash
```

离线导入只接受厘米制 v/f 三角或四边 OBJ。缺少原始快照时，需自行信任本地计划与笔心，仅有拓扑哈希不能证明角色身份或姿势。0.2 的 `relax` 仅在新内核中可执行。

## 已知边界

目前需要手工选择区域，标签不进行解剖识别。视图基于几何投影，不包含视窗材质、绑定或动画。只做局部退化和方向检查，没有全局自交、接触或解剖精度保证。工具不会写入原始形状、蒙皮、DNA、RBF 或自动建立 BlendShape 节点。真实 MetaHuman 和两个 Maya 版本的验证清单见[开发方案](DEVELOPMENT.zh-CN.md)。
