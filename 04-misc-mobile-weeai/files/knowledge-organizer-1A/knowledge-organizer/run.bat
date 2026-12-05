@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [1/2] 가상환경을 만듭니다...
  py -3 -m venv .venv || goto :err
  echo [2/2] 필요한 패키지를 설치합니다...
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :err
)
".venv\Scripts\python.exe" run.py
goto :eof
:err
echo 설치에 실패했습니다. Python 3.10 이상이 설치되어 있는지 확인하세요.
pause
