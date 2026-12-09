@echo off
setlocal
set "ROOT_DIR=%~dp0.."
where py >nul 2>nul
if %ERRORLEVEL%==0 (
  py -3 "%ROOT_DIR%\scripts\qwen_locale.py" %*
  exit /b %ERRORLEVEL%
)
python "%ROOT_DIR%\scripts\qwen_locale.py" %*
exit /b %ERRORLEVEL%
