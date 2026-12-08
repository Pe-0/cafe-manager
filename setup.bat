@echo off
setlocal
cd /d "%~dp0"
set "LOG=%~dp0setup-log.txt"
(echo ---- %DATE% %TIME% ----)>>"%LOG%"

echo Cafe Manager setup. This can take a few minutes.
echo.
echo Looking for a Python to start with:
set "PY="
call :probe py -3
if not defined PY call :probe python
if not defined PY call :probe python3
if not defined PY for %%v in (314 313 312 311 310) do call :tryapp %%v
if not defined PY goto :nopython

echo.
echo Starting with: %PY%
echo setup.py picks the Python that can run SQLCipher and restarts itself in it.
echo.
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
%PY% setup.py %*
(echo setup.py exit code: %ERRORLEVEL%)>>"%LOG%"
echo.
echo Press any key to close this window.
pause
exit /b 0

:probe
if defined PY exit /b 0
%* -c "import sys" >nul 2>nul
if errorlevel 1 (
  echo   %*        not here
  exit /b 0
)
set "PY=%*"
echo   %*        ok
exit /b 0

:tryapp
if defined PY exit /b 0
if not exist "%LOCALAPPDATA%\Programs\Python\Python%1\python.exe" (
  echo   Python%1      not here
  exit /b 0
)
set "PY="%LOCALAPPDATA%\Programs\Python\Python%1\python.exe""
%PY% -c "import sys" >nul 2>nul
if errorlevel 1 (
  set "PY="
  echo   Python%1      found but will not run
  exit /b 0
)
echo   Python%1      ok
exit /b 0

:nopython
echo.
echo No Python found on this computer, so nothing was built.
echo Install Python 3.12 from python.org, tick "Add python.exe to PATH", then run setup.bat again.
(echo result: no Python found)>>"%LOG%"
echo.
pause
exit /b 1
