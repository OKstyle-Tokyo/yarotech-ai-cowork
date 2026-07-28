@echo off
REM YaroTech AI Cowork - One-shot setup for a new PC (manual run / double click)
REM Rules: ASCII only, resolve paths from %~dp0, no PowerShell / setlocal / for /f / chcp.
REM Idempotent: safe to re-run on an already configured PC.
REM Note: do NOT put ")" inside an "if (...)" block - cmd closes the block early.
cd /d "%~dp0"
REM %~dp0 is relative when the script is launched as ".\setup.bat", so capture the
REM absolute project root here and use %PROJ% for every later directory change.
set "PROJ=%CD%"

echo ============================================
echo  YaroTech AI Cowork - Setup
echo ============================================
echo.

REM ---------- [1/5] Check Python ----------
echo [1/5] Checking Python...
python --version >nul 2>&1
if %ERRORLEVEL% NEQ 0 (
    echo   [ERROR] Python not found on PATH.
    echo   Install Python 3.11+ from https://www.python.org/downloads/
    echo   ARM64 PC: install the Windows ARM64 build. See README.md.
    echo   After install, open a new window and run setup.bat again.
    pause
    exit /b 1
)
python --version
echo   Python OK.
echo.

REM ---------- [2/5] Backend venv ----------
echo [2/5] Backend: preparing virtual environment...
if not exist "backend\venv\Scripts\python.exe" (
    echo   Creating venv...
    python -m venv "backend\venv"
    REM Check the result with "if exist" - %ERRORLEVEL% inside a block is expanded
    REM at parse time and would still hold its pre-block value.
    if not exist "backend\venv\Scripts\python.exe" (
        echo   [ERROR] Failed to create venv. See README.md troubleshooting.
        pause
        exit /b 1
    )
    echo   venv created.
) else (
    echo   venv already exists. Skipping.
)
echo.

REM ---------- [3/5] pip install ----------
echo [3/5] Backend: installing dependencies...
"backend\venv\Scripts\python.exe" -m pip install --upgrade pip -q
"backend\venv\Scripts\python.exe" -m pip install -r "backend\requirements.txt"
if %ERRORLEVEL% NEQ 0 (
    echo   [ERROR] pip install failed.
    echo   ARM64 PC: a package may lack an ARM64 wheel.
    echo   See the ARM64 notes in README.md.
    pause
    exit /b 1
)
echo   Dependencies installed.
echo.

REM ---------- [4/5] Frontend npm install ----------
echo [4/5] Frontend: checking Node.js...
node --version >nul 2>&1
if %ERRORLEVEL% NEQ 0 (
    echo   [ERROR] Node.js not found on PATH.
    echo   Install Node.js LTS from https://nodejs.org/
    echo   ARM64 PC: install the Windows ARM64 build. See README.md.
    echo   After install, open a new window and run setup.bat again.
    pause
    exit /b 1
)
node --version
if exist "frontend\node_modules" (
    echo   node_modules already exists. Skipping npm install.
    goto npm_done
)
echo   Running npm install. This may take a while...
cd /d "%PROJ%\frontend"
call npm install
if %ERRORLEVEL% NEQ 0 (
    echo   [ERROR] npm install failed. See README.md troubleshooting.
    cd /d "%PROJ%"
    pause
    exit /b 1
)
cd /d "%PROJ%"
echo   Frontend dependencies installed.
:npm_done
echo.

REM ---------- [5/5] backend .env ----------
echo [5/5] Backend: checking .env...
if not exist "backend\.env" (
    copy "backend\.env.example" "backend\.env" >nul
    echo   Created backend\.env from .env.example.
    echo   Please edit backend\.env before starting:
    echo     - ANTHROPIC_API_KEY  : required
    echo     - MFC_CA_MCP_URL     : required - copy the value from .env.example
    echo     - OFFICE_PROFILE     : personal or corporate
    echo     - OFFICE_DISPLAY     : UI label shown in the header
    echo   See README.md for the full list.
) else (
    echo   backend\.env already exists. Skipping.
)
echo.

echo ============================================
echo  Setup complete.
echo.
echo  Next steps:
echo   1. Edit backend\.env (API key, OFFICE_PROFILE, OFFICE_DISPLAY).
echo   2. First-time OAuth authorization:
echo        python backend\test_mcp_beta.py --profile personal
echo      (choose the matching office on the consent screen)
echo   3. Start the app:  start.bat
echo.
echo  Full guide: README.md
echo ============================================

if %ERRORLEVEL% NEQ 0 pause
pause
