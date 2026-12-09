@echo off
setlocal EnableExtensions
chcp 65001 >nul
title Aero Challenge Designer - vydat novou verzi
cd /d "%~dp0"

echo ==================================================
echo   Vydat novou verzi na GitHub
echo   (ostatním se nahraje při dalším spuštění aplikace
echo    nebo do 30 minut nabídne lištou)
echo ==================================================
echo.
git status --short
echo.
set "MSG="
set /p "MSG=Krátký popis změn: "
if not defined MSG set "MSG=Aktualizace"
set "MSG=%MSG:"=%"

git add -A || goto :fail
git diff --cached --quiet && (
  echo Žádné změny k vydání.
  goto :push
)
git commit -q -m "%MSG%" || goto :fail
:push
git push -q origin main || goto :fail
echo.
for /f "delims=" %%v in ('git log -1 "--format=%%h · %%s"') do echo Vydáno: %%v
echo.
pause
exit /b 0

:fail
echo.
echo [CHYBA] Vydání se nepovedlo - podívej se na výpis výše.
pause
exit /b 1
