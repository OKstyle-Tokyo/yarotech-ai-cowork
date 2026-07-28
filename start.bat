@echo off
chcp 65001 >nul

echo ============================================
echo  YaroTech AI Cowork
echo  Claude Agent SDK + MF Cloud MCP
echo ============================================
echo.

:: Resolve paths from the script location (%~dp0) so it works from anywhere
set "PROJECT_DIR=%~dp0"

:: ========== Backend ==========
echo [1/3] Backend setup...
if not exist "%PROJECT_DIR%backend\venv" (
    echo   Creating venv...
    python -m venv "%PROJECT_DIR%backend\venv"
)
call "%PROJECT_DIR%backend\venv\Scripts\activate.bat"
echo   Installing dependencies...
pip install -r "%PROJECT_DIR%backend\requirements.txt" -q

if not exist "%PROJECT_DIR%backend\.env" (
    echo.
    echo [ERROR] .env not found!
    copy "%PROJECT_DIR%backend\.env.example" "%PROJECT_DIR%backend\.env"
    echo   Created .env - please set ANTHROPIC_API_KEY and run again.
    pause
    exit /b 1
)

echo [2/3] Starting backend (port 8000)...
set "BACKEND_DIR=%PROJECT_DIR%backend"
set "PYTHON_EXE=%PROJECT_DIR%backend\venv\Scripts\python.exe"
start "AI-Cowork-Backend" cmd /k "cd /d %BACKEND_DIR% && %PYTHON_EXE% main.py"

timeout /t 3 /nobreak >nul

:: ========== Frontend ==========
echo [3/3] Starting frontend (port 5173)...
if not exist "%PROJECT_DIR%frontend\node_modules" (
    echo   Running npm install...
    cd /d "%PROJECT_DIR%frontend"
    call npm install
)
echo.
echo ============================================
echo  Ready!
echo  Open http://localhost:5173
echo  Close "AI-Cowork-Backend" window to stop backend
echo ============================================
echo.
cd /d "%PROJECT_DIR%frontend"
call npm run dev
