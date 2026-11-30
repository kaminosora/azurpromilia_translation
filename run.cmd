@echo off
setlocal
chcp 65001 >nul
where py.exe >nul 2>nul
if errorlevel 1 goto try_python
py -3 -X utf8 -B "%~dp0full_translation.py" %*
goto finish
:try_python
where python.exe >nul 2>nul
if errorlevel 1 goto missing
python -X utf8 -B "%~dp0full_translation.py" %*
goto finish
:missing
echo Python 3.9 or later is required. Install Python for Windows and try again.
set "azp_result=1"
goto wait_for_key
:finish
set "azp_result=%errorlevel%"
:wait_for_key
if not defined AZP_NO_PAUSE pause
exit /b %azp_result%
