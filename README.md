# 极光建模协议与 MCP

> **官网 Website**：[https://jiguangch.top](https://jiguangch.top) · **官方桌面客户端 Desktop Client**：[极光超级设计智能体（Windows x64 下载）](https://jiguangch.top/super-agent) · **开源协议 License**：[Apache-2.0](LICENSE)

独立的 Apache-2.0 自研建模协议、MCP 适配器、软件端桥接源码及七份 Skill。Python 3.13，当前宿主集成面向 Windows x64。本目录不包含周边 AGPL 网关代码，不包含第三方运行库、宿主软件或二进制插件；外部组件保留各自许可，见 [NOTICE](NOTICE) 和 [LICENSE](LICENSE)。

English: Jiguang Modeling MCP provides open-source modeling protocols, guarded MCP adapters, bridge source, and design skills (Windows x64 / Python 3.13). Visit the [Jiguang Website](https://jiguangch.top) or download the [Official Desktop Client (JG Super Agent for Windows x64)](https://jiguangch.top/super-agent) for an out-of-the-box desktop experience. CAD reading, asset search and Blender use the included server source plus separately installed dependencies; AutoCAD needs a locally built bridge, computer control needs an authenticated host service, and Max/SketchUp modules need external compatible runtimes. No host binaries or external bridge runtime sources are bundled.

## 官方产品与相关链接

| 入口 | 链接 | 说明 |
| --- | --- | --- |
| 极光官网 | [https://jiguangch.top](https://jiguangch.top) | 产品主页、无限画布与建筑/室内设计工作台 |
| 官方桌面客户端 | [https://jiguangch.top/super-agent](https://jiguangch.top/super-agent) | **极光超级设计智能体**（Windows x64 安装包），内置建模与设计软件连接能力，免手动配置环境；支持登录极光账号或接入自定义 API |
| 本开源仓库 | [https://github.com/machao1211/jiguang-modeling-mcp](https://github.com/machao1211/jiguang-modeling-mcp) | 独立 Apache-2.0 建模协议、MCP 服务、桥接源码与 Skill，可供 Claude Code / OpenCode / Codex 或自建客户端集成 |

## 能力和前置依赖

“独立服务”表示提供完整 MCP 入口，不表示免 Python 依赖、免宿主安装或免用户授权。

| 模块 | 本包提供 | 实际可用前提 |
| --- | --- | --- |
| cad-reader | `src/cad_tools.py` 独立 stdio MCP，读取、预览和导出 DXF | 安装 Python 依赖；DXF 不需要 CAD 宿主；DWG 另需本机 AutoCAD Core Console 或 ODA File Converter，可配置 `JG_CAD_ODA` |
| asset-library | `src/asset_library.py` 独立 stdio MCP | Windows 本地盘，SQLite FTS5 trigram，配置明确授权的素材目录；不附任何素材 |
| blender | `src/blender_mcp_server.py` 独立 stdio MCP 和 `src/blender_jg_bridge.py` 软件端源码 | 本机 Blender 3.6、4.x 或 5.x、pywin32；用户安装/启用桥接，选定目标场景；不需要外部 SU 运行库 |
| autocad | `src/autocad_mcp_server.py` 独立 stdio 入口、C# 桥接源码 | AutoCAD 2020–2026；自行构建并安装连接器，选定活动图纸；未附编译产物 |
| computer | `src/computer_use_mcp.py` 及 Win32 守卫 | Windows、缓存目录、调用方实现的认证回环控制服务；无控制服务时拒绝操作，不是通用无配置桌面代理 |
| 3ds Max | `max_*.py`、`desktop_max_scene.py`、`plugin_max.py` 扩展和安全守卫 | 另需兼容的 `maxmcp`、`scene_guard`、服务器/原生桥接和宿主；本包没有完整 Max MCP 启动入口 |
| SketchUp | `su_tools.py`、`desktop_su_scene.py`、`plugin_su.py`、三个 Ruby 扩展 | 另需兼容的 `assistant`、`plugin_install`、基础插件和宿主；本包没有完整 SU MCP 启动入口 |

`scenes.py` 是目标协议与发现 CLI，`scene_launch.py` 是启动库，二者不是独立 MCP 服务器。发现 CLI 会返回缺失可选宿主的警告，不代表所有软件均已连接。Max/SU 安装管理模块仍引用外部运行库，其版本与许可需自行核实；不得用空壳模块绕过守卫。

## 安装与接入

在本目录使用 Python 3.13 创建环境，再安装依赖（以下仅是给使用者的安装命令，本次打包没有联网安装）：

```powershell
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python -B src/cad_tools.py
```

服务通过 stdio 接入 MCP 客户端，终端等待输入是正常状态。生产代码平铺于 `src/`，直接执行脚本会保留同目录导入；不要把目录命名成官方 SDK 的 Python 包，也不要依赖 `-I` 会忽略的 `PYTHONPATH`。

[examples/mcp-config.json](examples/mcp-config.json) 是配置模板。手动替换 `<PYTHON_EXECUTABLE>`、`<REPO_DIR>` 及每个已启用服务的其他占位符为自己的路径，JSON 路径建议用正斜杠；占位符不由程序自动展开。只启用已满足前置条件的条目，不要配置不存在的 Max/SU 服务。

- Claude Code：将模板的 `mcpServers` 条目放入项目 `.mcp.json`，按当前客户端提示批准。
- OpenCode：使用其 `mcp` 配置，把每项转换为 `{"type":"local","command":["<PYTHON_EXECUTABLE>","-B","<REPO_DIR>/src/cad_tools.py"],"enabled":true}`；环境变量放 `environment`。不要原样复制 `mcpServers` 容器。
- Codex：按当前版本的配置位置使用 TOML，例如下方 `mcp_servers`。
- 极光客户端：官方发行版可在 [https://jiguangch.top/super-agent](https://jiguangch.top/super-agent) 获取；本仓库为独立 Apache-2.0 协议与源码包，不包含完整离线客户端发行包。没有顶栏或控制服务的其他客户端，应由用户自行选择目标并提供目标文件，不能假装存在同名界面。

```toml
[mcp_servers.cad_reader]
command = "<PYTHON_EXECUTABLE>"
args = ["-B", "<REPO_DIR>/src/cad_tools.py"]
```

七份技能位于 `skills/<name>/SKILL.md`，可按客户端文档复制或注册；MCP 配置不会自动安装 Skill。Max/SU Skill 中的工具名仅在相应外部宿主实现后可用。

### 配置素材与 CAD 缓存

把 `JG_ASSET_DATA` 指向自己的配置目录，在其 `asset-roots.json` 中保存用户授权的绝对目录数组，例如 `["C:/Projects/assets"]`。目录不是素材文件清单；不跟随目录链接越界，不接收相对目录。默认状态目录为用户本地应用数据下的 `JiguangModeling/data`，索引与配置都不应提交。

`JG_CAD_CACHE` 可覆盖 CAD 转换缓存目录。DWG 只在本地副本上转换，原图保留。DXF 可直接提供，无须另装商业软件。转换器和商业插件由用户合法安装，本包不下载或分发它们。

### Blender 安装与目标选择

关闭 Blender、保存工程后，用户显式执行以下命令安装自有启动桥接，已有陌生同名文件会保留并报冲突：

```powershell
python -B src/scenes.py --plugin blender install
```

重启 Blender 后执行 `python -B src/scenes.py` 获取场景列表。由用户核实 PID、文档路径和名称，只把用户选择的完整一行场景 JSON 保存到自己的目标文件，并把其绝对路径设为 `JG_SCENE_TARGET`。不要复制整个发现报告，也不要自动选择第一条记录。字段契约见 [docs/protocol.md](docs/protocol.md)。客户端需要提供同等明确的选择操作，不能因为未绑定而跳过校验。

Blender 桥接仅监听回环，使用运行时随机令牌，拒绝浏览器 Origin，经 Blender 主线程定时器处理请求。实例记录是本地能力凭据，不放进仓库或日志。任意 bpy 执行不是系统沙箱，只允许用户信任的代码与素材。单元测试使用模拟 bpy，尚未做真实 Blender 建模验收。

AutoCAD 的编译和安装见 [bridges/autocad/README.md](bridges/autocad/README.md)。SketchUp 的不完整基础宿主边界见 [bridges/sketchup/README.md](bridges/sketchup/README.md)。

## 安全与控制服务

本包保留场景身份、revision、允许删除开关、超时不重放、回滚核对、素材目录边界和受保护窗口检查。写入超时或结果不明时只读核实，不换通道重发。默认模板与用户已有成果不自动清空。许可不是删除、覆盖或最终渲染的授权。

`computer` 必须设置 `JG_COMPUTER_CACHE` 和 `JG_COMPUTER_CONTROL_FILE`。控制文件和状态服务契约见 [docs/protocol.md](docs/protocol.md)。服务端实现不在本包中；缺失或无效时返回 `CONTROL_UNAVAILABLE`，不可用静态假状态或全局放行替代。原生截图/输入需要真实 Windows 桌面，不能从核心测试通过推断真实输入已验收。

源代码中的原宿主进程名称仅用于保留已有窗口保护策略，不代表附带这些客户端，也不是可分享的认证凭据。若集成到其他宿主，必须实现同等的进程身份、进程树及受保护窗口规则。环境过滤前缀用于隔离调用方环境，不能为精简代码直接删掉。相同 Windows 用户的 Shell 不属于本工具的系统沙箱。

## 独立测试

无需离线 ZIP、SU 基础插件或已编译 CAD DLL，可用安装完依赖的 Python 执行：

```powershell
python -B tests/run.py
```

测试已去掉依赖私有发行目录的命令行参数。`tests/run.py` 使用本包内部可清理的临时目录，逐文件进程隔离运行，输出实际成功/失败/跳过数和耗时，并生成 [validation.json](validation.json)。支持 Windows x64 / Python 3.13；不同平台的跳过不计为通过。

| 测试文件 | 覆盖与限制 |
| --- | --- |
| test_scene_launch.py | 注入插件、注册表查询与启动器，不真实启动建模软件 |
| test_computer_use.py | 合成图片与 FakeDesktop，窗口授权、拒绝与坐标策略，不发送真实输入 |
| test_asset_library.py | 本地临时素材、检索和 PowerShell junction 越界；需要 Windows 和 FTS5 |
| test_cad_tools.py | 自制 DXF、裁切/导出、转换器 mock，不运行商业转换器 |
| test_blender.py | 本地 HTTP 与 stdio MCP 握手、桥接请求、bpy mock 及临时安装路径 |
| test_autocad.py | 本机临时命名管道、身份/版本与 schema；未编译或安装 CAD 插件 |
| test_scenes.py | 场景目标、删除授权和身份变化协议 |
| test_desktop_profile.py | Windows 用户令牌环境及失败时句柄释放 |

未纳入核心测试的覆盖：原 Max 的 12 个 `test_max_*.py`、Max/SU 安装测试、完整混合场景测试和 SU 工具测试需要未包含的外部库；AutoCAD 两个原编译产物/安装测试已从本包测试副本移除，并未运行；Ruby 两个独立测试与依赖基础 operations 的批次测试保留在桥接目录，本次未运行。没有用假 DLL、宽松 mock 守卫或跳过标记制造“全部宿主通过”。

发布前运行 `python -B tests/release_check.py` 检查全目录语法、禁止文件、私人路径与凭据模式。这个本地扫描只能检查已知模式，不能证明不存在任意未知秘密或确认第三方版权；发布者仍需检查差异与来源。测试日志不包含用户工程内容，发布证据只记录相对测试名与版本。
