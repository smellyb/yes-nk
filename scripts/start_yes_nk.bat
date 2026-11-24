@echo off
chcp 65001 >nul
cd /d "%~dp0.."

if exist "YES-NK.exe" (
    echo [YES-NK] 正在启动 YES-NK.exe 桌面客户端...
    start "" "YES-NK.exe"
    exit /b 0
)

echo [YES-NK] 正在检查 Python 桌面客户端运行环境...
if exist "..\yes-bd2\data\apps\yes-bd2\python\pythonw.exe" (
    if exist "..\yes-bd2\data\apps\yes-bd2\working\ok\__init__.py" (
        echo [YES-NK] 检测到同级 yes-bd2 运行环境，直接启动桌面客户端...
        start "" "..\yes-bd2\data\apps\yes-bd2\python\pythonw.exe" desktop_launcher.py
        exit /b 0
    )
)

if not exist ".venv\Scripts\python.exe" (
    echo [YES-NK] 首次运行，正在创建虚拟环境 .venv ...
    python -m venv .venv
    if errorlevel 1 (
        echo [错误] 未检测到 Python 3.11+，请先安装 Python 或直接运行根目录 YES-NK.exe。
        pause
        exit /b 1
    )
    echo [YES-NK] 正在安装 ok-script 与 PySide6 桌面依赖...
    .venv\Scripts\python.exe -m pip install --upgrade pip
    .venv\Scripts\pip.exe install -r requirements.txt
)

if not exist "assets\icon.png" (
    .venv\Scripts\python.exe tools\generate_icon.py
)

echo [YES-NK] 正在启动原生 Windows 桌面客户端...
start "" ".venv\Scripts\pythonw.exe" desktop_launcher.py
exit /b 0
