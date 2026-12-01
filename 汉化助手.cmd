@echo off
setlocal DisableDelayedExpansion
if not "%~1"=="" goto cli
where pyw.exe >nul 2>nul
if not errorlevel 1 (
    start "" pyw.exe -3 -X utf8 -B "%~dp0desktop_backend.py"
    exit /b
)
where pythonw.exe >nul 2>nul
if not errorlevel 1 (
    start "" pythonw.exe -X utf8 -B "%~dp0desktop_backend.py"
    exit /b
)
echo Python 3 with Tk is required. Please install Python for Windows.
pause
exit /b 1
:cli
chcp 65001 >nul
where py.exe >nul 2>nul
if errorlevel 1 goto python
py.exe -3 -X utf8 -u -B "%~dp0full_translation.py" %*
exit /b %errorlevel%
:python
python.exe -X utf8 -u -B "%~dp0full_translation.py" %*
exit /b %errorlevel%
