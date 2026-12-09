@echo off
setlocal
set "ROOT_DIR=%~dp0.."
where py >nul 2>nul
if %ERRORLEVEL%==0 (
  py -3 -c "import sys; sys.path.insert(0, sys.argv[1]); from scripts._cli import main_operaio; raise SystemExit(main_operaio(sys.argv[2:]))" "%ROOT_DIR%" %*
  exit /b %ERRORLEVEL%
)
python -c "import sys; sys.path.insert(0, sys.argv[1]); from scripts._cli import main_operaio; raise SystemExit(main_operaio(sys.argv[2:]))" "%ROOT_DIR%" %*
exit /b %ERRORLEVEL%
