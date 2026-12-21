---
name: autocad-modeling
description: 通过极光 AutoCAD 连接器核对活动图纸、分批绘图与修改、截图和导出。支持 AutoCAD 2020–2026。
---

> 独立发行适配：先读 [能力与接入边界](../../README.md)。顶栏场景选择、browse 和控制服务并非通用 MCP 客户端自带能力，需调用方实现或由用户明确选择并配置 JG_SCENE_TARGET；缺少组件时停止对应操作，禁止绕过守卫。Max/SU 需要外部桥接宿主，AutoCAD 需自行编译连接器，computer 启动依赖认证控制服务。


新建场景且未绑定时先用 `computer.desktop_launch_blank_scene(software="autocad")`，严禁 shell/bash/PowerShell 启动。已有 AutoCAD 运行时不能证明新图身份，需用户在软件中新建空白图，再在「选择软件场景」选目标。发现不到窗口时检查连接器状态；安装或修复后由用户保存图纸再重启，结果不明不重复启动。

1. 用 autocad_document_info 读取图纸路径、绘图单位、布局、图层、选区和 revision。不要根据文件名猜单位。查大图和跨图幅分析可用 cad-reader，当前活动图纸的选区和实时编辑用本连接器。
2. 用 autocad_query_entities 按图层、范围或句柄回读结构化图元。范围是 [minX,minY,maxX,maxY]，使用当前图纸坐标。句柄以十六进制字符串原样传递。
3. autocad_edit 在选定文档与版本下提交一批事务。支持直线、多段线、圆、弧、文字、对齐标注、已有块、闭合边界填充，以及按句柄移改删、创建和调整图层。坐标使用图纸单位，角度使用度数。按用户要求选定图元，已有成果按需保留。填充依赖已有边界句柄，先核对上批写入回执。
4. 用返回的 revision 和 verified 核对批次，按需查询实际尺寸、标注和对象数量。用 autocad_viewport 检查当前视口。结果不明时重新查询，避免重复执行。收到既有变更提示时重新读取当前图纸。
5. 用户需要撤回上批且场景未变化时，可用 autocad_undo_last。将图纸复制到新文件时，用 autocad_export_copy 输出指定 DWG 或 DXF 绝对路径，保留活动图纸。已有目标文件会被保护。
