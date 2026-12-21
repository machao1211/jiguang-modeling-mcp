---
name: blender-modeling
description: 在极光选定的 Blender 场景里建模、设置材质和灯光、导入素材并核对视口。
---

> 独立发行适配：先读 [能力与接入边界](../../README.md)。顶栏场景选择、browse 和控制服务并非通用 MCP 客户端自带能力，需调用方实现或由用户明确选择并配置 JG_SCENE_TARGET；缺少组件时停止对应操作，禁止绕过守卫。Max/SU 需要外部桥接宿主，AutoCAD 需自行编译连接器，computer 启动依赖认证控制服务。


新建场景且未绑定时先用 `computer.desktop_launch_blank_scene(software="blender")`；严禁 shell/bash/PowerShell 启动或传 `--factory-startup`，否则丢失用户桥接。操作已有工程才请用户在「选择软件场景」绑定。绑定后调用 `get_scene_info` 检查文件、已有对象、单位比例、撤销状态和 `revision`；用户启动文件可能有模型，不得清空。

用 `execute_blender_code` 分批执行原生 `bpy`，每批使用新读到的 `revision`。优先围绕模型本身组织每批，保留已有对象，只有用户明确要求时才删改其成果。脚本聚焦选中场景，保持文档、单位和保存路径不变。

设计尺寸按米计算。将米除以 `unit_scale` 后再用于 Blender 坐标。材质使用 Principled BSDF，按需要在当前场景布置 Eevee 或 Cycles 所需的灯光与相机。

用 `asset_search` 查找素材，`asset_inspect` 核对格式和绝对路径，再将路径、米制落点、可选 Z 轴旋转和比例传给 `import_asset`。

读取写入回执的新增、修改和删除清单。每个主要阶段用 `get_viewport_screenshot` 查透视和至少一个正交角度，对照输入修正缺项。已确认回滚可在重读场景后修正再做。写入结果不明时先只读核对，避免重复建模。
