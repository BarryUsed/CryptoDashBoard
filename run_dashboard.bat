@echo off
cd /d "C:\Users\Rios_Barriuso\Documents\Pools"
set PYTHONUTF8=1
rem Rotacion del log: si supera 5 MB se renombra a .old (se conserva una generacion)
if exist run_dashboard.log for %%F in (run_dashboard.log) do if %%~zF GTR 5242880 move /y run_dashboard.log run_dashboard.log.old >nul
"C:\Users\Rios_Barriuso\AppData\Local\Programs\Python\Python312\python.exe" portfolio_monitor.py >> run_dashboard.log 2>&1
