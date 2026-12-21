---
name: max-modeling
description: 通过本地 max3d MCP 在 3ds Max 中自主建模、赋材质、布景、导入素材与多视角视觉验收。
---

> 独立发行适配：先读 [能力与接入边界](../../README.md)。顶栏场景选择、browse 和控制服务并非通用 MCP 客户端自带能力，需调用方实现或由用户明确选择并配置 JG_SCENE_TARGET；缺少组件时停止对应操作，禁止绕过守卫。Max/SU 需要外部桥接宿主，AutoCAD 需自行编译连接器，computer 启动依赖认证控制服务。


新建场景且未绑定时先用 `computer.desktop_launch_blank_scene(software="max3d")`，严禁 shell/bash/PowerShell 启动，以保留真实用户插件。冷启动可能较慢，结果不明不得重复启动。操作已有工程才请用户在顶栏「选择软件场景」选择。绑定后使用 `max3d` MCP，不另连窗口或用离线导出替代实机建模。

## 1. 起手预检与单位
- 首次及每批写入前调 `get_scene_safety` 获取 `pid`（`target_pid`）、`revision`（`scene_revision`）、`safeMode` 和 `unitsPerMM`；按需用 `query_scene` 查看已有对象、图层、选区与材质。
- 按任务主体判断项目类型。仅在新建空白场景（未命名、无改动、零对象、零选区、起始帧）首次建模前调用 `prepare_project_units(project_type=..., target_pid=..., scene_revision=...)`，同时设置系统和显示单位。室内 `interior` 用 mm，建筑单体 `architecture` 用 cm，园区、城市等鸟瞰总图 `aerial` 用 m。室内俯视检查仍属室内。
- 已有工程、用途不明或仅查看、出图时保留原单位。工具拒绝时不要重置场景或用脚本强行切换。切换后重新预检并核对 `unitsPerMM`（依次应为 1、0.1、0.001），结果不明先只读复核。
- 给使用系统单位的工具传参时，毫米坐标和尺寸乘一次当前 `unitsPerMM`。标明 `_mm` 的参数直接传毫米。
- 用户未指定位置时，新建独立模型以世界原点 (0,0,0) 为基准。室内、建筑和场地将主体平面中心放在 X=0、Y=0，首层地面完成面为 Z=0。单独建落地家具时底面中心落在原点。组合模型只定位整体，各构件按布局偏移，共用同一个基准。续建已有工程、按图定位或指定标高时沿用对应坐标，不移动已有对象。

## 2. 工具选择
- **基础造型优先保留 Max 原生可编辑参数**。墙、板、柜体等使用 Box，圆柱、球体、轮廓挤出等用对应原生对象、样条线与修改器。不为方便批量生成而转网格或塌陷。
- `create_batch(script=...)` 每行一个物体，底面中心定位，最多 12 个，使用唯一名称。支持 `box("名",x,y,z,宽,深,高)`、`cylinder("名",x,y,z,半径,高)`、`sphere("名",x,y,z,半径)`。仅软包等造型确有圆角时可用 `chamferbox("名",x,y,z,宽,深,高,圆角半径)`。也可使用 `create_object` 和 `draw_spline`。
- **硬装不切小圆边**。墙地顶、洞口、门套、柜板、踢脚线、台阶等保留直角和硬边。禁止为增加高光统一倒角、加圆边或全局平滑。仅设计中真实存在的弧面局部平滑，端盖、折线与平直面保持硬边。原生对象、修改器、网格和脚本同样遵守。
- **踢脚线首选连续样条线加扫描**。沿连续墙脚用 `draw_spline` 绘制连续折线（遇门洞或设计开口处分段断开，不横穿封堵），配合 `add_modifier` / `set_modifier_property` 添加 `Sweep`（扫描）修改器并保留原生可编辑参数，不要用多段零散 Box 拼凑或随意塌陷。无特殊说明时使用直角矩形截面，默认高 `30 mm`、厚 `10 mm`（向系统单位参数传值时乘一次 `unitsPerMM`），关闭多余圆角、倒角与平滑。路径与对象轴心均落在底部地面完成面（非截面中心），截面底边贴地、背面紧贴墙体内表面（核对扫描朝向，防止向墙内反翻或悬空）；连续转角由同一条样条线一次扫描闭合，端头与门套、柱边及墙段收口贴齐，底面、背面和转角均不漏缝，并结合近景/正交视口截图或 `check_shell_contacts` 复核贴合。
- 通过 asset_search、asset_inspect 找到受信任的素材后，优先用 merge_max_asset 导入单个 MAX、FBX 或 OBJ。position_mm 直接传毫米，不再乘 unitsPerMM；旋转和缩放后按底面中心落位。检查材质与贴图。
- 修改或删除现有对象前，先用 select_objects 精确选取并复核唯一名称和编号。删除须有用户明确要求。smart_import 指定已配置的素材目录，recursive=false；贴图变量以 jg_ 开头，属性使用简单字面量。
- **原生对象难以表达的复杂造型**：在工作区用本地 Python 计算世界坐标顶点、三角面（顶点序号从 1 开始，注意法线朝向）、可选 UV 与视口显示色，写成 UTF-8 JSON 后调 `create_mesh_batch(path=本地绝对路径)` 写入所选 Max。
  - 示例：`{"meshes":[{"name":"面板01","vertices":[[0,0,0],[1,0,0],[0,1,0]],"faces":[[1,2,3]],"uvs":[[0,0],[1,0],[0,1]],"color":[168,158,142]}]}`
  - 默认不平滑。仅真实连续弧面可在对应网格中设置 `"curved_faces":[2,3]`，填从 1 开始的三角面序号。相接但需要硬折的不同弧面分开建。
  - 单批上限：12 个网格、文件 ≤ 512 KiB、转换后网格数据 ≤ 96 KiB。遇到超限或校验报错时，直接拆分网格并继续，不要停下来询问用户。
