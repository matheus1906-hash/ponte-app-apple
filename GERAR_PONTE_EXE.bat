@echo off
setlocal EnableExtensions
title Ponte - gerar instalador
cd /d "%~dp0"
color 0B
echo.
echo  ==================================================
echo     PONTE  -  gerar o instalador (Ponte-Setup.exe)
echo  ==================================================
echo   Primeira vez: 5 a 15 minutos. Depois: 2 a 4 minutos.
echo   Nao feche esta janela.
echo.
set "LOG=%CD%\instalacao-log.txt"
echo Build do Ponte - %DATE% %TIME% > "%LOG%"

rem ---------------------------------------------------------------
rem  1) Python 3.10+ (so neste PC de build; o cliente NAO precisa)
rem ---------------------------------------------------------------
echo [1/7] Procurando o Python...
set "PYEXE="
for %%V in (3.12 3.13 3.11 3.10) do (
  if not defined PYEXE (
    for /f "delims=" %%P in ('py -%%V -c "import sys;print(sys.executable)" 2^>nul') do set "PYEXE=%%P"
  )
)
if not defined PYEXE (
  for /f "delims=" %%P in ('python -c "import sys;assert sys.version_info>=(3,10);print(sys.executable)" 2^>nul') do set "PYEXE=%%P"
)
if not defined PYEXE (
  echo       Instalando o Python 3.12 pelo winget...
  winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements >> "%LOG%" 2>&1
  if exist "%LocalAppData%\Programs\Python\Python312\python.exe" set "PYEXE=%LocalAppData%\Programs\Python\Python312\python.exe"
)
if not defined PYEXE (
  echo  [ERRO] Instale o Python 3.12 em https://www.python.org/downloads/ e rode de novo.
  goto :erro
)
echo       %PYEXE%

rem ---------------------------------------------------------------
rem  2) Ambiente isolado + componentes
rem ---------------------------------------------------------------
echo [2/7] Preparando componentes...
if not exist ".venv\Scripts\python.exe" (
  "%PYEXE%" -m venv .venv >> "%LOG%" 2>&1
  if errorlevel 1 goto :erro
)
set "VPY=%CD%\.venv\Scripts\python.exe"
"%VPY%" -m pip install --upgrade pip --quiet --disable-pip-version-check >> "%LOG%" 2>&1
"%VPY%" -m pip install -r requirements.txt pyinstaller pytest --quiet --disable-pip-version-check >> "%LOG%" 2>&1
if errorlevel 1 (
  echo       [ERRO] Falha ao baixar componentes. Verifique a internet.
  goto :erro
)
"%VPY%" -m pip install iphone_backup_decrypt --quiet --disable-pip-version-check >> "%LOG%" 2>&1
"%VPY%" -m pip install . --quiet --disable-pip-version-check --no-deps --force-reinstall >> "%LOG%" 2>&1
if errorlevel 1 goto :erro
for /f "delims=" %%V in ('"%VPY%" -c "import ponte;print(ponte.__version__)"') do set "APPVER=%%V"
echo       Versao %APPVER%

rem ---------------------------------------------------------------
rem  3) Testes
rem ---------------------------------------------------------------
echo [3/7] Rodando os testes automaticos...
if exist "build\pytest-tmp" rmdir /s /q "build\pytest-tmp" >nul 2>&1
set "QT_QPA_PLATFORM=offscreen"
"%VPY%" -m pytest -q -p no:cacheprovider --tb=short --basetemp="%CD%\build\pytest-tmp" > teste-resultado.txt 2>&1
set "TESTS_FAILED=%ERRORLEVEL%"
set "QT_QPA_PLATFORM="
for /f "delims=" %%L in ('findstr /r /c:"passed" /c:"failed" /c:"error" teste-resultado.txt ^| findstr /r /c:"in [0-9]"') do set "TESTLINE=%%L"
if not "%TESTS_FAILED%"=="0" goto :testsfail
echo       OK - %TESTLINE%
goto :testsdone
:testsfail
echo       ATENCAO - %TESTLINE%
echo       Detalhes em teste-resultado.txt. O build continua.
:testsdone

