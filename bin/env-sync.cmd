@echo off
setlocal
set "PYTHONUTF8=1"
set "SCRIPT=%~dp0env-sync"

where py >nul 2>nul
if errorlevel 1 goto try_python
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>nul
if errorlevel 1 goto try_python
py -3 "%SCRIPT%" %*
exit /b %ERRORLEVEL%

:try_python
where python >nul 2>nul
if errorlevel 1 goto try_python3
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>nul
if errorlevel 1 goto try_python3
python "%SCRIPT%" %*
exit /b %ERRORLEVEL%

:try_python3
where python3 >nul 2>nul
if errorlevel 1 goto no_python
python3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>nul
if errorlevel 1 goto no_python
python3 "%SCRIPT%" %*
exit /b %ERRORLEVEL%

:no_python
echo error: Python 3.9+ not found. Install Python 3.9+ and ensure py or python is on PATH. 1>&2
exit /b 1