- **材质、编辑、层级与导入（原生结构化工具）**：直接使用 `assign_material`、`set_material_property`、`set_material_properties`、`create_texture_map`、`set_texture_map_properties`、`set_sub_material`、`create_material_from_textures`、`get_materials`、`get_material_library`、`get_material_slots`、`transform_object`、`clone_objects`、`add_modifier`、`set_modifier_property`、`remove_modifier`、`set_modifier_state`、`make_modifier_unique`、`boolean_operation`、`edit_vertices`、`manage_layers`、`manage_groups`、`set_parent`、`get_hierarchy`、`set_visibility`、`select_objects`、`set_object_property`、`delete_objects`、`smart_import`。
- **Max 内置 Python（可选）**：仅当 `safeMode=false` 且原生工具无法满足时调用 `execute_python(script=...)`（内置 `pymxs.runtime` 别名 `rt`）。若返回 `SAFE_MODE`，立即改用 `create_mesh_batch` 与原生结构化工具，无需关闭安全模式或重选场景。

## 3. 地板、种植和分组
- 按用户目标选择做法。下列工具是优先路径。内置适配不匹配、插件未检出或返回 `needsDiscovery` 时，当前构件尚未完成。自行用 `search_plugin_classes(query=...,target_pid=...,scene_revision=...)` 搜索中文、英文、简称、厂商、类名和 ID，必要时按 `nextOffset` 翻页。地板可查地板、floor、parquet，植物可查 forest、scatter、散布、proxy。结合 `list_plugin_classes`、`inspect_plugin_class`、`inspect_plugin_instance`、已有工程对象、插件安装目录、随附示例和官方文档确认真实接口与可用性。没有固定白名单。根据实测用原生对象、修改器、现有模板或获准的脚本完成，先验证小范围再扩大。不擅自下载安装插件、购买授权或运行来源不明的脚本。
- 居中铺地用 `create_floor(name="客厅地板",width_mm=5600,depth_mm=4000)`。默认 `x_mm=0,y_mm=0,top_mm=0`，顶面中心和轴心在原点，地板底面 Z=-50 mm，封缝片 Z=-50.1 mm。用实际几何最高点复核完成面，家具底面贴合完成面。若改用底面定位的 Box，起点 Z 为完成面标高减 50 mm。分区或多层建模时显式传入各区中心和完成面标高，保留洞口。板长宽按设计选取。
- 优先保留 FloorGenerator 修改器，成品厚度统一 50 mm，纵横缝均为 0.5 mm，不调整插件的切角开关、尺寸、分段或轮廓。确认无可用插件后才传 `allow_plain=true`，保留 50 mm 厚的原生实体。核对 `method` 和实际顶底标高，检查同尺寸的 `名称_封缝` 平面位于底面下 0.1 mm，赋不透光材质并保持渲染和投影开启。楼板、地板与封缝片分开，禁止把地板铺在既有完成面上导致房间净高减少。
- 大面积种植先确认种植面边界、道路和建筑避让区，准备场景内真实植物源。调用 `create_planting(surface="种植范围",sources=["乔木源"],name="庭院乔木",max_instances=80,seed=1)`，按面积与株距确定数量上限。优先 Forest Pack。默认自动查找同源模板，兼容的 Forest 8 可在没有模板时直接创建。仅在需要指定同源模板时传 `forest_template`。遇到 `needsDiscovery` 自行查找其他 Forest 建模办法，确认不可用后传 `chaos_only=true` 使用 Chaos Scatter。核实返回的插件、实际实例数、落地、疏密和范围。
- 两者均不可用时才用代理摆放。优先复用已有 VRayProxy、CProxy 等与渲染器匹配的植物代理，也可从受信任的 MAX 素材导入带代理的对象。核实外部文件可用，再选中代理源，用 `clone_objects(names=["乔木代理"],mode="instance",offset=[dx,dy,dz])` 按设计落点相对源对象偏移，偏移量使用系统单位。不能把高面数独立副本或占位几何说成代理。插件调用结果不明时先核实有无残留，不能叠加两套植物。
- 每个单元建完并赋材质后，先用 `select_objects(names=[...])` 精确选择本次创建的成员，再用 `manage_groups(action="create",name="茶几_01",names=[...])` 创建 Max 原生组。墙段和过梁归墙体组，吊顶板、灯槽和跌级归独立的吊顶组。每一件家具各成一组，包括它的腿、面板、五金、坐垫等。桌椅分组，每把椅子单独一组，整套沙发按独立可移动单元分组。不得合并网格、只建图层或把整屋家具塞进一组。已正确成组的成品不再套组，不改无关旧物体。
- 用 `get_hierarchy(name=组名)` 核对每组成员、漏件和串组，交付时说明墙体、吊顶和家具的组数。组内每个构件保持独立可编辑。
- **选区超限与清空选区自愈**：常规操作选区上限为 500 个对象（`delete_objects` 维持 100）。若 `selectionTruncated=true` 或需要清空当前大选区，直接调用 `select_objects(clear=true, target_pid=..., scene_revision=..., continue_edit=...)` 自行清空并改按单组操作，**禁止弹窗让用户在 3ds Max 视口手工点击空白处取消选择**。
- **受控界面兜底**：若管道因模态弹窗或工具状态暂时阻塞，先调 `control_max_ui(action="inspect_dialogs", target_pid=...)` 查看弹窗与安全按钮；仅在确认安全时用 `dismiss_dialog`（只允许点击安全白名单按钮）、`clear_selection`（发送 `Ctrl+D`）或 `escape`（发送 `Esc`）自行恢复并继续任务。严禁用于删除、覆盖、不保存等破坏性操作。