rem ---------------------------------------------------------------
rem  4) Gerar o programa (pasta com tudo embutido: Python, Qt, bibliotecas)
rem ---------------------------------------------------------------
echo [4/7] Gerando o programa...
taskkill /im Ponte.exe /f >nul 2>&1
if exist "dist\Ponte" rmdir /s /q "dist\Ponte" >nul 2>&1
"%VPY%" -m PyInstaller --noconfirm --clean --log-level WARN ^
  --onedir --windowed --name Ponte --icon "%CD%\packaging\ponte.ico" ^
  --paths "%CD%\src" --collect-submodules ponte ^
  --collect-submodules pymobiledevice3 --collect-data pymobiledevice3 --copy-metadata pymobiledevice3 ^
  --collect-all pillow_heif --hidden-import qrcode --hidden-import PIL.Image ^
  --hidden-import iphone_backup_decrypt --hidden-import sqlite3 ^
  --exclude-module tkinter --exclude-module pytest --exclude-module PySide6.QtNetwork ^
  --exclude-module IPython --exclude-module jedi --exclude-module matplotlib ^
  --exclude-module pandas --exclude-module scipy ^
  --distpath "%CD%\dist" --workpath "%CD%\build" --specpath "%CD%\build" ^
  "%CD%\packaging\launcher.py" >> "%LOG%" 2>&1
if errorlevel 1 (
  echo       [ERRO] O PyInstaller falhou. Veja instalacao-log.txt
  goto :erro
)
if not exist "dist\Ponte\Ponte.exe" goto :erro

rem ---------------------------------------------------------------
rem  5) Runtime Visual C++ (redistribuivel oficial da Microsoft) para embutir
rem ---------------------------------------------------------------
echo [5/7] Baixando o runtime Visual C++ oficial da Microsoft...
if not exist "build\redist" mkdir "build\redist"
if not exist "build\redist\vc_redist.x64.exe" (
  powershell -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing 'https://aka.ms/vs/17/release/vc_redist.x64.exe' -OutFile 'build\redist\vc_redist.x64.exe' } catch { exit 1 }" >> "%LOG%" 2>&1
  if errorlevel 1 echo       Aviso: nao baixou; o instalador sai sem ele ^(quase todo PC ja tem^).
)

rem ---------------------------------------------------------------
rem  6) Inno Setup (gerador de instaladores) e o Ponte-Setup.exe
rem ---------------------------------------------------------------
echo [6/7] Montando o instalador...
call :findiscc
if not defined ISCC (
  echo       Instalando o Inno Setup pelo winget...
  winget install -e --id JRSoftware.InnoSetup --accept-package-agreements --accept-source-agreements --silent >> "%LOG%" 2>&1
  call :findiscc
)
if not defined ISCC (
  echo       [ERRO] Nao encontrei o Inno Setup. Instale em https://jrsoftware.org/isdl.php e rode de novo.
  goto :erro
)
"%ISCC%" /Qp /DAppVersion=%APPVER% "%CD%\packaging\ponte.iss" >> "%LOG%" 2>&1
if errorlevel 1 (
  echo       [ERRO] Falha ao montar o instalador. Veja instalacao-log.txt
  goto :erro
)
set "SETUP=%CD%\dist\instalador\Ponte-Setup-%APPVER%.exe"
if not exist "%SETUP%" goto :erro
powershell -NoProfile -Command "(Get-FileHash '%SETUP%' -Algorithm SHA256).Hash + '  Ponte-Setup-%APPVER%.exe'" > "%SETUP%.sha256.txt"
for /f "usebackq delims=" %%D in (`powershell -NoProfile -Command "[Environment]::GetFolderPath('Desktop')"`) do set "DESK=%%D"
if defined DESK copy /y "%SETUP%" "%DESK%\Ponte-Setup-%APPVER%.exe" >nul

echo.
echo  ==================================================
echo     PRONTO!  Instalador: Ponte-Setup-%APPVER%.exe
echo     (copiado para a Area de Trabalho)
echo     Leve esse arquivo para qualquer PC com Windows 10/11:
echo     ele instala o Ponte, o runtime e o componente da Apple.
echo  ==================================================
echo.

rem ---------------------------------------------------------------
rem  7) Instalar neste PC tambem
rem ---------------------------------------------------------------
echo [7/7] Pressione uma tecla para instalar/atualizar o Ponte NESTE PC
echo       (ou feche a janela para so gerar o instalador).
pause >nul
start "" "%SETUP%"
exit /b 0

:findiscc
set "ISCC="
for %%I in ("%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" "%ProgramFiles%\Inno Setup 6\ISCC.exe" "%LocalAppData%\Programs\Inno Setup 6\ISCC.exe") do (
  if not defined ISCC if exist "%%~I" set "ISCC=%%~I"
)
exit /b 0

:erro
echo.
echo  [ERRO] Algo deu errado. Os detalhes estao em instalacao-log.txt
echo         ^(nesta pasta^). Me envie esse arquivo ou um print desta janela.
pause
exit /b 1
