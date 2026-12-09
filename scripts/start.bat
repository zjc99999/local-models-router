@echo off
REM LMR 启动脚本 (Windows)
REM 用法: scripts\start.bat [端口]
setlocal
cd /d "%~dp0.."
where python >nul 2>nul
if errorlevel 1 (
  echo 错误: 找不到 Python，请先安装 Python 3.9+ 并加入 PATH。
  exit /b 1
)
set "PORT=%~1"
if "%PORT%"=="" set "PORT=8080"
echo LMR 目录: %CD%
python -m lmr serve --port %PORT%
endlocal