## 4. 连续推进与稳定性
- 普通错误不中断整项任务。读失败可重查，输入错误改参数，插件缺失自主查找，工具受限换可用方法。某一步暂时无法完成就记录它，继续做不依赖它的部分，之后回来补齐。只有危险或授权不明的动作暂停核实，不能因为一个工具拒绝就终止整项任务。
- 自主决定造型结构、拆批顺序与配色，按阶段串行建完整个场景，不要每建完一部分就向用户弹窗确认。
- 同任务下一批写入原样传递上批返回的 `continueEdit` 给 `continue_edit`（写前校验失败如超 96 KiB 未触碰场景，原 `continueEdit` 仍然有效；若需要更新本次会话自动创建的进度 `.max`，直接继续即可，不要弹选项打断用户）。
- 若返回 `reviewKey`，调 `review_last_edit(review_key=...)` 只读复核一次后继续；若写入超时或结果不明，先只读核对 `query_scene` 再补建缺失项，不盲目重放整批。
- 除非用户明确要求，不删除、覆盖或塌陷用户原有对象，不启动最终渲染。

## 5. 室内防漏光
- 先完成有厚度的地面基层、四周墙体和顶板，逐段核对整个围护结构。楼板覆盖到墙下，墙脚接基层，墙顶接顶板。检查转角、隔墙交接、窗台、过梁、门窗框与洞口四周。不要用面层、装饰线或踢脚线掩盖缝隙。
- 只保留设计进光口。不得封死门窗或通道，内门接相邻封闭空间，按设计处理外门和门后空间。俯视核查临时隐藏的顶板须恢复，明确要求开顶或剖切展示时说明敞开范围。核对外壳可渲染、投影和材质不透光，不靠调暗环境遮掩问题。
- 围护完成后和修改后用 `check_shell_contacts(pairs=[["楼板","西墙","z"],["西墙","顶板","z"]],target_pid=...,scene_revision=...)` 检查预期相接的构件，每组沿指定轴小坐标侧在前。分段覆盖墙脚、墙顶、转角和洞口边，不跨设计留洞测量。
- `gap_mm` 正值表示间隙，负值检查搭接是否合理。检查另外两轴的实际搭接范围。缺少搭接或 `needs_review` 时用剖面和正交视图复核，尤其是异形、旋转和带修改器的构件。修复后重新测量。单处相接不能证明整圈封闭，未实际渲染只报告几何检查结果。

## 6. 视觉验收与交付
- 每完成一个主要阶段，调 `capture_viewport` 或 `capture_multi_view` 读取实际截图，检查比例、落地、对齐、穿插、材质与构图，发现问题直接修正后再进入下一阶段。
- 交付时简洁汇报已完成构件、场景对象数、自动保存路径（如有）及待补充项。
