@echo off
rem Rebuilds "Miner AutoTune.exe" with the C# compiler that comes with Windows.
cd /d "%~dp0"
"%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:winexe /optimize+ /win32icon:..\bitaxe_icon.ico /r:System.IO.Compression.dll /r:System.IO.Compression.FileSystem.dll /out:"..\Miner AutoTune.exe" launcher.cs setup.cs download.cs update.cs
if errorlevel 1 (echo Build failed.) else (echo Built "Miner AutoTune.exe".)
