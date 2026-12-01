@echo off
setlocal
chcp 65001 >nul 2>&1
cd /d "%~dp0"
title Cronaris - Servidor da Mesa
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 CRONARIS_SERVIDOR.py
) else (
  where python >nul 2>nul
  if %errorlevel%==0 (
    python CRONARIS_SERVIDOR.py
  ) else (
    echo.
    echo O Cronaris precisa de Python 3.9 ou superior neste computador.
    echo Instale em https://www.python.org/downloads/windows/
    echo Marque "Add python.exe to PATH" no instalador.
    echo.
  )
)
echo.
echo O servidor foi encerrado. Pressione uma tecla para fechar.
pause >nul
