# 调用方协议

## 场景目标

`JG_SCENE_TARGET` 指向用户明确选中的本地绝对 JSON 文件，UTF-8，最多 32768 字节。尚未选择时可保存 `{}`，此时写入必须拒绝。用户在发现报告中选择一条，不从文件名推测身份。

```json
{
  "kind": "blender",
  "id": "<DISCOVERED_DOCUMENT_ID>",
  "pid": 1234,
  "path": "C:/Projects/demo/room.blend",
  "name": "room.blend",
  "count": 0,
  "version": "<DISCOVERED_HOST_VERSION>",
  "allowDelete": false
}
```

`kind` 为 max3d/sketchup/blender/autocad；pid 为实际正整数进程 ID；id/version 必须使用发现结果原值。图纸未保存时 path 可为空，count 可为 null。用户授权删除时只能使用 JSON 布尔 true，字符串或数字不表示授权。禁止把示例的 PID/ID 当真实目标使用。

写入还必须携带最近只读请求返回的 revision。软件、文档、进程或版本变化后重新选择；结果不明先只读核实。协议文件提供同一用户下的目标选择，不是防止同一用户恶意 Shell 的权限隔离。

## computer 的调用方控制服务（未附实现）

`JG_COMPUTER_CONTROL_FILE` 指向仅当前用户可读的本地 JSON 能力文件，最多 4096 字节，结构为 `{"url":"http://127.0.0.1:<PORT>","token":"<RUNTIME_GENERATED_TOKEN>"}`。token 必须由安全随机数生成，是 32 字节的无填充 base64url 文本（43 字符），不得硬编码。url 不带路径、查询、用户信息或片段。

调用方仅监听回环随机端口，校验精确 Host、Bearer token，拒绝所有 Origin；控制文件及实例记录应受当前用户 ACL 保护，退出时失效并删除。不在日志、配置模板或模型上下文暴露真实令牌。

- `GET /state` 返回实时窗口保护状态：`guiReady` 布尔值；`protectedPids` 为宿主各角色到正整数 PID 或 null 的映射；`scene` 为下列对象。
- `scene.sceneOnline` 和 `scene.allowDelete` 为布尔，`scene.scenePid` 为已选择目标的正整数 PID 或 null，`scene.knownModelingPids` 为已核实的建模软件 PID 数组。
- `protectedPids` 中 `winformsPid` 仅在匹配支持的客户端进程身份时接受；还必须保护宿主/引擎/浏览器辅助进程及其受信任后代，不能只填空映射假装安全。
- 输入动作只有 `guiReady=true` 才允许。服务不可达、结构无效或进程身份变化时拒绝，不能退化为无保护输入。
- `POST /scene/launch-blank` 接收 `software`（四种 kind 之一）、可选整数 `waitSeconds`（10–120）。调用方必须串行启动、处理取消与迟到结果、以真实用户环境启动并核实新文档，再经用户授权写目标文件；已存在 AutoCAD 时不得抢绑旧图。不得接收任意 Shell 命令。

本包 computer 的启动工具调用上述 POST，不会凭控制文件自己创建该服务。GET/POST 不执行未知来源 URL。对拒绝、取消、超时或身份不明的结果，不得自动重试输入或启动。

## 桥接边界

Blender 使用带随机令牌的回环 HTTP 和主线程队列；AutoCAD 使用同用户命名管道及服务器 PID 核对。Max/SU 的基础传输与安装器由外部宿主提供，本包的扩展不能替代这些组件。宿主脚本不是通用不可信代码沙箱，按对应软件许可和用户信任边界使用。
