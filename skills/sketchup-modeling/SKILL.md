---
name: sketchup-modeling
description: 通过本地 sketchup MCP 在 SketchUp 中自主分批建模、编辑已有群组/组件、导入 SKP 素材、算量与多视角视觉验收。
---

> 独立发行适配：先读 [能力与接入边界](../../README.md)。顶栏场景选择、browse 和控制服务并非通用 MCP 客户端自带能力，需调用方实现或由用户明确选择并配置 JG_SCENE_TARGET；缺少组件时停止对应操作，禁止绕过守卫。Max/SU 需要外部桥接宿主，AutoCAD 需自行编译连接器，computer 启动依赖认证控制服务。


新建场景且未绑定时先用 `computer.desktop_launch_blank_scene(software="sketchup")`，以真实用户环境打开模板副本并自动连接，严禁 shell/bash/PowerShell 启动。操作已打开工程才请用户在顶栏「选择软件场景」选择。绑定后全程使用 `sketchup` MCP（`su_*` 工具），不另开脚本通道。模板可能含人物，不得擅自删除；自动连接曾被用户关闭时请用户恢复扩展设置。

## 1. 起手预检
- 先调 `su_scene_info(session, offset=0, keyword="")` 获取当前 `revision`、选区、相机、材质、标签与顶层实体；每次写入使用最新读到的 `revision`。
- 写入要求退出群组/组件编辑、切回选择工具、活动标签为 `Untagged`。若工具返回具体前置提示，简洁告知用户按对应快捷键（如 `Esc` / 空格）后继续。
- 保留原厂模板人物及用户已有无关模型，不替用户撤销或保存。

## 2. 自主建模与编辑
- **复杂造型与重复构件（主力）**：优先使用 `su_exec_ruby(session, revision, name, code)`，每批在独立群组 `entities` 内建模，出错自动整批回滚。
  - 支持局部变量、数组、算术、分支、循环、简单函数、`times`、`each`、`map`、`puts`、`Math`。
  - **注意：Ruby 数值默认英寸**，长度务必写 `1200.mm`，角度写 `90.degrees`，点/向量用 `point(x,y,z)`、`vector(x,y,z)` 或三元数组。
  - 几何与样式 API：`entities.add_group`、子组 `entities`、`add_face`、`add_line`、`add_edges`、`add_curve`、`add_circle`、`add_arc`；面支持 `reverse!`、`pushpull`、`followme(edges)`（路径放样，适用于踢脚线、线脚、栏杆、管件）；边支持 `soft=`、`smooth=`、`hidden=`；材质用 `rgb(r,g,b)`；群组支持 `transform!`（`translation`、`rotation`、`scaling`）。
  - 单批预算：代码 ≤ 180 KB、50 万步、15 秒；大型场景按构件自主拆批连续推进。刚完成的上一批若需重建，传回 `result.replace_key` 原地替换。
- **修改与清理已有模型**：对场景中已有的顶层群组/组件，用 `su_transform_entities`（按 `entity_ids` 平移、绕底面中心 Z 轴旋转、统一缩放、显隐）或 `su_delete_entities`（按 `entity_ids` 精确删除）。
- **素材导入与内置工具**：导入本机 `.skp` 素材用 `su_import_asset(session, revision, path, position_mm, scale=1, yaw_deg=0)`（底面中心定位）；也可用 `su_create_box`、`su_extrude_face`、`su_offset`、`su_paint`、`su_furniture`、`su_takeoff`（算量）等工具。

## 3. 视觉验收与交付
- 每阶段用 `su_capture_viewport`（支持 `eye_mm`、`target_mm`、`up` 或 `entity_ids` 聚焦）读取 PNG 截图，检查比例、方向、材质与穿插，发现偏差直接修正。
- 自主推进至整项任务完成，交付时简洁汇报新建/修改内容、关键尺寸与未完成项。
