@echo off
setlocal
chcp 65001 >nul
if exist "%~dp0InkDraftStudio.exe" goto portable
cd /d "%~dp0..\.." || exit /b 1
set "studio_args="
set "studio_python=.venv\Scripts\python.exe"
if exist "%studio_python%" goto check
set "studio_python=python"
python -V >nul 2>&1
if not errorlevel 1 goto check
set "studio_python=py"
set "studio_args=-3"
py -3 -V >nul 2>&1
if not errorlevel 1 goto check
echo 请先安装 Python 3.12 或更高版本，然后重新打开此文件。
pause
exit /b 1

:check
"%studio_python%" %studio_args% -X utf8 -c "import fastapi, uvicorn, pymupdf, reportlab, fontTools, numpy, PIL, pydantic, jsonschema, httpx, keyring" >nul 2>&1
if errorlevel 1 goto dependencies
"%studio_python%" %studio_args% -X utf8 -m studio_app %*
exit /b %errorlevel%

:dependencies
echo 请在项目根目录运行以下命令安装依赖，然后重新打开此文件。
echo "%studio_python%" %studio_args% -m pip install -r studio_app\requirements-studio.txt
pause
exit /b 1

:portable
cd /d "%~dp0" || exit /b 1
"%~dp0InkDraftStudio.exe" %*
exit /b %errorlevel%
