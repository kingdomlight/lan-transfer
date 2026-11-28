@echo off
chcp 65001 >nul
REM 一键打包桌面版 exe：双击运行 build_exe.bat，产物在 dist\lan-transfer.exe
REM 打包参数唯一来源是 lan-transfer.spec（本脚本只调用 spec，避免两套配置漂移）
cd /d "%~dp0"

echo [1/2] 同步依赖...
uv sync || (echo 依赖同步失败，请检查 uv 环境 & pause & exit /b 1)

echo [2/2] PyInstaller 打包中（约 1-3 分钟）...
uv run pyinstaller lan-transfer.spec --noconfirm || (echo 打包失败 & pause & exit /b 1)

echo 完成！
echo 产物: dist\lan-transfer.exe（单个文件，无 cmd 黑窗）
echo 运行日志写在 exe 同目录 app.log；关闭窗口即退出服务
pause
