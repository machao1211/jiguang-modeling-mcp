---
name: asset-library
description: 搜索本机模型素材，查看预览和贴图，向已选建模场景合并落位。
---

> 独立发行适配：先读 [能力与接入边界](../../README.md)。顶栏场景选择、browse 和控制服务并非通用 MCP 客户端自带能力，需调用方实现或由用户明确选择并配置 JG_SCENE_TARGET；缺少组件时停止对应操作，禁止绕过守卫。Max/SU 需要外部桥接宿主，AutoCAD 需自行编译连接器，computer 启动依赖认证控制服务。


用 asset_search 查找模型。关键词按空格组合，可指定 formats。新放入的素材可用 refresh=true 更新。
查看预览后用 asset_inspect 核实路径、贴图和目标软件。未设置目录时引导打开「选择软件场景 → 素材库目录」。
导入前核对所选软件、文档、版本和素材来源。只导入用户信任的文件。按底面中心定位。
Max 使用 merge_max_asset，SketchUp 使用 su_import_asset，两者位置均传毫米。Blender 的 import_asset 使用米。
导入后只读检查对象和视图，确认落位、比例、方向和缺失贴图，结果不明时不要重复导入。
