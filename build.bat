@echo off
setlocal
cd /d "%~dp0"
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
echo === Cafe Manager build ===
echo.
rem Find Python the same way setup.bat does: py -3, then python, then python3.
set "PY="
py -3 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if not defined PY python -c "import sys" >nul 2>nul
if not defined PY if not errorlevel 1 set "PY=python"
if not defined PY python3 -c "import sys" >nul 2>nul
if not defined PY if not errorlevel 1 set "PY=python3"
if not defined PY goto nopython
echo Using %PY%.
echo.
%PY% -m pip install --upgrade pip
if errorlevel 1 echo pip could not be upgraded - carrying on with the pip that is here.
%PY% -m pip install pyinstaller sqlcipher3-wheels
if errorlevel 1 goto fail
%PY% -c "import sqlcipher3.dbapi2" >nul 2>nul
if errorlevel 1 echo NOTE: no SQLCipher for this Python, so this build stores the database unencrypted.
if errorlevel 1 echo       For an encrypted database, build on Python 3.10 to 3.14.
echo.
echo --- tests
%PY% test_license.py
if errorlevel 1 goto fail
%PY% test_license_db.py
if errorlevel 1 goto fail
%PY% test_voucher.py
if errorlevel 1 goto fail
%PY% test_api.py
if errorlevel 1 goto fail
%PY% test_sync.py
if errorlevel 1 goto fail
%PY% test_ui.py
if errorlevel 1 goto fail
echo.
echo --- packaging
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist
%PY% -m PyInstaller cafe.spec --noconfirm
if errorlevel 1 goto fail
echo.
echo --- checking the exe
dist\CafeManager.exe --selftest
if errorlevel 1 goto fail
echo The line above must say sqlcipher=True - that means the encryption library is inside the exe.
echo.
echo Done: dist\CafeManager.exe
echo Copy that one file to the cafe computer. The database and license live next to it.
exit /b 0

:nopython
echo.
echo BUILD FAILED - no Python found on this computer.
echo Install Python 3.12 from python.org with "Add python.exe to PATH", then run build.bat again.
exit /b 1


:fail
echo.
echo BUILD FAILED - nothing usable was produced. Fix the error above and run again.
exit /b 1
