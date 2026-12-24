@echo off
setlocal
call "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat" >nul
cd /d "%~dp0"
if not exist "..\dist" mkdir "..\dist"
cl /nologo /O2 /MT /EHsc /LD AudioProbe.cpp ole32.lib /link /OUT:"..\dist\AudioProbe.asi" /NOLOGO
if errorlevel 1 exit /b 1
echo Built ..\dist\AudioProbe.asi
endlocal