@echo off
REM ================================================
REM process: BL/TL pipeline (parallel)
REM update_bltl -> ai_review_bltl -> weekly_rankings_bltl
REM ================================================
SET WORK_DIR=C:\Users\kazuk\python\x_dmm_collector
SET PYTHON_EXE=C:\Users\kazuk\python\x_dmm_collector\venv\Scripts\python.exe
SET PYTHONUTF8=1
SET PYTHONIOENCODING=utf-8

cd /d %WORK_DIR%
"%PYTHON_EXE%" "%WORK_DIR%\run.py" --phase process_bltl --continue-on-error
