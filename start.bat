@echo off
setlocal

cd /d "%~dp0"

set "PY_EXE="
if exist ".venv\Scripts\python.exe" (
    set "PY_EXE=.venv\Scripts\python.exe"
) else (
    where py >nul 2>nul
    if %errorlevel%==0 (
        set "PY_EXE=py"
    ) else (
        where python >nul 2>nul
        if %errorlevel%==0 set "PY_EXE=python"
    )
)

if "%PY_EXE%"=="" (
    echo [ERROR] Nie znaleziono interpretera Python.
    echo.
    echo Zainstaluj Python albo utworz virtualenv:
    echo   py -m venv .venv
    echo   .venv\Scripts\python -m pip install -r requirements.txt
    pause
    exit /b 1
)

echo [INFO] Uruchamiam launcher_ui.py przez: %PY_EXE%
%PY_EXE% launcher_ui.py
set "EXIT_CODE=%errorlevel%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] Launcher zakonczyl sie kodem: %EXIT_CODE%
    echo Jesli brakuje bibliotek:
    echo   %PY_EXE% -m pip install -r requirements.txt
    pause
)

exit /b %EXIT_CODE%
