@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Cortador de Lives

rem Se uma atualizacao trouxe um iniciar.bat novo, troca e reabre (tudo em um bloco)
if exist "iniciar.bat.novo" (copy /y "iniciar.bat.novo" "iniciar.bat" >nul & del "iniciar.bat.novo" & start "" "%~f0" %* & exit /b)

set ARGS=%*

set PY=
rem Prefere versoes testadas do Python (3.13 ou 3.12); senao usa a padrao
py -3.13 --version >nul 2>nul && set "PY=py -3.13"
if not defined PY (py -3.12 --version >nul 2>nul && set "PY=py -3.12")
if not defined PY (where py >nul 2>nul && set PY=py)
if not defined PY (where python >nul 2>nul && set PY=python)
if not defined PY goto semPython

if not exist ".venv\Scripts\python.exe" (
  echo.
  echo  Preparando o programa pela primeira vez. Isso leva alguns minutos...
  echo.
  %PY% -m venv .venv || goto erro
)

:rodar
echo  Verificando as bibliotecas do programa...
echo  (na primeira vez sao cerca de 200 MB; o progresso aparece abaixo)
echo.
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --upgrade --progress-bar on -r requirements.txt || goto erro
rem faster-whisper sem dependencias: o onnxruntime (opcional) nao existe para todo Python
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q --no-deps faster-whisper==1.2.1 || goto erro
echo.

".venv\Scripts\python.exe" app.py %ARGS%
rem codigo 3 = o programa foi atualizado e pediu para reiniciar
if errorlevel 4 goto fim
if errorlevel 3 goto reiniciar
:fim
pause
exit /b

:reiniciar
echo.
echo  Programa atualizado. Reiniciando...
echo.
if exist "iniciar.bat.novo" (copy /y "iniciar.bat.novo" "iniciar.bat" >nul & del "iniciar.bat.novo" & start "" "%~f0" --sem-navegador & exit /b)
set ARGS=--sem-navegador
goto rodar

:semPython
echo.
echo  O Python nao esta instalado.
echo  Na pagina que vai abrir, baixe o Python e, na instalacao,
echo  MARQUE a opcao "Add python.exe to PATH". Depois abra este arquivo de novo.
echo.
start https://www.python.org/downloads/
pause
exit /b

:erro
echo.
echo  Ocorreu um erro na instalacao. Verifique sua internet e tente de novo.
pause
