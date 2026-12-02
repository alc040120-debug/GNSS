@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [错误] 未找到项目运行环境，请按 README.md 安装依赖。
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -X utf8 test_case.py
set "GNSS_EXIT_CODE=%ERRORLEVEL%"
echo.
pause
exit /b %GNSS_EXIT_CODE%
