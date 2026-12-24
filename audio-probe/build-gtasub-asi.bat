@echo off
setlocal
call "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat" >nul
cd /d "%~dp0"
if not exist "..\dist" mkdir "..\dist"
cl /nologo /utf-8 /O2 /MT /EHsc /LD AudioProbe.vise.cpp /link /OUT:"..\dist\GtaSub.asi" /NOLOGO ole32.lib
if errorlevel 1 exit /b 1
echo Built ..\dist\GtaSub.asi
endlocal