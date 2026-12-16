@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "runtime=data\python-3.12.10"
set "python=%runtime%\tools\python.exe"
if exist "%python%" if exist "%runtime%\installed" goto run

echo Preparing OpenDive for Windows x64. First setup needs an internet connection.
echo Downloading a private copy of Python 3.12.10...
if not exist "%runtime%" mkdir "%runtime%" || goto failed
powershell.exe -NoProfile -NonInteractive -Command "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; $zip=Join-Path $env:runtime 'python.zip'; Invoke-WebRequest -UseBasicParsing 'https://api.nuget.org/v3-flatcontainer/python/3.12.10/python.3.12.10.nupkg' -OutFile $zip; if ([BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash([IO.File]::ReadAllBytes((Resolve-Path -LiteralPath $zip).Path))).Replace('-', '') -ne '0eb85c2dfccccf1b17352de4c397f69194035b7d37149eacc16f1147d93de3b8') { throw 'Python checksum mismatch' }"
if errorlevel 1 goto failed
"%SystemRoot%\System32\tar.exe" -xf "%runtime%\python.zip" -C "%runtime%" tools
if errorlevel 1 goto failed
"%python%" -I -m ensurepip --upgrade
if errorlevel 1 goto failed
echo verified>"%runtime%\installed"

:run
"%python%" -E -s launcher.py %*
if errorlevel 1 goto failed
exit /b 0

:failed
echo.
echo OpenDive setup failed. Check the error above and run OpenDive.cmd again.
if /i not "%~1"=="--setup-only" pause
exit /b 1
