# AutoCAD 自行编译

仅提供源代码和构建脚本，不附 SDK、参考程序集、编译器或 DLL。
Windows x64、PowerShell 7.4；自行合法提供 Autodesk API 参考程序集、.NET 8 SDK 和编译器工具集。
build.ps1 列出 Autodesk NuGet 23.1/24.0/25.0/25.1、.NET 8.0.11 和 Roslyn 4.11.0 的参考目录布局，ReferenceRoot 需按该结构准备。

```powershell
pwsh -File bridges/autocad/build.ps1 -ReferenceRoot <SDK_REFERENCE_DIR> -Destination <REPO_DIR>/src/JiguangCAD.bundle
```

输出目录必须不存在，构建产物邻接 plugin_autocad.py。核对本机 SDK/宿主兼容性与使用条款，本次未构建或验收真实宿主。
用户显式运行 python -B src/scenes.py --plugin autocad install 才安装；先保存关闭软件，再按提示重启。
管道仅允许同一用户，并核对服务器 PID、文档、版本和 revision；结果不明先只读核实，不重放写入。
