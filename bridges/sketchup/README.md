# SketchUp 扩展源码

su_draw.rb 为受限绘图解释器，su_views.rb 为视口与素材操作，su_batch.rb 为批次协议。
三者扩展 JGSketchUp 模块，需要另行提供基础入口、事务 operations、文档会话、请求路由和授权宿主，不是完整扩展。
未附基础 RBZ、assistant.py、plugin_install.py，也未赋予其再分发许可。
在自行核实版本和许可的宿主中 require 对应文件，不猜测不存在的服务器入口。

独立 Ruby 测试命令：ruby test_su_draw.rb 与 ruby test_su_views.rb；本次未运行。
test_su_batch.rb 需外部 su-mcp/plugin/jg_su/operations.rb 和基包路径参数，本包不具备该依赖，未运行。
