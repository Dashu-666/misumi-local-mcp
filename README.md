# 米思米本地模型核验 MCP

**V0.1 R03 · Windows · 本地 stdio 服务**

用自然语言查找联轴器 `MCSLC32-9.53-9.53`，检查 STEP AP214 的总成型号、毫米单位与实体有效性，再由 FreeCAD 测量外径、两端孔径和总长。此版本只支持该型号及已登记的导出文件，不连接米思米网站或客户端，也不提供在线搜索、选型或下载。

## 准备工作

1. 将仓库检出到当前用户独享、可写的本地目录。保持目录结构，避免网络盘、目录联接、符号链接或文件硬链接。R03 通过 `00-AI管理/project.json` 中的 UUID 定位运行根目录，源码位于 [runtime/app](00-AI管理/任务记录/T002/runtime/app)。
2. 使用能加载 `FreeCAD` 和 `Part` 的 FreeCAD 自带 Python。原验收环境为 Windows、FreeCAD 26.3.0、Python 3.13.18、OCC 8.0.2。
3. 自行准备有权使用的原始模型，将其副本放在仓库根目录下的 `单件验证_AP214/MCSLC32-9.53-9.53.stp`。仓库不分发 CAD 文件。文件需与 [index.json](00-AI管理/任务记录/T002/runtime/app/index.json) 中的 SHA-256 完全一致。同型号重新导出也可能返回 `FILE_CHANGED`，请先核对来源和版本，保留原校验值。
4. 确保 `00-AI管理/任务记录/T002/runtime/logs` 可写。若 Windows 进程同时缺少 `USERPROFILE` 和 `HOMEPATH`，需提前在该目录下建立 `cad-home`，仅允许当前用户及 SYSTEM 访问。调用日志可能包含本机路径，请保留在本地。

## 接入 Codex

以下是独立测试环境的 TOML 示例。将两个路径替换为本机实际绝对路径。已有同名服务时保留原配置，避免重复注册。

```toml
[mcp_servers.misumi_local]
command = 'C:\FreeCAD\bin\python.exe'
args = ['-I', '-B', '-X', 'utf8', 'D:\workspace\misumi-local-mcp\00-AI管理\任务记录\T002\runtime\app\server.py']
```

重新加载客户端后，可以用下面的问题验证服务。

> 从本地标准件库查找米思米联轴器 MCSLC32-9.53-9.53，核对文件和几何，给我完整路径、格式、实体数量及实测尺寸。

| 工具 | 参数名 | 成功状态 | 检查内容 |
| --- | --- | --- | --- |
| `find_model` | `model_number` | `FOUND` | 唯一定位及文件指纹 |
| `inspect_model` | `model_id` | `INSPECTED` | STEP 格式、总成型号、单位和实体 |
| `verify_geometry` | `model_id` | `PASS` | 实体及四项几何尺寸 |
| `get_verified_model` | `model_number` | `PASS` | 完整查询和核验 |

参数值均为完整型号。无模型时可启动并列出工具，查询会返回 `NOT_FOUND`。完整核验须同时满足 `status = PASS` 和 `verified = true`。预期有 3 个有效闭合实体，外径 32 mm，两端孔径均为 9.53 mm，总长 41 mm。0.001 mm 仅用于比较 CAD 名义尺寸，不能作为制造验收公差。

## 版本范围

本仓库保留 T003 R03 的四个 Python 源文件及模型索引，运行标识只保留所需的 UUID。未收录软件安装包、模型、原机配置、运行日志、验收档案或后续预研资料。本项目是独立的本地核验工具，与米思米官方服务无隶属关系。
