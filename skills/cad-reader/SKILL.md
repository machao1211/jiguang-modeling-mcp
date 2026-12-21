---
name: cad-reader
description: 读取本机 DWG、DXF 图纸，用图幅、图层、文字、标注与毫米底图辅助建模。
---

> 独立发行适配：先读 [能力与接入边界](../../README.md)。顶栏场景选择、browse 和控制服务并非通用 MCP 客户端自带能力，需调用方实现或由用户明确选择并配置 JG_SCENE_TARGET；缺少组件时停止对应操作，禁止绕过守卫。Max/SU 需要外部桥接宿主，AutoCAD 需自行编译连接器，computer 启动依赖认证控制服务。


1. 先用 cad_info 查看单位、模型空间、布局、图框、图层和块。大图优先选择图幅。按图幅尺寸推断的图框需要看图核实。
2. 用 cad_render_region 查看整体布局，必要时按图层和坐标裁切局部图。图幅使用 frame_id，布局使用 layout。
3. 用 cad_query 查原始坐标、标注实测值和覆盖文字。kinds 支持 DIMENSION、TEXT、MTEXT、INSERT、elevation、door_window、wall_outline。过滤标题和索引后，再用标注与线段坐标相互核对。
4. 用户需要可编辑底图时，用 cad_export_underlay 输出新 DXF。输出是毫米单位，裁切框左下角移到原点。单位未声明时先核实 source_unit，纸空间与模型空间分开理解。
5. 建模时按报告的毫米换算比例使用坐标。区分图纸明确给出的数据与推断，缺尺寸时说明依据。

读取 DWG 会先尝试本机 AutoCAD Core Console，失败后尝试已安装或配置的 ODA File Converter。可以让用户直接提供 DXF。转换缓存和预览放在本机 CAD 缓存目录。原始文件保留。

底图保留二维几何，曲线按 0.5 毫米近似展开。外部参照及光栅图片不加载，布局视口中的外部参照和部分专用代理对象可能缺失。
