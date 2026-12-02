@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [错误] 未找到项目运行环境，请按 README.md 安装依赖。
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -X utf8 main.py %*
set "GNSS_EXIT_CODE=%ERRORLEVEL%"
if "%GNSS_EXIT_CODE%"=="0" ".venv\Scripts\python.exe" -X utf8 -c "import os; from pathlib import Path; import config,main; args=main.build_parser().parse_args(); target=config.resolve_path(config.OUTPUT_DIR) if args.output is config.DEFAULT else Path(args.output).resolve(); os.startfile(str(target))" %*
echo.
pause
exit /b %GNSS_EXIT_CODE%
